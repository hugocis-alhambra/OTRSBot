import atexit
import logging
import os
import random
import threading
import time
from datetime import datetime

_logger = logging.getLogger(__name__)

from ticket_ops import get_new_tickets, assign_tickets
from config import OTRS_API
from tribute import generate_tribute

from services.settings_service import (
    get_config, get_analysts, get_available_analysts,
)
from services.schedule_service import (
    _schedule_cache, get_current_schedule, get_busy_analysts, get_today_schedule,
)
from services.state import (
    auto_assign_state, auto_assign_lock,
    HISTORICO_DIR, MONTH_NAMES,
    _save_daily_state,
)
from services.time_utils import is_work_hours, _work_hours_elapsed, _next_work_start_msg
from services.ticket_utils import detect_severity, group_tickets, normalize_alert_pattern
from services.metrics import _get_analyst_load, _calc_resolved
from services.notifications import (
    send_teams_notification, monitor_bot_started, monitor_bot_stopped,
    monitor_hourly_pulse, monitor_shift_change, monitor_operational_alert,
)


# ── Logging ──────────────────────────────────────────────────────────────

def auto_assign_log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    entry = f"[{ts}] {msg}"
    with auto_assign_lock:
        auto_assign_state["log"].insert(0, entry)
        auto_assign_state["log"] = auto_assign_state["log"][:100]
        fpath = auto_assign_state.get("session_log_file")
    if fpath:
        try:
            with open(fpath, "a", encoding="utf-8") as f:
                f.write(entry + "\n")
        except Exception:
            _logger.exception("Error escribiendo log de sesión")


def _open_session_log() -> None:
    now = datetime.now()
    auto_assign_state["session_start"] = now
    auto_assign_state["_session_gen"] = auto_assign_state.get("_session_gen", 0) + 1
    year_dir = os.path.join(HISTORICO_DIR, str(now.year))
    month_dir = os.path.join(year_dir, MONTH_NAMES.get(now.month, f"{now.month:02d}"))
    os.makedirs(month_dir, exist_ok=True)

    day_prefix = f"{now.day:02d}_"

    existing = None
    if os.path.isdir(month_dir):
        for f in os.listdir(month_dir):
            if f.startswith(day_prefix) and f.endswith(".log"):
                existing = os.path.join(month_dir, f)
                break

    if existing:
        with open(existing, "a", encoding="utf-8") as f:
            f.write(f"\n{'─' * 60}\n")
            f.write(f"Reanudación: {now.strftime('%d/%m/%Y %H:%M:%S')}\n")
            f.write(f"{'─' * 60}\n\n")
        name = os.path.basename(existing)[:-4]
        parts = name.split("_", 1)
        if len(parts) == 2:
            first_start = parts[1].split("-")[0]
            auto_assign_state["_day_first_start"] = first_start
        auto_assign_state["session_log_file"] = existing
    else:
        start_str = now.strftime("%H%M")
        filename = f"{day_prefix}{start_str}-{start_str}.log"
        filepath = os.path.join(month_dir, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write("Sesión auto-asignación\n")
            f.write(f"Inicio: {now.strftime('%d/%m/%Y %H:%M:%S')}\n")
            f.write("Fin:    (en curso)\n")
            f.write(f"{'=' * 60}\n\n")
        auto_assign_state["_day_first_start"] = start_str
        auto_assign_state["session_log_file"] = filepath


def _close_session_log(gen: int | None = None) -> str | None:
    with auto_assign_lock:
        if gen is not None and auto_assign_state.get("_session_gen", 0) != gen:
            return None
        filepath = auto_assign_state.get("session_log_file")
        session_start = auto_assign_state.get("session_start")
        auto_assign_state["session_log_file"] = None
    if not filepath or not os.path.isfile(filepath):
        return None
    now = datetime.now()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) >= 3:
            lines[2] = f"Fin:    {now.strftime('%d/%m/%Y %H:%M:%S')}\n"
        with open(filepath, "w", encoding="utf-8") as f:
            f.writelines(lines)
    except Exception:
        _logger.exception("Error cerrando log de sesión")
    with auto_assign_lock:
        first_start = auto_assign_state.pop("_day_first_start", None)
    start_str = first_start or (session_start.strftime("%H%M") if session_start else "0000")
    end_str = now.strftime("%H%M")
    new_name = f"{now.day:02d}_{start_str}-{end_str}.log"
    new_path = os.path.join(os.path.dirname(filepath), new_name)
    if new_path != filepath:
        try:
            if os.path.exists(new_path):
                os.remove(new_path)
            os.rename(filepath, new_path)
        except Exception:
            _logger.exception("Error renombrando log de sesión")
            new_path = filepath
    return new_path


# ── Selección de analista ────────────────────────────────────────────────

def _pick_best_analyst(analysts: list[str], real_load: dict[str, int], daily_assigned: dict[str, int],
                       max_cap: int, daily_cap: int,
                       severity: str | None = None, busy_analysts: dict[str, str] | None = None) -> str:
    busy_analysts = busy_analysts or {}
    available = list(analysts)

    if severity in ("critical", "high") and busy_analysts:
        non_monitoring = [a for a in available
                          if busy_analysts.get(a) != "alert_monitoring"]
        if non_monitoring:
            available = non_monitoring

    penalty = get_config().get("schedule_busy_penalty", 3)
    effective = {}
    for a in available:
        base = daily_assigned.get(a, 0)
        effective[a] = base + penalty if a in busy_analysts else base

    min_eff = min(effective[a] for a in available)
    candidates = [a for a in available if effective[a] == min_eff]

    if len(candidates) > 1:
        min_real = min(real_load.get(a, 0) for a in candidates)
        candidates = [a for a in candidates if real_load.get(a, 0) == min_real]

    return random.choice(candidates)


def _reset_daily_counters():
    auto_assign_state["daily_assigned"] = {}
    auto_assign_state["daily_assigned_ids"] = {}
    auto_assign_state["daily_date"] = datetime.now().strftime("%Y-%m-%d")
    _save_daily_state()


def _log_daily_summary():
    from blueprints.historico import _parse_log_stats

    analysts = get_available_analysts() or get_analysts()
    if not analysts:
        return

    with auto_assign_lock:
        daily_assigned = dict(auto_assign_state.get("daily_assigned", {}))

    real_load, stale, pending_ids, _ = _get_analyst_load(analysts)
    resolved = _calc_resolved(analysts, pending_ids)

    total_assigned = sum(daily_assigned.get(a, 0) for a in analysts)
    total_resolved = sum(resolved.get(a, 0) for a in analysts)
    total_pending = sum(real_load.get(a, 0) for a in analysts)

    if total_assigned == 0:
        return

    pct_resolved = round(total_resolved / total_assigned * 100) if total_assigned else 0

    auto_assign_log("════════════════════════════════════════")
    auto_assign_log("📊 RESUMEN DE JORNADA")
    auto_assign_log("════════════════════════════════════════")
    auto_assign_log(
        f"Total: {total_assigned} asignados | {total_resolved} resueltos "
        f"({pct_resolved}%) | {total_pending} pendientes al cierre"
    )

    auto_assign_log("── Por analista ──")
    sorted_analysts = sorted(analysts, key=lambda a: daily_assigned.get(a, 0), reverse=True)
    for a in sorted_analysts:
        name = a.split("@")[0]
        assigned = daily_assigned.get(a, 0)
        res = resolved.get(a, 0)
        pend = real_load.get(a, 0)
        stale_count = stale.get(a, 0)
        pct = round(res / assigned * 100) if assigned else 0
        stale_str = f" ⚠ {stale_count} estancados" if stale_count else ""
        auto_assign_log(
            f"  {name}: {assigned} asignados, {res} resueltos ({pct}%), "
            f"{pend} pendientes{stale_str}"
        )

    fpath = auto_assign_state.get("session_log_file")
    if fpath and os.path.isfile(fpath):
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                log_lines = f.readlines()
            log_stats = _parse_log_stats(log_lines)

            if log_stats["por_severidad"]:
                auto_assign_log("── Por severidad ──")
                sev_order = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "OTHER"]
                for s in sev_order:
                    cnt = log_stats["por_severidad"].get(s, 0)
                    if cnt:
                        auto_assign_log(f"  {s}: {cnt}")

            if log_stats["por_hora"]:
                auto_assign_log("── Actividad por hora ──")
                for h in sorted(log_stats["por_hora"].keys()):
                    auto_assign_log(f"  {h}:00 - {int(h)+1:02d}:00 → {log_stats['por_hora'][h]} tickets")
        except Exception:
            _logger.exception("Error parseando stats para resumen diario")

    auto_assign_log("════════════════════════════════════════")


# ── Worker principal ─────────────────────────────────────────────────────

_last_vsoc_ids = set()


def auto_assign_worker():
    while True:
        cfg = get_config()
        time.sleep(cfg["auto_check_interval"])
        with auto_assign_lock:
            enabled = auto_assign_state["enabled"]
        if not enabled:
            continue
        if not is_work_hours():
            try:
                _log_daily_summary()
            except Exception:
                _logger.exception("Error generando resumen diario")
            try:
                _stop_analysts = get_available_analysts() or get_analysts()
                if _stop_analysts:
                    monitor_bot_stopped(_stop_analysts)
            except Exception:
                _logger.exception("Error notificando parada del bot")
            with auto_assign_lock:
                auto_assign_state["enabled"] = False
                _gen = auto_assign_state.get("_session_gen", 0)
            msg = _next_work_start_msg()
            auto_assign_log(f"Fin de horario laboral — {msg}")
            _close_session_log(gen=_gen)
            with auto_assign_lock:
                auto_assign_state["stopped_msg"] = msg
            continue

        now_dt = datetime.now()
        today = now_dt.strftime("%Y-%m-%d")
        _new_day = False
        with auto_assign_lock:
            if auto_assign_state.get("daily_date") != today:
                _reset_daily_counters()
                _new_day = True
        if _new_day:
            auto_assign_log("Nuevo día — contadores diarios reseteados")

        if now_dt.weekday() == 0:
            iso_year, iso_week, _ = now_dt.isocalendar()
            week_key = f"{iso_year}-W{iso_week:02d}"
            if _schedule_cache.get("week_refreshed") != week_key:
                _schedule_cache["mtime"] = 0
                _schedule_cache["data"] = None
                _schedule_cache["last_check"] = 0
                _schedule_cache["week_refreshed"] = week_key
                sched = get_current_schedule()
                if sched and not sched.get("error"):
                    auto_assign_log(f"📅 Planificación actualizada → semana {iso_week}/{iso_year}")
                elif sched and sched.get("error"):
                    auto_assign_log(f"⚠ Error cargando planificación semana {iso_week}: {sched['error']}")

        try:
            _current_hour = now_dt.hour
            with auto_assign_lock:
                _last_pulse = auto_assign_state.get("_last_pulse_hour")
            if _last_pulse is None or _current_hour != _last_pulse:
                with auto_assign_lock:
                    auto_assign_state["_last_pulse_hour"] = _current_hour
                if _last_pulse is not None:
                    _pulse_analysts = get_available_analysts() or get_analysts()
                    if _pulse_analysts:
                        monitor_hourly_pulse(_pulse_analysts)
                    if _current_hour == 14 and _last_pulse < 14:
                        _today_sched = get_today_schedule()
                        if _today_sched:
                            _old_am = _today_sched.get("alert_am")
                            _new_am = _today_sched.get("alert_pm")
                            monitor_shift_change(_old_am, _new_am, _pulse_analysts)
        except Exception:
            _logger.exception("Error en pulso horario / cambio de turno")

        try:
            tickets, total = get_new_tickets(page=1, per_page=500)
            if not tickets:
                continue
            analysts = get_available_analysts()
            if not analysts:
                all_analysts = get_analysts()
                if not all_analysts:
                    auto_assign_log("No hay analistas configurados")
                else:
                    auto_assign_log("Todos los analistas están de vacaciones")
                continue

            factory_target = "jorge.moreno@alhambrait.com"
            factory_tickets = [t for t in tickets
                               if "[factory]" in t.get("title", "").lower()
                               and "informe soc" in t.get("title", "").lower()]
            if factory_tickets:
                f_ids = [t["ticket_id"] for t in factory_tickets]
                f_nums = [t.get("ticket_number", "?") for t in factory_tickets]
                ok, msg, assigned_ids = assign_tickets(f_ids, factory_target)
                if ok:
                    auto_assign_log(
                        f"🏭 {len(assigned_ids)} informe(s) Factory SOC → "
                        f"jorge.moreno | Nº: {', '.join(f_nums)}"
                    )
                else:
                    auto_assign_log(f"⚠ Error asignando Factory SOC a jorge.moreno: {msg}")
                tickets = [t for t in tickets if t not in factory_tickets]
                if not tickets:
                    continue

            filtered = []
            current_vsoc_ids = set()
            for t in tickets:
                title_lower = t.get("title", "").lower()
                if "informative" in title_lower and "informe" in title_lower and "vsoc" in title_lower:
                    current_vsoc_ids.add(t.get("ticket_id"))
                else:
                    filtered.append(t)
            new_vsoc = current_vsoc_ids - _last_vsoc_ids
            if new_vsoc:
                auto_assign_log(f"📄 {len(new_vsoc)} informe(s) vSOC omitidos (asignación manual)")
            _last_vsoc_ids.clear()
            _last_vsoc_ids.update(current_vsoc_ids)
            tickets = filtered

            groups = group_tickets(tickets)
            if not groups:
                continue

            max_cap = cfg["max_load_cap"]
            daily_cap = cfg["max_daily_cap"]

            real_load, stale, pending_ids, _ = _get_analyst_load(analysts)

            with auto_assign_lock:
                daily_assigned = dict(auto_assign_state.get("daily_assigned", {}))
            resolved = _calc_resolved(analysts, pending_ids)

            daily_info = ", ".join(
                f"{a.split('@')[0]}={daily_assigned.get(a, 0)}({resolved.get(a, 0)}✓)"
                for a in analysts
            )
            load_info = ", ".join(
                f"{a.split('@')[0]}={real_load[a]}" for a in analysts
            )
            auto_assign_log(
                f"Ciclo: {len(tickets)} tickets → {len(groups)} grupo(s) | "
                f"Hoy: {daily_info} | Pendientes: {load_info}"
            )

            busy_analysts = get_busy_analysts(analysts)
            if busy_analysts:
                role_labels = {"checklist": "CK", "alert_monitoring": "AM"}
                roles_str = ", ".join(
                    f"{a.split('@')[0]}={role_labels.get(r, r)}"
                    for a, r in busy_analysts.items()
                )
                auto_assign_log(f"📋 Roles activos: {roles_str}")

            stale_h = cfg["stale_hours"]
            _stale_details = []
            for a in analysts:
                if stale[a] > 0:
                    auto_assign_log(
                        f"⚠ {a.split('@')[0]} tiene {stale[a]} ticket(s) "
                        f"estancado(s) (>{stale_h}h sin resolver)"
                    )
                    _stale_details.append(f"{a.split('@')[0]}: {stale[a]}")
            _total_stale = sum(stale.get(a, 0) for a in analysts)
            if _total_stale >= 5:
                monitor_operational_alert(
                    f"🔥 {_total_stale} tickets estancados (>{stale_h}h)\n"
                    + "\n".join(_stale_details)
                )

            overloaded = [a for a in analysts if real_load.get(a, 0) >= max_cap]
            if overloaded:
                names = ", ".join(a.split("@")[0] for a in overloaded)
                auto_assign_log(f"⚠ Pendientes altos (≥{max_cap}): {names}")

            capped_daily = [a for a in analysts
                            if daily_assigned.get(a, 0) >= daily_cap]
            if capped_daily:
                names = ", ".join(a.split("@")[0] for a in capped_daily)
                auto_assign_log(f"✅ Cuota diaria cumplida (≥{daily_cap}): {names}")

            ck_analyst = None
            for a, role in busy_analysts.items():
                if role == "checklist":
                    ck_analyst = a
                    break
            if not ck_analyst and now_dt.hour < 14:
                schedule = get_current_schedule()
                if schedule and not schedule.get("error") and schedule.get("days"):
                    day_sched = schedule["days"].get(now_dt.strftime("%Y-%m-%d"), {})
                    ck_candidate = day_sched.get("checklist")
                    if ck_candidate and ck_candidate in analysts:
                        ck_analyst = ck_candidate

            assigned_total = 0
            for g in groups:
                ids = g["ticket_ids"]
                nums = g["ticket_numbers"]
                sev = g["severity"].upper()
                customer = g.get("customer_name") or g["customer_id"] or "??"
                pattern = g.get("pattern", "").lower()

                is_log_failure = "fallo" in pattern and "log" in pattern
                if is_log_failure and ck_analyst and ck_analyst in analysts:
                    plan = {ck_analyst: {"ids": ids, "nums": nums}}
                    real_load[ck_analyst] = real_load.get(ck_analyst, 0) + len(ids)
                    daily_assigned[ck_analyst] = daily_assigned.get(ck_analyst, 0) + len(ids)
                    for analyst, batch in plan.items():
                        ok, msg, assigned_ids = assign_tickets(batch["ids"], analyst)
                        actual = len(assigned_ids)
                        failed = len(batch["ids"]) - actual
                        if ok:
                            if failed > 0:
                                real_load[analyst] -= failed
                                daily_assigned[analyst] -= failed
                            with auto_assign_lock:
                                auto_assign_state["daily_assigned"][analyst] = daily_assigned[analyst]
                                if analyst not in auto_assign_state["daily_assigned_ids"]:
                                    auto_assign_state["daily_assigned_ids"][analyst] = []
                                auto_assign_state["daily_assigned_ids"][analyst].extend(assigned_ids)
                                _save_daily_state()
                            nums_str = ", ".join(batch["nums"])
                            _short = (pattern[:60] + '…') if len(pattern) > 60 else pattern
                            auto_assign_log(
                                f"[{sev}] {actual} ticket(s) ({customer}) → "
                                f"{analyst.split('@')[0]} [CK] (hoy: {daily_assigned[analyst]}, "
                                f"pendientes: {real_load[analyst]}) | {_short} | Nº: {nums_str}"
                            )
                            assigned_total += actual
                    continue

                splittable = "firewall" in pattern and "denial" in pattern
                plan = {}

                if splittable and len(ids) > 1:
                    for i, tid in enumerate(ids):
                        analyst = _pick_best_analyst(analysts, real_load, daily_assigned, max_cap, daily_cap,
                                                     severity=g["severity"], busy_analysts=busy_analysts)
                        if analyst not in plan:
                            plan[analyst] = {"ids": [], "nums": []}
                        plan[analyst]["ids"].append(tid)
                        plan[analyst]["nums"].append(nums[i] if i < len(nums) else "")
                        real_load[analyst] = real_load.get(analyst, 0) + 1
                        daily_assigned[analyst] = daily_assigned.get(analyst, 0) + 1
                else:
                    analyst = _pick_best_analyst(analysts, real_load, daily_assigned, max_cap, daily_cap,
                                                 severity=g["severity"], busy_analysts=busy_analysts)
                    plan[analyst] = {"ids": ids, "nums": nums}
                    real_load[analyst] = real_load.get(analyst, 0) + len(ids)
                    daily_assigned[analyst] = daily_assigned.get(analyst, 0) + len(ids)

                for analyst, batch in plan.items():
                    batch_ids = batch["ids"]
                    batch_nums = batch["nums"]
                    nums_str = ", ".join(batch_nums)
                    ok, msg, assigned_ids = assign_tickets(batch_ids, analyst)
                    actual = len(assigned_ids)
                    failed = len(batch_ids) - actual
                    if ok:
                        if failed > 0:
                            real_load[analyst] = real_load.get(analyst, 0) - failed
                            daily_assigned[analyst] = daily_assigned.get(analyst, 0) - failed

                        with auto_assign_lock:
                            auto_assign_state["daily_assigned"][analyst] = daily_assigned[analyst]
                            if analyst not in auto_assign_state["daily_assigned_ids"]:
                                auto_assign_state["daily_assigned_ids"][analyst] = []
                            auto_assign_state["daily_assigned_ids"][analyst].extend(assigned_ids)
                            _save_daily_state()

                        _short = (pattern[:60] + '…') if len(pattern) > 60 else pattern
                        auto_assign_log(
                            f"[{sev}] {actual} ticket(s) ({customer}) → "
                            f"{analyst.split('@')[0]} (hoy: {daily_assigned[analyst]}, "
                            f"pendientes: {real_load[analyst]}) | {_short} | Nº: {nums_str}"
                        )
                        if failed > 0:
                            auto_assign_log(
                                f"⚠ {failed} de {len(batch_ids)} fallaron para "
                                f"{analyst.split('@')[0]}: {msg}"
                            )
                        assigned_total += actual
                        if g["severity"] in ("critical", "high") and actual > 0:
                            send_teams_notification(
                                g["severity"], actual, customer,
                                analyst, batch_nums, assigned_ids,
                                titles=g.get("titles"),
                                pending_count=real_load.get(analyst, 0),
                            )
                    else:
                        real_load[analyst] = real_load.get(analyst, 0) - len(batch_ids)
                        daily_assigned[analyst] = daily_assigned.get(analyst, 0) - len(batch_ids)
                        auto_assign_log(
                            f"Error asignando a {analyst.split('@')[0]} ({customer}) "
                            f"[Nº {nums_str}]: {msg}"
                        )

            if assigned_total:
                auto_assign_log(f"Ciclo completado: {assigned_total} ticket(s) asignados")
        except Exception as e:
            auto_assign_log(f"Error: {e}")


# ── Arranque del worker y shutdown hook ──────────────────────────────────

_worker = threading.Thread(target=auto_assign_worker, daemon=True)
_worker.start()


def _shutdown_hook():
    with auto_assign_lock:
        if auto_assign_state["enabled"]:
            auto_assign_state["enabled"] = False
        _gen = auto_assign_state.get("_session_gen", 0)
    _close_session_log(gen=_gen)


atexit.register(_shutdown_hook)
