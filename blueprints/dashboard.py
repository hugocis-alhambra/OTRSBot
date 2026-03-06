import json
import logging
import math
import os
import time
from datetime import datetime

_logger = logging.getLogger(__name__)

import requests as _req
from flask import Blueprint, render_template, request, jsonify, Response

from config import OTRS_API
from ticket_ops import (
    get_new_tickets, assign_tickets, get_all_states,
    get_analyst_pending_tickets, get_analyst_resolved_today,
)
from services.settings_service import (
    get_analysts, get_analysts_n2, get_analysts_n3, get_analysts_n4,
    get_all_analysts, get_config, get_available_analysts,
)
from services.schedule_service import (
    get_busy_analysts, get_today_schedule, get_current_schedule,
)
from services.state import auto_assign_state, auto_assign_lock
from services.time_utils import is_work_hours, _work_hours_elapsed
from services.auto_assign import (
    auto_assign_log, _open_session_log, _close_session_log,
    _reset_daily_counters, _worker,
)
from services.notifications import monitor_bot_started, monitor_bot_stopped

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
def index():
    """Página principal: lista de tickets nuevos con paginación."""
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", get_config()["per_page"], type=int)
    per_page = max(10, min(per_page, 500))
    if page < 1:
        page = 1

    tickets = []
    total_tickets = 0
    error = None
    try:
        tickets, total_tickets = get_new_tickets(page=page, per_page=per_page)
    except Exception as e:
        error = f"Error conectando a la API de OTRS: {e}"

    total_pages = max(1, math.ceil(total_tickets / per_page))
    if page > total_pages:
        page = total_pages

    with auto_assign_lock:
        auto_enabled = auto_assign_state["enabled"]
        auto_log = list(auto_assign_state["log"])
        auto_stopped_msg = auto_assign_state.get("stopped_msg")

    return render_template(
        "index.html",
        tickets=tickets,
        analysts=get_analysts(),
        analysts_n2=get_analysts_n2(),
        analysts_n3=get_analysts_n3(),
        analysts_n4=get_analysts_n4(),
        error=error,
        page=page,
        total_pages=total_pages,
        total_tickets=total_tickets,
        per_page=per_page,
        auto_enabled=auto_enabled,
        auto_log=auto_log,
        auto_stopped_msg=auto_stopped_msg,
        cycle_interval=get_config()["auto_check_interval"],
        work_start=get_config().get("work_start", "08:00"),
        work_end=get_config().get("work_end", "17:30"),
        work_end_fri=get_config().get("work_end_fri", "14:00"),
    )


@dashboard_bp.route("/assign", methods=["POST"])
def assign():
    """Asigna los tickets seleccionados al analista elegido."""
    ticket_ids = request.form.getlist("ticket_ids")
    analyst = request.form.get("analyst", "")

    if not ticket_ids:
        return render_template(
            "result.html", success=False, message="No seleccionaste ningún ticket."
        )

    if analyst not in get_all_analysts():
        return render_template(
            "result.html", success=False, message=f"Analista '{analyst}' no válido."
        )

    try:
        ticket_ids = [int(tid) for tid in ticket_ids]
    except ValueError:
        return render_template(
            "result.html", success=False, message="IDs de ticket no válidos."
        )

    success, message, _ = assign_tickets(ticket_ids, analyst)
    return render_template("result.html", success=success, message=message)


@dashboard_bp.route("/api/assign", methods=["POST"])
def api_assign():
    """Asigna tickets via AJAX."""
    data = request.get_json(silent=True) or {}
    ticket_ids = data.get("ticket_ids", [])
    analyst = data.get("analyst", "")

    if not ticket_ids:
        return jsonify({"ok": False, "message": "No seleccionaste ningún ticket."}), 400

    if analyst not in get_all_analysts():
        return jsonify({"ok": False, "message": f"Analista '{analyst}' no válido."}), 400

    try:
        ticket_ids = [int(tid) for tid in ticket_ids]
    except (ValueError, TypeError):
        return jsonify({"ok": False, "message": "IDs de ticket no válidos."}), 400

    success, message, _ = assign_tickets(ticket_ids, analyst)
    return jsonify({"ok": success, "message": message, "assigned_ids": ticket_ids if success else []})


@dashboard_bp.route("/analysts")
def analysts_view():
    """Panel de analistas: tickets pendientes por analista."""
    analyst_data = {}
    total_pending = 0
    error = None
    analysts = get_analysts()
    stale_info = {}
    reply_info = {}
    try:
        analyst_data = get_analyst_pending_tickets(analysts)
        total_pending = sum(d["count"] for d in analyst_data.values())

        for a, info in analyst_data.items():
            replied = sum(1 for t in info.get("tickets", []) if t.get("replied"))
            reply_info[a] = {
                "total_pending": info["count"],
                "replied": replied,
                "unreplied": info["count"] - replied,
            }

        cfg = get_config()
        for a, info in analyst_data.items():
            stale = 0
            for t in info.get("tickets", []):
                if t.get("replied"):
                    continue
                ref = t.get("last_agent_activity") or t.get("create_time")
                if ref and _work_hours_elapsed(ref) > cfg["stale_hours"]:
                    stale += 1
            stale_info[a] = stale
    except Exception as e:
        error = f"Error conectando a la API de OTRS: {e}"

    return render_template(
        "analysts.html",
        analyst_data=analyst_data,
        analysts=analysts,
        total_pending=total_pending,
        error=error,
        stale_info=stale_info,
        stale_hours=get_config()["stale_hours"],
        max_load_cap=get_config()["max_load_cap"],
        reply_info=reply_info,
        schedule_roles=get_busy_analysts(analysts),
        today_schedule=get_today_schedule(),
    )


# ── API routes ───────────────────────────────────────────────────────────────

@dashboard_bp.route("/api/header-status")
def api_header_status():
    """Devuelve el estado resumido para el header."""
    try:
        _, total = get_new_tickets(page=1, per_page=1)
    except Exception:
        _logger.warning("Error obteniendo total de tickets para header")
        total = 0
    with auto_assign_lock:
        auto = auto_assign_state["enabled"]
    return jsonify({"total_tickets": total, "auto_enabled": auto})


@dashboard_bp.route("/api/auto-assign", methods=["POST"])
def api_auto_assign():
    """Activar/desactivar auto-asignación."""
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled", False))

    with auto_assign_lock:
        was_enabled = auto_assign_state["enabled"]
        auto_assign_state["enabled"] = enabled
        _close_gen = auto_assign_state.get("_session_gen", 0) if was_enabled and not enabled else None

    if enabled and not was_enabled:
        with auto_assign_lock:
            auto_assign_state["log"] = []
            auto_assign_state["stopped_msg"] = None
            _open_session_log()
            _reset_daily_counters()
        auto_assign_log("Auto-asignación ACTIVADA")
        try:
            _analysts = get_available_analysts() or get_analysts()
            _busy = get_busy_analysts(_analysts) if _analysts else {}
            monitor_bot_started(_analysts, _busy)
        except Exception:
            _logger.exception("Error notificando inicio del bot")
    elif not enabled and was_enabled:
        auto_assign_log("Auto-asignación DESACTIVADA")
        try:
            _analysts = get_available_analysts() or get_analysts()
            if _analysts:
                monitor_bot_stopped(_analysts)
        except Exception:
            _logger.exception("Error notificando parada del bot")
        _close_session_log(gen=_close_gen)

    return jsonify({"enabled": enabled, "stopped_msg": auto_assign_state.get("stopped_msg")})


@dashboard_bp.route("/api/health-check")
def api_health_check():
    """Comprueba el estado completo del sistema."""
    from ticket_ops import _cache

    health = {
        "ok": True,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "checks": {},
    }

    # 1. OTRS Read API
    try:
        t0 = time.time()
        params = {"UserLogin": OTRS_API["user"], "Password": OTRS_API["password"],
                  "Limit": 1, "States": "new"}
        r = _req.get(f"{OTRS_API['base_url']}/TicketSearch/_",
                     params=params, timeout=10)
        ms = int((time.time() - t0) * 1000)
        otrs_ok = r.status_code == 200
        check = {"ok": otrs_ok, "ms": ms,
                 "url": OTRS_API["base_url"].split("/nph-genericinterface")[0]}
        if not otrs_ok:
            check["error"] = f"HTTP {r.status_code}"
        health["checks"]["otrs_read"] = check
    except Exception as e:
        health["checks"]["otrs_read"] = {"ok": False, "error": str(e)[:100]}
        health["ok"] = False

    # 2. OTRS Write API
    try:
        from config import OTRS_API_WRITE
        t0 = time.time()
        r = _req.get(f"{OTRS_API_WRITE['base_url']}/TicketSearch/_",
                     params={"UserLogin": OTRS_API_WRITE["user"],
                             "Password": OTRS_API_WRITE["password"],
                             "Limit": 1, "States": "new"},
                     timeout=10)
        ms = int((time.time() - t0) * 1000)
        health["checks"]["otrs_write"] = {"ok": r.status_code == 200, "ms": ms}
    except Exception as e:
        health["checks"]["otrs_write"] = {"ok": False, "error": str(e)[:100]}

    # 3. Auto-assign worker
    with auto_assign_lock:
        enabled = auto_assign_state["enabled"]
        last_log = auto_assign_state["log"][0] if auto_assign_state["log"] else None
        stopped_msg = auto_assign_state.get("stopped_msg")
    health["checks"]["auto_assign"] = {
        "enabled": enabled,
        "stopped_msg": stopped_msg,
        "last_activity": last_log,
    }

    # 4. Analysts
    analysts = get_analysts()
    available = get_available_analysts()
    health["checks"]["analysts"] = {
        "total": len(analysts),
        "available": len(available),
        "on_vacation": len(analysts) - len(available),
    }

    # 5. Cache stats
    with _cache._lock:
        total_keys = len(_cache._store)
        valid_keys = sum(1 for _, (_, exp) in _cache._store.items() if time.time() <= exp)
    health["checks"]["cache"] = {
        "total_entries": total_keys,
        "valid_entries": valid_keys,
    }

    # 6. Work hours
    health["checks"]["work_hours"] = {
        "in_hours": is_work_hours(),
        "config": {
            "start": get_config()["work_start"],
            "end": get_config()["work_end"],
            "end_fri": get_config()["work_end_fri"],
        },
    }

    # 7. Schedule
    schedule = get_current_schedule()
    if schedule:
        health["checks"]["schedule"] = {
            "loaded": not schedule.get("error"),
            "error": schedule.get("error"),
            "week": schedule.get("week"),
            "year": schedule.get("year"),
        }

    # 8. Uptime
    health["checks"]["uptime"] = {
        "worker_alive": _worker.is_alive(),
    }

    otrs_read = health["checks"].get("otrs_read", {})
    if not otrs_read.get("ok"):
        health["ok"] = False
    # Propagate OTRS read details to top level for frontend
    if "ms" in otrs_read:
        health["ms"] = otrs_read["ms"]
    if "error" in otrs_read:
        health["error"] = otrs_read["error"]

    return jsonify(health)


# ── SSE: auto-log en tiempo real ─────────────────────────────────────────────

def _sse_auto_log_stream():
    last_log_len = 0
    last_enabled = None
    last_stopped = None
    while True:
        time.sleep(2)
        with auto_assign_lock:
            log = list(auto_assign_state["log"])
            enabled = auto_assign_state["enabled"]
            stopped = auto_assign_state.get("stopped_msg")
        if enabled != last_enabled or stopped != last_stopped:
            last_enabled = enabled
            last_stopped = stopped
            yield f"event: status\ndata: {json.dumps({'enabled': enabled, 'stopped_msg': stopped})}\n\n"
        cur_len = len(log)
        if cur_len != last_log_len:
            last_log_len = cur_len
            yield f"event: log\ndata: {json.dumps({'lines': log})}\n\n"


@dashboard_bp.route("/api/stream/auto-log")
def sse_auto_log():
    return Response(
        _sse_auto_log_stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@dashboard_bp.route("/api/resolution-metrics")
def api_resolution_metrics():
    """Métricas de resolución de tickets cerrados/descartados hoy."""
    analysts = get_analysts()

    try:
        resolved_data = get_analyst_resolved_today(analysts)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    try:
        pending_data = get_analyst_pending_tickets(analysts)
        reply_data = {}
        for a, info in pending_data.items():
            replied = sum(1 for t in info.get("tickets", []) if t.get("replied"))
            reply_data[a] = {
                "total_pending": info["count"],
                "replied": replied,
                "unreplied": info["count"] - replied,
            }
    except Exception:
        reply_data = {}

    def _fmt_minutes(mins):
        if mins is None:
            return None
        if mins >= 60:
            h = int(mins // 60)
            m = int(mins % 60)
            return f"{h}h {m:02d}m"
        return f"{int(mins)}m"

    metrics = {}
    total_closed = 0
    total_discarded = 0
    total_res_minutes = []
    for a in analysts:
        info = resolved_data.get(a, {"closed": 0, "discarded": 0, "tickets": []})
        res_times = [t["resolution_minutes"] for t in info["tickets"] if t.get("resolution_minutes") is not None]
        avg_min = sum(res_times) / len(res_times) if res_times else None
        if res_times:
            total_res_minutes.extend(res_times)
        closed = info["closed"]
        discarded = info["discarded"]
        total_closed += closed
        total_discarded += discarded

        replies = reply_data.get(a, {"total_pending": 0, "replied": 0, "unreplied": 0})
        metrics[a] = {
            "closed": closed,
            "discarded": discarded,
            "total_treated": closed + discarded,
            "avg_resolution": _fmt_minutes(avg_min),
            "avg_minutes": round(avg_min, 1) if avg_min else None,
            "pending_total": replies["total_pending"],
            "pending_replied": replies["replied"],
            "pending_unreplied": replies["unreplied"],
        }

    global_avg = sum(total_res_minutes) / len(total_res_minutes) if total_res_minutes else None

    return jsonify({
        "analysts": metrics,
        "total_closed": total_closed,
        "total_discarded": total_discarded,
        "total_treated": total_closed + total_discarded,
        "global_avg_resolution": _fmt_minutes(global_avg),
    })


@dashboard_bp.route("/api/states")
def api_states():
    """Endpoint auxiliar: ver todos los estados disponibles."""
    try:
        states = get_all_states()
        return jsonify(states)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
