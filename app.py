import atexit
import json
import math
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta

from functools import wraps

from flask import Flask, render_template, request, jsonify, redirect, url_for, Response, session, send_file
from db import get_new_tickets, assign_tickets, get_all_states, get_analyst_pending_tickets, get_analyst_resolved_today, get_owner_tickets, add_note_to_ticket, resolve_ticket, get_tickets_by_owner_date_range
from config import N1_ANALYSTS, WEB_PORT, OTRS_API, FLASK_DEBUG, TEAMS_WEBHOOK_URL, TEAMS_MONITOR_URL, TEAMS_SETUP_URL, SMTP_CONFIG, AUTH_USER, AUTH_PASSWORD, SECRET_KEY, VT_API_KEY, STELLAR_URL, STELLAR_USERNAME, STELLAR_API_KEY
from schedule import parse_schedule, auto_detect_names, HAS_OPENPYXL
from tribute import generate_tribute
import requests as http_requests
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# ── Stellar Cyber API client (lazy init) ──
_stellar_api = None

def _get_stellar():
    global _stellar_api
    if _stellar_api is None and STELLAR_URL and STELLAR_API_KEY:
        from stellar_api import StellarCyberAPI
        _stellar_api = StellarCyberAPI(STELLAR_URL, STELLAR_USERNAME, STELLAR_API_KEY)
    return _stellar_api


# ── Auth ──
def require_login(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("authenticated"):
            if request.is_json or request.path.startswith("/api/"):
                return jsonify({"error": "No autorizado"}), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


@app.before_request
def check_auth():
    """Protege todas las rutas excepto login y estáticos."""
    open_paths = ("/login", "/static/", "/healthz")
    if any(request.path.startswith(p) for p in open_paths):
        return
    if not session.get("authenticated"):
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"error": "No autorizado"}), 401
        return redirect(url_for("login"))


@app.after_request
def no_cache_authenticated(response):
    """Evita que el navegador cachee páginas autenticadas (para que logout funcione)."""
    if not request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if session.get("authenticated"):
            return redirect(url_for("index"))
        return render_template("login.html", error=None)
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if username == AUTH_USER and password == AUTH_PASSWORD:
        session["authenticated"] = True
        session["user"] = username
        session.permanent = True
        return redirect(url_for("index"))
    return render_template("login.html", error="Usuario o contraseña incorrectos")


@app.route("/logout")
def logout():
    session.clear()
    resp = redirect(url_for("login"))
    resp.delete_cookie(
        app.config.get("SESSION_COOKIE_NAME", "session"),
        path=app.config.get("SESSION_COOKIE_PATH", "/"),
    )
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@app.route("/healthz")
def healthz():
    return "ok", 200


# ── Persistent config (analysts) ──
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")
_settings_lock = threading.Lock()


def _load_settings():
    """Load settings from JSON file, fallback to config.py defaults."""
    with _settings_lock:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"analysts": list(N1_ANALYSTS)}


def _save_settings(data):
    with _settings_lock:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)


def get_analysts():
    return _load_settings().get("analysts", list(N1_ANALYSTS))


def get_analysts_n2():
    return _load_settings().get("analysts_n2", [])


def get_analysts_n3():
    return _load_settings().get("analysts_n3", [])


def get_analysts_n4():
    return _load_settings().get("analysts_n4", [])


def get_all_analysts():
    """Devuelve todos los analistas de todos los niveles (N1+N2+N3+N4)."""
    s = _load_settings()
    return (
        s.get("analysts", list(N1_ANALYSTS))
        + s.get("analysts_n2", [])
        + s.get("analysts_n3", [])
        + s.get("analysts_n4", [])
    )


# ── Config defaults (overridable from settings.json → "config" key) ──
CONFIG_DEFAULTS = {
    "per_page": 150,
    "work_start": "08:00",
    "work_end": "17:30",
    "work_end_fri": "14:00",
    "auto_check_interval": 30,
    "max_load_cap": 15,
    "max_daily_cap": 35,
    "stale_hours": 4,
    "schedule_busy_penalty": 3,
}


def get_config():
    """Devuelve la configuración actual (defaults + overrides de settings.json)."""
    settings = _load_settings()
    saved = settings.get("config", {})
    cfg = {**CONFIG_DEFAULTS, **saved}
    return cfg


def get_holidays():
    """Devuelve la lista de días festivos (formato 'YYYY-MM-DD')."""
    raw = _load_settings().get("holidays", [])
    # Soporta tanto strings como dicts {date, label}
    dates = []
    for h in raw:
        if isinstance(h, str):
            dates.append(h)
        elif isinstance(h, dict):
            dates.append(h.get("date", ""))
    return dates


def get_vacations():
    """Devuelve el dict de vacaciones: {email: [{start, end, label}]}."""
    return _load_settings().get("vacations", {})


def get_available_analysts(date_str=None):
    """Devuelve la lista de analistas N1 disponibles (no de vacaciones) para una fecha."""
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")
    analysts = get_analysts()
    vacations = get_vacations()
    available = []
    for a in analysts:
        on_vacation = False
        for v in vacations.get(a, []):
            if v.get("start", "") <= date_str <= v.get("end", ""):
                on_vacation = True
                break
        if not on_vacation:
            available.append(a)
    return available


def _parse_time_minutes(t_str):
    """Convierte 'HH:MM' a minutos desde medianoche."""
    parts = t_str.split(":")
    return int(parts[0]) * 60 + int(parts[1])


# ── Schedule (Excel) cache ──
_schedule_cache = {"data": None, "mtime": 0, "last_check": 0, "resolved_path": "", "week_refreshed": None}


def get_schedule_settings():
    """Devuelve la config de planificación desde settings.json."""
    return _load_settings().get("schedule", {})


def _resolve_schedule_path(template):
    """Sustituye {year} y {week} por el año e ISO week actuales."""
    if not template:
        return template
    now = datetime.now()
    iso_year, iso_week, _ = now.isocalendar()
    return template.replace("{year}", str(iso_year)).replace("{week}", str(iso_week).zfill(2))


def get_current_schedule():
    """Lee la planificación de la semana actual (cacheada, refresco por mtime).
    Soporta plantillas {year} y {week} en la ruta del Excel."""
    cfg = get_schedule_settings()
    raw_path = cfg.get("excel_path", "")
    if not raw_path:
        return None

    excel_path = _resolve_schedule_path(raw_path)
    _schedule_cache["resolved_path"] = excel_path

    now = time.time()
    if now - _schedule_cache["last_check"] < 60 and _schedule_cache["data"]:
        return _schedule_cache["data"]

    _schedule_cache["last_check"] = now
    try:
        mtime = os.path.getmtime(excel_path)
    except OSError:
        return _schedule_cache.get("data")

    if mtime != _schedule_cache["mtime"] or _schedule_cache["data"] is None:
        name_map = cfg.get("name_map", {})
        # Auto-generar name_map si está vacío
        if not name_map:
            all_emails = get_analysts()
            for tier in ("analysts_n2", "analysts_n3", "analysts_n4"):
                all_emails = all_emails + _load_settings().get(tier, [])
            name_map = auto_detect_names(excel_path, all_emails)
            if name_map:
                settings = _load_settings()
                settings.setdefault("schedule", {})["name_map"] = name_map
                _save_settings(settings)
        _schedule_cache["data"] = parse_schedule(excel_path, name_map)
        _schedule_cache["mtime"] = mtime

    return _schedule_cache["data"]


def get_busy_analysts(analyst_emails):
    """Determina qué analistas están ocupados con un rol según la planificación.

    Returns {email: "checklist"|"alert_monitoring"} solo para analistas en la lista.
    """
    schedule = get_current_schedule()
    if not schedule or schedule.get("error") or not schedule.get("days"):
        return {}

    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    day = schedule["days"].get(today_str)
    if not day:
        return {}

    emails_set = set(analyst_emails)
    hour_min = now.hour * 60 + now.minute
    busy = {}

    # Checklist: 08:00–09:00
    if 480 <= hour_min < 540:
        ck = day.get("checklist")
        if ck and ck in emails_set:
            busy[ck] = "checklist"

    # Alert monitoring AM: 08:00–14:00
    if 480 <= hour_min < 840:
        am = day.get("alert_am")
        if am and am in emails_set:
            busy[am] = "alert_monitoring"

    # Alert monitoring PM: 14:00–work_end
    if hour_min >= 840:
        pm = day.get("alert_pm")
        if pm and pm in emails_set:
            busy[pm] = "alert_monitoring"

    return busy


def get_today_schedule():
    """Devuelve los roles de hoy {checklist, alert_am, alert_pm, otrs} o None."""
    schedule = get_current_schedule()
    if not schedule or schedule.get("error"):
        return None
    return schedule.get("days", {}).get(datetime.now().strftime("%Y-%m-%d"))


# ── Auto-assign state ──
DAILY_STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "daily_state.json")

auto_assign_state = {
    "enabled": False,
    "log": [],
    "session_start": None,
    "session_log_file": None,  # path al fichero de log en disco (durante sesión activa)
    "stopped_msg": None,      # mensaje "Bloqueado hasta …" tras auto-stop
    "daily_assigned": {},      # {analyst_email: count} — tickets asignados hoy por el bot
    "daily_assigned_ids": {},  # {analyst_email: [ticket_id, ...]} — para calcular resueltos
    "daily_date": None,        # "YYYY-MM-DD" — se resetea si cambia el día
}
auto_assign_lock = threading.Lock()


def _save_daily_state():
    """Persiste contadores diarios a disco (llamar con auto_assign_lock adquirido)."""
    data = {
        "daily_assigned": auto_assign_state["daily_assigned"],
        "daily_assigned_ids": auto_assign_state["daily_assigned_ids"],
        "daily_date": auto_assign_state["daily_date"],
    }
    try:
        with open(DAILY_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


def _load_daily_state():
    """Carga contadores diarios desde disco al arrancar."""
    try:
        with open(DAILY_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        today = datetime.now().strftime("%Y-%m-%d")
        if data.get("daily_date") == today:
            auto_assign_state["daily_assigned"] = data.get("daily_assigned", {})
            auto_assign_state["daily_assigned_ids"] = data.get("daily_assigned_ids", {})
            auto_assign_state["daily_date"] = today
    except (FileNotFoundError, json.JSONDecodeError):
        pass


_load_daily_state()

# Carpeta base para históricos
HISTORICO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "historico")

MONTH_NAMES = {
    1: "01-enero", 2: "02-febrero", 3: "03-marzo", 4: "04-abril",
    5: "05-mayo", 6: "06-junio", 7: "07-julio", 8: "08-agosto",
    9: "09-septiembre", 10: "10-octubre", 11: "11-noviembre", 12: "12-diciembre",
}

# Orden de prioridad para auto-asignación (menor = más urgente)
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "other": 4}


OTRS_TICKET_URL = "https://otrs.alhambra-eidos.es/otrs/index.pl?Action=AgentTicketZoom;TicketID="


def send_teams_notification(severity, count, customer, analyst, ticket_numbers,
                            ticket_ids, titles=None, pending_count=0):
    """Envía notificación a un canal de Teams vía Incoming Webhook.

    Adaptive Card con barra de color, urgencia, hora y botón OTRS.
    """
    if not TEAMS_WEBHOOK_URL:
        return
    sev_upper = severity.upper()
    analyst_name = analyst.split('@')[0].replace('.', ' ').title()
    now_str = datetime.now().strftime("%H:%M")
    is_urgent = severity in ("critical", "high")
    sev_color = "attention" if is_urgent else "warning"
    sev_emoji = "🚨" if severity == "critical" else "🔴" if severity == "high" else "🟠"
    urgent_label = "  ‼️ URGENTE" if is_urgent else ""

    # Construir filas de tickets
    ticket_rows = []
    titles_list = list(titles or [])[:10]
    for i, num in enumerate(ticket_numbers[:10]):
        title = titles_list[i] if i < len(titles_list) else ""
        if len(title) > 80:
            title = title[:77] + "..."
        ticket_rows.append({
            "type": "ColumnSet",
            "spacing": "Small",
            "columns": [
                {"type": "Column", "width": "80px", "items": [
                    {"type": "TextBlock", "text": f"`{num}`",
                     "size": "Small", "weight": "Bolder"}
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": title, "size": "Small",
                     "wrap": True, "isSubtle": True}
                ]},
            ],
        })
    if len(ticket_ids) > 10:
        ticket_rows.append({
            "type": "TextBlock",
            "text": f"_+{len(ticket_ids) - 10} más..._",
            "size": "Small", "isSubtle": True,
        })

    # Botón
    btn_title = f"Abrir {ticket_numbers[0]} en OTRS" if count == 1 else "Abrir tickets en OTRS"
    btn_url = f"{OTRS_TICKET_URL}{ticket_ids[0]}" if ticket_ids else ""

    card = {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": [
                    {
                        "type": "Container",
                        "style": sev_color,
                        "bleed": True,
                        "items": [
                            {
                                "type": "ColumnSet",
                                "columns": [
                                    {"type": "Column", "width": "stretch", "items": [
                                        {"type": "TextBlock",
                                         "text": f"{sev_emoji} Alerta {sev_upper}{urgent_label}",
                                         "weight": "Bolder", "size": "Large", "color": sev_color},
                                    ]},
                                    {"type": "Column", "width": "auto", "items": [
                                        {"type": "TextBlock", "text": f"🕒 {now_str}",
                                         "horizontalAlignment": "Right", "isSubtle": True,
                                         "size": "Small"},
                                    ]},
                                ],
                            },
                        ],
                    },
                    {
                        "type": "ColumnSet",
                        "separator": True,
                        "columns": [
                            {"type": "Column", "width": "stretch", "items": [
                                {"type": "TextBlock", "text": "Cliente",
                                 "size": "Small", "isSubtle": True, "spacing": "None"},
                                {"type": "TextBlock", "text": f"**{customer}**",
                                 "size": "Medium", "spacing": "None"},
                            ]},
                            {"type": "Column", "width": "stretch", "items": [
                                {"type": "TextBlock", "text": "Asignado a",
                                 "size": "Small", "isSubtle": True, "spacing": "None"},
                                {"type": "TextBlock", "text": f"**<at>{analyst_name}</at>**",
                                 "size": "Medium", "spacing": "None"},
                            ]},
                        ],
                    },
                    {
                        "type": "ColumnSet",
                        "columns": [
                            {"type": "Column", "width": "stretch", "items": [
                                {"type": "TextBlock", "text": "Tickets",
                                 "size": "Small", "isSubtle": True, "spacing": "None"},
                                {"type": "TextBlock", "text": f"**{count}**",
                                 "size": "Medium", "spacing": "None"},
                            ]},
                            {"type": "Column", "width": "stretch", "items": [
                                {"type": "TextBlock", "text": "Pendientes",
                                 "size": "Small", "isSubtle": True, "spacing": "None"},
                                {"type": "TextBlock", "text": f"**{pending_count}**",
                                 "size": "Medium", "spacing": "None"},
                            ]},
                        ],
                    },
                ] + ticket_rows + ([
                    {
                        "type": "ActionSet",
                        "actions": [{"type": "Action.OpenUrl",
                                      "title": btn_title,
                                      "url": btn_url,
                                      "style": "positive"}],
                        "separator": True,
                    }
                ] if btn_url else []),
                "msteams": {
                    "entities": [
                        {
                            "type": "mention",
                            "text": f"<at>{analyst_name}</at>",
                            "mentioned": {
                                "id": analyst,
                                "name": analyst_name,
                            },
                        }
                    ]
                },
            },
        }],
    }
    try:
        resp = http_requests.post(TEAMS_WEBHOOK_URL, json=card, timeout=10)
        if resp.status_code not in (200, 202):
            auto_assign_log(f"Teams webhook error: HTTP {resp.status_code}")
    except Exception as e:
        auto_assign_log(f"Teams webhook error: {e}")


# ── Canal de monitorización (Teams) ──────────────────────────────────────

def _send_monitor(card_body):
    """Envía una Adaptive Card al canal de monitorización."""
    if not TEAMS_MONITOR_URL:
        return
    card = {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": card_body,
            },
        }],
    }
    try:
        resp = http_requests.post(TEAMS_MONITOR_URL, json=card, timeout=10)
        if resp.status_code not in (200, 202):
            auto_assign_log(f"Monitor webhook error: HTTP {resp.status_code}")
    except Exception as e:
        auto_assign_log(f"Monitor webhook error: {e}")


# ── Canal de set-up (Teams) ──────────────────────────────────────────────

def _get_external_ip():
    """Obtiene la IP pública del servidor."""
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            resp = http_requests.get(url, timeout=5)
            if resp.status_code == 200:
                return resp.text.strip()
        except Exception:
            continue
    return "No disponible"


def _send_setup(card_body):
    """Envía una Adaptive Card al canal de set-up."""
    if not TEAMS_SETUP_URL:
        return
    card = {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": card_body,
            },
        }],
    }
    try:
        resp = http_requests.post(TEAMS_SETUP_URL, json=card, timeout=10)
        if resp.status_code not in (200, 202):
            auto_assign_log(f"Setup webhook error: HTTP {resp.status_code}")
    except Exception as e:
        auto_assign_log(f"Setup webhook error: {e}")


def monitor_setup_info():
    """🔧 Envía info de set-up al canal: IP, credenciales, URL del bot."""
    ext_ip = _get_external_ip()
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M")
    bot_url = f"http://{ext_ip}:{WEB_PORT}"

    _send_setup([
        {
            "type": "Container",
            "style": "emphasis",
            "bleed": True,
            "items": [
                {"type": "ColumnSet", "columns": [
                    {"type": "Column", "width": "auto", "items": [
                        {"type": "TextBlock", "text": "🔧",
                         "size": "Large"},
                    ]},
                    {"type": "Column", "width": "stretch", "items": [
                        {"type": "TextBlock", "text": "**BOT OTRS — Set-up**",
                         "size": "Large", "weight": "Bolder"},
                        {"type": "TextBlock", "text": now_str,
                         "size": "Small", "isSubtle": True, "spacing": "None"},
                    ]},
                ]},
            ],
        },
        {
            "type": "ColumnSet",
            "separator": True,
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "IP Pública",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**`{ext_ip}`**",
                     "size": "Medium", "spacing": "None"},
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Puerto",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{WEB_PORT}**",
                     "size": "Medium", "spacing": "None"},
                ]},
            ],
        },
        {
            "type": "ColumnSet",
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Usuario",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**`{AUTH_USER}`**",
                     "size": "Medium", "spacing": "None"},
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Contraseña",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**`{AUTH_PASSWORD}`**",
                     "size": "Medium", "spacing": "None"},
                ]},
            ],
        },
        {
            "type": "ActionSet",
            "separator": True,
            "actions": [
                {"type": "Action.OpenUrl", "title": "🌐 Abrir BOT OTRS",
                 "url": bot_url, "style": "positive"},
            ],
        },
    ])


def monitor_bot_started(analysts, busy_analysts):
    """🟢 Notifica que el bot se ha activado."""
    now_str = datetime.now().strftime("%H:%M")
    role_labels = {"checklist": "CK", "alert_monitoring": "AM"}

    analyst_items = []
    for a in analysts:
        name = a.split("@")[0]
        role = busy_analysts.get(a)
        badge = f" `{role_labels.get(role, role)}`" if role else ""
        analyst_items.append(f"• {name}{badge}")

    _send_monitor([
        {
            "type": "Container",
            "style": "good",
            "bleed": True,
            "items": [
                {"type": "ColumnSet", "columns": [
                    {"type": "Column", "width": "stretch", "items": [
                        {"type": "TextBlock", "text": "🟢 **Bot activado**",
                         "size": "Large", "weight": "Bolder", "color": "Good"},
                    ]},
                    {"type": "Column", "width": "auto", "items": [
                        {"type": "TextBlock", "text": f"🕒 {now_str}",
                         "size": "Small", "isSubtle": True,
                         "horizontalAlignment": "Right"},
                    ]},
                ]},
            ],
        },
        {
            "type": "TextBlock",
            "text": "\n".join(analyst_items) if analyst_items else "Sin analistas",
            "size": "Small", "wrap": True, "separator": True,
        },
    ])

    # También enviar info de set-up al canal correspondiente
    try:
        monitor_setup_info()
    except Exception:
        pass


def monitor_bot_stopped(analysts):
    """🔴 Notifica que el bot se ha detenido con resumen del día."""
    now_str = datetime.now().strftime("%H:%M")

    with auto_assign_lock:
        daily_assigned = dict(auto_assign_state.get("daily_assigned", {}))

    real_load, stale, pending_ids, _ = _get_analyst_load(analysts)
    resolved = _calc_resolved(analysts, pending_ids)

    total_assigned = sum(daily_assigned.get(a, 0) for a in analysts)
    total_resolved = sum(resolved.get(a, 0) for a in analysts)
    total_pending = sum(real_load.get(a, 0) for a in analysts)
    pct = round(total_resolved / total_assigned * 100) if total_assigned else 0

    analyst_rows = []
    for a in sorted(analysts, key=lambda x: daily_assigned.get(x, 0), reverse=True):
        name = a.split("@")[0]
        asig = daily_assigned.get(a, 0)
        res = resolved.get(a, 0)
        pend = real_load.get(a, 0)
        st = stale.get(a, 0)
        p = round(res / asig * 100) if asig else 0
        warn = f" ⚠️{st}" if st else ""
        analyst_rows.append({
            "type": "ColumnSet",
            "spacing": "Small",
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": f"**{name}**", "size": "Small"},
                ]},
                {"type": "Column", "width": "auto", "items": [
                    {"type": "TextBlock",
                     "text": f"{asig}→{res}✓ ({p}%) · {pend}⏳{warn}",
                     "size": "Small", "isSubtle": True,
                     "horizontalAlignment": "Right"},
                ]},
            ],
        })

    _send_monitor([
        {
            "type": "Container",
            "style": "attention",
            "bleed": True,
            "items": [
                {"type": "ColumnSet", "columns": [
                    {"type": "Column", "width": "stretch", "items": [
                        {"type": "TextBlock", "text": "🔴 **Bot detenido**",
                         "size": "Large", "weight": "Bolder", "color": "Attention"},
                    ]},
                    {"type": "Column", "width": "auto", "items": [
                        {"type": "TextBlock", "text": f"🕒 {now_str}",
                         "size": "Small", "isSubtle": True,
                         "horizontalAlignment": "Right"},
                    ]},
                ]},
            ],
        },
        {
            "type": "ColumnSet",
            "separator": True,
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Asignados",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{total_assigned}**",
                     "size": "ExtraLarge", "weight": "Bolder", "spacing": "None"},
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Resueltos",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{total_resolved}** ({pct}%)",
                     "size": "ExtraLarge", "weight": "Bolder",
                     "spacing": "None", "color": "Good"},
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Pendientes",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{total_pending}**",
                     "size": "ExtraLarge", "weight": "Bolder", "spacing": "None"},
                ]},
            ],
        },
        {"type": "TextBlock", "text": "**Detalle por analista**",
         "size": "Small", "separator": True, "spacing": "Medium"},
    ] + analyst_rows)


def monitor_hourly_pulse(analysts):
    """📊 Envía pulso horario con estado actual."""
    now_str = datetime.now().strftime("%H:%M")

    with auto_assign_lock:
        daily_assigned = dict(auto_assign_state.get("daily_assigned", {}))

    real_load, stale, pending_ids, _ = _get_analyst_load(analysts)
    resolved = _calc_resolved(analysts, pending_ids)

    total_assigned = sum(daily_assigned.get(a, 0) for a in analysts)
    total_resolved = sum(resolved.get(a, 0) for a in analysts)
    total_pending = sum(real_load.get(a, 0) for a in analysts)

    total_stale = sum(stale.get(a, 0) for a in analysts)
    status_icon = "🟢" if total_stale == 0 else "🟡" if total_stale < 5 else "🔴"

    analyst_rows = []
    for a in sorted(analysts, key=lambda x: daily_assigned.get(x, 0), reverse=True):
        name = a.split("@")[0]
        asig = daily_assigned.get(a, 0)
        res = resolved.get(a, 0)
        pend = real_load.get(a, 0)
        st = stale.get(a, 0)
        warn = f" ⚠️{st}" if st else ""
        analyst_rows.append({
            "type": "ColumnSet",
            "spacing": "Small",
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": f"**{name}**", "size": "Small"},
                ]},
                {"type": "Column", "width": "auto", "items": [
                    {"type": "TextBlock",
                     "text": f"{asig}↑ {res}✓ {pend}⏳{warn}",
                     "size": "Small", "isSubtle": True,
                     "horizontalAlignment": "Right"},
                ]},
            ],
        })

    _send_monitor([
        {
            "type": "Container",
            "style": "emphasis",
            "bleed": True,
            "items": [
                {"type": "ColumnSet", "columns": [
                    {"type": "Column", "width": "stretch", "items": [
                        {"type": "TextBlock",
                         "text": f"{status_icon} **Pulso {now_str}**",
                         "size": "Medium", "weight": "Bolder"},
                    ]},
                ]},
            ],
        },
        {
            "type": "ColumnSet",
            "separator": True,
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Asignados",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{total_assigned}**",
                     "size": "Large", "weight": "Bolder", "spacing": "None"},
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Resueltos",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{total_resolved}**",
                     "size": "Large", "weight": "Bolder",
                     "spacing": "None", "color": "Good"},
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Pendientes",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{total_pending}**",
                     "size": "Large", "weight": "Bolder", "spacing": "None"},
                ]},
            ],
        },
    ] + analyst_rows)


def monitor_shift_change(old_am, new_am, analysts):
    """📋 Notifica cambio de turno AM/PM a las 14:00."""
    with auto_assign_lock:
        daily_assigned = dict(auto_assign_state.get("daily_assigned", {}))
    real_load, _, pending_ids, _ = _get_analyst_load(analysts)
    resolved = _calc_resolved(analysts, pending_ids)

    total_assigned = sum(daily_assigned.get(a, 0) for a in analysts)
    total_resolved = sum(resolved.get(a, 0) for a in analysts)

    old_name = old_am.split("@")[0] if old_am else "—"
    new_name = new_am.split("@")[0] if new_am else "—"

    _send_monitor([
        {
            "type": "Container",
            "style": "accent",
            "bleed": True,
            "items": [
                {"type": "TextBlock", "text": "📋 **Cambio de turno (14:00)**",
                 "size": "Medium", "weight": "Bolder", "color": "Accent"},
            ],
        },
        {
            "type": "ColumnSet",
            "separator": True,
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "Mañana →",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{old_name}**",
                     "size": "Medium", "spacing": "None"},
                ]},
                {"type": "Column", "width": "auto", "items": [
                    {"type": "TextBlock", "text": "➡️", "size": "Large",
                     "verticalContentAlignment": "Center"},
                ]},
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": "← Tarde",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": f"**{new_name}**",
                     "size": "Medium", "spacing": "None"},
                ]},
            ],
        },
        {
            "type": "TextBlock",
            "text": f"Parcial: **{total_assigned}** asignados · **{total_resolved}** resueltos",
            "size": "Small", "isSubtle": True, "separator": True,
        },
    ])


def monitor_operational_alert(message):
    """⚠️ Envía alerta operativa al canal de monitorización."""
    _send_monitor([
        {
            "type": "Container",
            "style": "warning",
            "bleed": True,
            "items": [
                {"type": "TextBlock", "text": "⚠️ **Alerta operativa**",
                 "size": "Medium", "weight": "Bolder", "color": "Warning"},
            ],
        },
        {"type": "TextBlock", "text": message, "wrap": True, "size": "Small",
         "separator": True},
    ])


def send_email_notification(severity, count, customer, analyst, ticket_numbers, ticket_ids):
    """Envía email individual al analista con los detalles del ticket."""
    cfg = SMTP_CONFIG
    if not cfg["user"] or not cfg["password"]:
        return
    sev_upper = severity.upper()
    analyst_name = analyst.split('@')[0].replace('.', ' ').title()
    emoji = "🔴" if severity == "critical" else "🟠"

    # Construir enlaces HTML a tickets
    links_html = []
    for num, tid in zip(ticket_numbers, ticket_ids):
        url = f"{OTRS_TICKET_URL}{tid}"
        links_html.append(f'<a href="{url}">{num}</a>')
    links_str = ", ".join(links_html[:10])
    if len(links_html) > 10:
        links_str += f" (+{len(links_html) - 10} más)"

    subject = f"{emoji} Alerta {sev_upper} — {count} ticket(s) de {customer}"
    html_body = f"""\
    <div style="font-family:Segoe UI,Arial,sans-serif;max-width:600px;">
        <h2 style="color:{'#dc3545' if severity == 'critical' else '#fd7e14'};">
            {emoji} Alerta {sev_upper}
        </h2>
        <table style="border-collapse:collapse;width:100%;margin:12px 0;">
            <tr><td style="padding:6px 12px;font-weight:bold;">Severidad</td><td style="padding:6px 12px;">{sev_upper}</td></tr>
            <tr style="background:#f8f9fa;"><td style="padding:6px 12px;font-weight:bold;">Cliente</td><td style="padding:6px 12px;">{customer}</td></tr>
            <tr><td style="padding:6px 12px;font-weight:bold;">Asignado a</td><td style="padding:6px 12px;">{analyst_name}</td></tr>
            <tr style="background:#f8f9fa;"><td style="padding:6px 12px;font-weight:bold;">Tickets</td><td style="padding:6px 12px;">{count}</td></tr>
            <tr><td style="padding:6px 12px;font-weight:bold;">Enlaces</td><td style="padding:6px 12px;">{links_str}</td></tr>
        </table>
        <p style="color:#6c757d;font-size:0.85em;">Mensaje automático del BOT OTRS</p>
    </div>"""

    msg = MIMEMultipart("alternative")
    msg["From"] = cfg["user"]
    msg["To"] = analyst
    msg["Subject"] = subject
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        with smtplib.SMTP(cfg["server"], cfg["port"], timeout=15) as smtp:
            smtp.starttls()
            smtp.login(cfg["user"], cfg["password"])
            smtp.send_message(msg)
    except Exception as e:
        auto_assign_log(f"Email error ({analyst}): {e}")


DAY_NAMES = {
    0: "lunes", 1: "martes", 2: "miércoles", 3: "jueves",
    4: "viernes", 5: "sábado", 6: "domingo",
}


def _work_hours_elapsed(create_time):
    """Calcula las horas laborables transcurridas desde create_time.

    Solo cuenta tiempo dentro de horario laboral (L-J work_start-work_end,
    V work_start-work_end_fri).  Sábados, domingos y festivos no cuentan.
    Si el ticket se creó fuera de horario, empieza a contar desde el
    siguiente inicio de jornada.
    """
    cfg = get_config()
    holidays = get_holidays()
    start_min = _parse_time_minutes(cfg["work_start"])
    end_min = _parse_time_minutes(cfg["work_end"])
    end_fri_min = _parse_time_minutes(cfg["work_end_fri"])
    now = datetime.now()

    if create_time >= now:
        return 0.0

    total_minutes = 0.0
    current = create_time

    while current.date() <= now.date():
        wd = current.weekday()
        date_str = current.strftime("%Y-%m-%d")
        is_today = current.date() == now.date()

        # Skip fines de semana y festivos
        if wd > 4 or date_str in holidays:
            current = current.replace(hour=0, minute=0, second=0) + timedelta(days=1)
            continue

        day_end = end_fri_min if wd == 4 else end_min

        # Determinar el momento de inicio de conteo en este día
        if current.date() == create_time.date():
            cur_min = current.hour * 60 + current.minute
            eff_start = max(cur_min, start_min)
        else:
            eff_start = start_min

        # Determinar el momento de fin de conteo en este día
        if is_today:
            now_min = now.hour * 60 + now.minute
            eff_end = min(now_min, day_end)
        else:
            eff_end = day_end

        if eff_end > eff_start:
            total_minutes += eff_end - eff_start

        current = current.replace(hour=0, minute=0, second=0) + timedelta(days=1)

    return total_minutes / 60.0


def _next_work_start_msg():
    """Devuelve un mensaje con cuándo se reanudará la auto-asignación."""
    cfg = get_config()
    holidays = get_holidays()
    now = datetime.now()
    # Buscar el siguiente día laborable (no finde, no festivo)
    candidate = now + timedelta(days=1)
    for _ in range(30):  # máximo 30 días de búsqueda
        wd = candidate.weekday()
        date_str = candidate.strftime("%Y-%m-%d")
        if wd <= 4 and date_str not in holidays:
            day_name = DAY_NAMES.get(wd, "")
            return f"Bloqueado hasta {day_name} {candidate.strftime('%d/%m')} a las {cfg['work_start']}"
        candidate += timedelta(days=1)
    return f"Bloqueado hasta nuevo aviso"


def is_work_hours():
    cfg = get_config()
    now = datetime.now()
    minutes = now.hour * 60 + now.minute
    weekday = now.weekday()  # 0=Mon, 4=Fri, 6=Sun
    if weekday > 4:  # Sab/Dom
        return False
    # Comprobar festivos
    if now.strftime("%Y-%m-%d") in get_holidays():
        return False
    start = _parse_time_minutes(cfg["work_start"])
    end = _parse_time_minutes(cfg["work_end_fri"]) if weekday == 4 else _parse_time_minutes(cfg["work_end"])
    return start <= minutes < end


def detect_severity(title):
    """Detecta la severidad de un ticket a partir del título."""
    t = title.upper()
    if re.search(r'\bCRITICAL\b', t):
        return "critical"
    if re.search(r'\bHIGH\b', t):
        return "high"
    if re.search(r'\bMEDIUM\b', t):
        return "medium"
    if re.search(r'\b(LOW|INFO|INFORMATIONAL)\b', t):
        return "low"
    return "other"


def normalize_alert_pattern(title):
    """Normaliza el título para agrupar alertas del mismo tipo.
    Elimina IPs, hashes, timestamps y números para que alertas similares
    se agrupen bajo el mismo patrón."""
    s = title
    # Quitar IPs (v4)
    s = re.sub(r'\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b', '', s)
    # Quitar direcciones MAC
    s = re.sub(r'\b[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}\b', '', s)
    # Quitar hashes largos (md5/sha)
    s = re.sub(r'\b[0-9a-fA-F]{32,}\b', '', s)
    # Quitar timestamps tipo 2026-02-23 08:00:00
    s = re.sub(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?', '', s)
    # Quitar números sueltos largos (>3 dígitos) que suelen ser IDs
    s = re.sub(r'\b\d{4,}\b', '', s)
    # Colapsar espacios
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def group_tickets(tickets):
    """Agrupa tickets por (customer_id, patrón_alerta) y ordena por severidad.
    Retorna lista de grupos: [{severity, customer_id, pattern, ticket_ids, titles}]
    ordenada de más crítico a menos."""
    groups = {}  # (customer, pattern) -> {severity, ticket_ids, titles}
    for t in tickets:
        customer = t.get("customer_id", "")
        customer_name = t.get("customer_name") or customer
        title = t.get("title", "")
        pattern = normalize_alert_pattern(title)
        key = (customer, pattern)
        sev = detect_severity(title)
        if key not in groups:
            groups[key] = {
                "severity": sev,
                "customer_id": customer,
                "customer_name": customer_name,
                "pattern": pattern,
                "ticket_ids": [],
                "ticket_numbers": [],
                "titles": set(),
            }
        else:
            # Prioridad más alta gana en el grupo
            if SEVERITY_ORDER.get(sev, 4) < SEVERITY_ORDER.get(groups[key]["severity"], 4):
                groups[key]["severity"] = sev
        groups[key]["ticket_ids"].append(t["ticket_id"])
        groups[key]["ticket_numbers"].append(t.get("ticket_number", ""))
        groups[key]["titles"].add(title)

    result = list(groups.values())
    result.sort(key=lambda g: SEVERITY_ORDER.get(g["severity"], 4))
    return result


def auto_assign_log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    entry = f"[{ts}] {msg}"
    with auto_assign_lock:
        auto_assign_state["log"].insert(0, entry)
        # Keep only last 100 entries in memory (for the live UI)
        auto_assign_state["log"] = auto_assign_state["log"][:100]
        # Append to disk log file (captures everything)
        fpath = auto_assign_state.get("session_log_file")
    if fpath:
        try:
            with open(fpath, "a", encoding="utf-8") as f:
                f.write(entry + "\n")
        except Exception:
            pass


def _open_session_log():
    """Abre (o reutiliza) el fichero de log de sesión del día.
    Si ya existe un log del mismo día, se añade un separador y se continúa.
    Debe llamarse al activar la auto-asignación (con lock ya adquirido)."""
    now = datetime.now()
    auto_assign_state["session_start"] = now
    year_dir = os.path.join(HISTORICO_DIR, str(now.year))
    month_dir = os.path.join(year_dir, MONTH_NAMES.get(now.month, f"{now.month:02d}"))
    os.makedirs(month_dir, exist_ok=True)

    day_prefix = f"{now.day:02d}_"

    # Buscar log existente del mismo día
    existing = None
    if os.path.isdir(month_dir):
        for f in os.listdir(month_dir):
            if f.startswith(day_prefix) and f.endswith(".log"):
                existing = os.path.join(month_dir, f)
                break

    if existing:
        # Reutilizar: añadir separador de nueva sesión
        with open(existing, "a", encoding="utf-8") as f:
            f.write(f"\n{'─' * 60}\n")
            f.write(f"Reanudación: {now.strftime('%d/%m/%Y %H:%M:%S')}\n")
            f.write(f"{'─' * 60}\n\n")
        # Preservar la hora de inicio original del primer log del día
        name = os.path.basename(existing)[:-4]  # sin .log
        parts = name.split("_", 1)
        if len(parts) == 2:
            first_start = parts[1].split("-")[0]
            auto_assign_state["_day_first_start"] = first_start
        auto_assign_state["session_log_file"] = existing
    else:
        # Crear nuevo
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


def _close_session_log():
    """Cierra la sesión de log: actualiza cabecera con hora fin y renombra fichero.
    Debe llamarse al desactivar (manual o auto-stop)."""
    with auto_assign_lock:
        filepath = auto_assign_state.get("session_log_file")
        session_start = auto_assign_state.get("session_start")
        auto_assign_state["session_log_file"] = None
    if not filepath or not os.path.isfile(filepath):
        return None
    now = datetime.now()
    # Actualizar las 3 primeras líneas con la hora de fin real
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) >= 3:
            lines[2] = f"Fin:    {now.strftime('%d/%m/%Y %H:%M:%S')}\n"
        with open(filepath, "w", encoding="utf-8") as f:
            f.writelines(lines)
    except Exception:
        pass
    # Renombrar con la hora de fin (usar inicio original del día si hay merge)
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
            new_path = filepath
    return new_path


def _get_analyst_load(analysts):
    """Devuelve (real_load, stale_counts, pending_ids, analyst_data).
    - real_load: {analyst: total_pending}
    - stale_counts: {analyst: num_tickets_estancados}
    - pending_ids: {analyst: set(ticket_ids)} — para calcular resueltos
    - analyst_data: datos completos de get_analyst_pending_tickets
    """
    cfg = get_config()
    stale_h = cfg["stale_hours"]
    data = get_analyst_pending_tickets(analysts)
    real_load = {}
    stale_counts = {}
    pending_ids = {}
    for a, info in data.items():
        count = info["count"]
        real_load[a] = count
        pending_ids[a] = {t["ticket_id"] for t in info.get("tickets", [])}
        stale = 0
        for t in info.get("tickets", []):
            # Si el ticket tiene respuesta real (email/nota), no es estancado
            if t.get("replied"):
                continue
            ref = t.get("last_agent_activity") or t.get("create_time")
            if ref and _work_hours_elapsed(ref) > stale_h:
                stale += 1
        stale_counts[a] = stale
    return real_load, stale_counts, pending_ids, data


def _pick_best_analyst(analysts, real_load, daily_assigned, max_cap, daily_cap,
                       severity=None, busy_analysts=None):
    """Elige el analista óptimo. Reparto justo por daily_assigned.
    Criterio: 1) menos asignaciones hoy (reparto equitativo)
              2) desempate: menos pendientes
              3) aleatorio
    Los caps (load/daily) solo generan avisos en log, NO filtran.
    Si busy_analysts {email: role}, se aplica penalización y exclusión."""
    busy_analysts = busy_analysts or {}

    available = list(analysts)

    # Para CRITICAL/HIGH, excluir analistas de alert monitoring
    if severity in ("critical", "high") and busy_analysts:
        non_monitoring = [a for a in available
                          if busy_analysts.get(a) != "alert_monitoring"]
        if non_monitoring:
            available = non_monitoring

    # Penalización: analistas ocupados tienen un penalty virtual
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
    """Resetea contadores diarios (llamar con auto_assign_lock adquirido)."""
    auto_assign_state["daily_assigned"] = {}
    auto_assign_state["daily_assigned_ids"] = {}
    auto_assign_state["daily_date"] = datetime.now().strftime("%Y-%m-%d")
    _save_daily_state()


def _calc_resolved(analysts, pending_ids):
    """Calcula cuántos tickets asignados hoy ya no están en pendientes.
    Retorna {analyst: resolved_count}."""
    resolved = {}
    assigned_ids = auto_assign_state.get("daily_assigned_ids", {})
    for a in analysts:
        today_ids = set(assigned_ids.get(a, []))
        still_pending = today_ids & pending_ids.get(a, set())
        resolved[a] = len(today_ids - still_pending)
    return resolved


def _log_daily_summary():
    """Escribe un resumen analítico en el log antes de cerrar la sesión."""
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
        return  # No hubo asignaciones, no escribir resumen

    pct_resolved = round(total_resolved / total_assigned * 100) if total_assigned else 0

    auto_assign_log("════════════════════════════════════════")
    auto_assign_log("📊 RESUMEN DE JORNADA")
    auto_assign_log("════════════════════════════════════════")
    auto_assign_log(
        f"Total: {total_assigned} asignados | {total_resolved} resueltos "
        f"({pct_resolved}%) | {total_pending} pendientes al cierre"
    )

    # Detalle por analista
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

    # Detalle por severidad (parseando el log de sesión en disco)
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
            pass

    auto_assign_log("════════════════════════════════════════")


def auto_assign_worker():
    """Background thread: bulk-assigns all new tickets grouped by alert pattern,
    sorted by severity, balanced by daily assignment count with hard load ceiling."""
    while True:
        cfg = get_config()
        time.sleep(cfg["auto_check_interval"])
        with auto_assign_lock:
            enabled = auto_assign_state["enabled"]
        if not enabled:
            continue
        if not is_work_hours():
            # ── Resumen de fin de jornada ──
            try:
                _log_daily_summary()
            except Exception:
                pass

            # Notificación de monitorización — bot detenido
            try:
                _stop_analysts = get_available_analysts() or get_analysts()
                if _stop_analysts:
                    monitor_bot_stopped(_stop_analysts)
            except Exception:
                pass

            # Auto-stop: desactivar y guardar histórico
            with auto_assign_lock:
                auto_assign_state["enabled"] = False
            msg = _next_work_start_msg()
            auto_assign_log(f"Fin de horario laboral — {msg}")
            saved = _close_session_log()
            with auto_assign_lock:
                auto_assign_state["stopped_msg"] = msg
            continue

        # Comprobar cambio de día → resetear contadores
        now_dt = datetime.now()
        today = now_dt.strftime("%Y-%m-%d")
        with auto_assign_lock:
            if auto_assign_state.get("daily_date") != today:
                _reset_daily_counters()
                auto_assign_log("Nuevo día — contadores diarios reseteados")

        # Lunes 08:00 → auto-refrescar planificación (nueva semana ISO)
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

        # ── Pulso horario y cambio de turno ──
        try:
            _current_hour = now_dt.hour
            with auto_assign_lock:
                _last_pulse = auto_assign_state.get("_last_pulse_hour")
            if _last_pulse is None or _current_hour != _last_pulse:
                with auto_assign_lock:
                    auto_assign_state["_last_pulse_hour"] = _current_hour
                # No enviar pulso la primera iteración (ya se envió notificación de inicio)
                if _last_pulse is not None:
                    _pulse_analysts = get_available_analysts() or get_analysts()
                    if _pulse_analysts:
                        monitor_hourly_pulse(_pulse_analysts)
                    # Cambio de turno a las 14:00
                    if _current_hour == 14 and _last_pulse < 14:
                        _today_sched = get_today_schedule()
                        if _today_sched:
                            _old_am = _today_sched.get("alert_am")
                            _new_am = _today_sched.get("alert_pm")
                            monitor_shift_change(_old_am, _new_am, _pulse_analysts)
        except Exception:
            pass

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

            # [FACTORY] Informe SOC N1 → asignar directamente a jorge.moreno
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

            # Filtrar informes mensuales vSOC (no se auto-asignan)
            filtered = []
            skipped_reports = 0
            for t in tickets:
                title_lower = t.get("title", "").lower()
                if "informative" in title_lower and "informe" in title_lower and "vsoc" in title_lower:
                    skipped_reports += 1
                else:
                    filtered.append(t)
            if skipped_reports:
                auto_assign_log(f"📄 {skipped_reports} informe(s) vSOC omitidos (asignación manual)")
            tickets = filtered

            groups = group_tickets(tickets)
            if not groups:
                continue

            max_cap = cfg["max_load_cap"]
            daily_cap = cfg["max_daily_cap"]

            # Consultar carga actual de cada analista
            real_load, stale, pending_ids, _ = _get_analyst_load(analysts)

            # Obtener métricas diarias
            with auto_assign_lock:
                daily_assigned = dict(auto_assign_state.get("daily_assigned", {}))
            resolved = _calc_resolved(analysts, pending_ids)

            # Log del ciclo con métricas diarias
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

            # Roles activos según planificación Excel
            busy_analysts = get_busy_analysts(analysts)
            if busy_analysts:
                role_labels = {"checklist": "CK", "alert_monitoring": "AM"}
                roles_str = ", ".join(
                    f"{a.split('@')[0]}={role_labels.get(r, r)}"
                    for a, r in busy_analysts.items()
                )
                auto_assign_log(f"📋 Roles activos: {roles_str}")

            # Alertas anti-abuse: analistas con tickets estancados
            stale_h = cfg["stale_hours"]
            _stale_details = []
            for a in analysts:
                if stale[a] > 0:
                    auto_assign_log(
                        f"⚠ {a.split('@')[0]} tiene {stale[a]} ticket(s) "
                        f"estancado(s) (>{stale_h}h sin resolver)"
                    )
                    _stale_details.append(f"{a.split('@')[0]}: {stale[a]}")
            # Alerta operativa si hay demasiados tickets estancados
            _total_stale = sum(stale.get(a, 0) for a in analysts)
            if _total_stale >= 5:
                monitor_operational_alert(
                    f"🔥 {_total_stale} tickets estancados (>{stale_h}h)\n"
                    + "\n".join(_stale_details)
                )

            # Avisos informativos (no afectan al reparto)
            overloaded = [a for a in analysts if real_load.get(a, 0) >= max_cap]
            if overloaded:
                names = ", ".join(a.split("@")[0] for a in overloaded)
                auto_assign_log(f"⚠ Pendientes altos (≥{max_cap}): {names}")

            capped_daily = [a for a in analysts
                            if daily_assigned.get(a, 0) >= daily_cap]
            if capped_daily:
                names = ", ".join(a.split("@")[0] for a in capped_daily)
                auto_assign_log(f"✅ Cuota diaria cumplida (≥{daily_cap}): {names}")

            # Identificar analista checklist para asignaciones forzadas (hasta 14:00)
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

                # "Fallo recepción de logs" → asignar al checklist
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

                # Firewall Denial → repartir ticket a ticket (son independientes)
                # Resto → asignar grupo entero a un analista (mismo caso)
                splittable = "firewall" in pattern and "denial" in pattern

                plan = {}  # analyst -> {"ids": [], "nums": []}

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
                    # Grupo entero a un analista
                    analyst = _pick_best_analyst(analysts, real_load, daily_assigned, max_cap, daily_cap,
                                                 severity=g["severity"], busy_analysts=busy_analysts)
                    plan[analyst] = {"ids": ids, "nums": nums}
                    real_load[analyst] = real_load.get(analyst, 0) + len(ids)
                    daily_assigned[analyst] = daily_assigned.get(analyst, 0) + len(ids)

                # Ejecutar asignaciones planificadas (una llamada API por analista)
                for analyst, batch in plan.items():
                    batch_ids = batch["ids"]
                    batch_nums = batch["nums"]
                    nums_str = ", ".join(batch_nums)
                    ok, msg, assigned_ids = assign_tickets(batch_ids, analyst)
                    actual = len(assigned_ids)
                    failed = len(batch_ids) - actual
                    if ok:
                        # Corregir contadores con la cantidad real asignada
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
                        # Notificar a Teams y email si es CRITICAL o HIGH
                        if g["severity"] in ("critical", "high") and actual > 0:
                            send_teams_notification(
                                g["severity"], actual, customer,
                                analyst, batch_nums, assigned_ids,
                                titles=g.get("titles"),
                                pending_count=real_load.get(analyst, 0),
                            )
                    else:
                        # Revertir contadores locales si falla todo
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


# Start background thread
_worker = threading.Thread(target=auto_assign_worker, daemon=True)
_worker.start()


def _shutdown_hook():
    """Cierra limpiamente el log de sesión al detener el proceso."""
    with auto_assign_lock:
        if auto_assign_state["enabled"]:
            auto_assign_state["enabled"] = False
    _close_session_log()


atexit.register(_shutdown_hook)


@app.route("/")
def index():
    """Página principal: lista de tickets nuevos con paginación."""
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", get_config()["per_page"], type=int)
    per_page = max(10, min(per_page, 500))  # clamp between 10 and 500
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


@app.route("/assign", methods=["POST"])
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


@app.route("/api/assign", methods=["POST"])
def api_assign():
    """Asigna tickets via AJAX — no recarga la página."""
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


@app.route("/analysts")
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

        # Construir reply_info desde los datos ya calculados por get_analyst_pending_tickets
        for a, info in analyst_data.items():
            replied = sum(1 for t in info.get("tickets", []) if t.get("replied"))
            reply_info[a] = {
                "total_pending": info["count"],
                "replied": replied,
                "unreplied": info["count"] - replied,
            }

        # Calcular tickets estancados (solo los NO tratados)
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


def _parse_log_stats(lines):
    """Extrae estadísticas de un log de sesión."""
    import re
    stats = {
        "total_ciclos": 0,
        "total_asignados": 0,
        "por_analista": {},      # {nombre: count}
        "por_severidad": {},     # {sev: count}
        "duracion": "",
        "inicio": "",
        "fin": "",
        "tickets_detectados": 0,  # total from "Ciclo: N tickets"
        "por_hora": {},           # {"08": count, "09": count, ...}
        "asignaciones": [],       # [{hora, sev, count, analyst, customer, tickets}, ...]
        "resumen": {},            # {nombre: {asignados, resueltos, pct, pendientes, estancados}}
        "total_resueltos": 0,
        "total_pendientes_cierre": 0,
    }

    re_assign = re.compile(
        r'\[(\w+)\]\s+(\d+)\s+ticket\(s\)\s+\((.+?)\)\s+→\s+(\S+)\s+\('
    )
    re_ticket_nums = re.compile(r'Nº:\s*(.+)$')
    re_ciclo = re.compile(r'Ciclo:\s+(\d+)\s+tickets?\s+→')
    re_completado = re.compile(r'Ciclo completado:\s+(\d+)\s+ticket')
    re_ts = re.compile(r'^\[(\d{2}):(\d{2}):(\d{2})\]')
    # Resumen de jornada: "[HH:MM:SS]   nombre: 23 asignados, 22 resueltos (96%), 1 pendientes"
    re_resumen = re.compile(
        r'(\S+):\s+(\d+)\s+asignados,\s+(\d+)\s+resueltos\s+\((\d+)%\),\s+(\d+)\s+pendientes'
    )
    re_total_resumen = re.compile(
        r'Total:\s+(\d+)\s+asignados\s+\|\s+(\d+)\s+resueltos\s+'
        r'\((\d+)%\)\s+\|\s+(\d+)\s+pendientes'
    )

    for line in lines:
        if line.startswith("Inicio:"):
            stats["inicio"] = line.split("Inicio:", 1)[1].strip()
        elif line.startswith("Fin:"):
            stats["fin"] = line.split("Fin:", 1)[1].strip()

        m_ciclo = re_ciclo.search(line)
        if m_ciclo:
            stats["total_ciclos"] += 1
            stats["tickets_detectados"] += int(m_ciclo.group(1))

        m_comp = re_completado.search(line)
        if m_comp:
            stats["total_asignados"] += int(m_comp.group(1))

        m_assign = re_assign.search(line)
        if m_assign:
            sev = m_assign.group(1)
            count = int(m_assign.group(2))
            customer = m_assign.group(3)
            analyst = m_assign.group(4)
            stats["por_analista"][analyst] = stats["por_analista"].get(analyst, 0) + count
            stats["por_severidad"][sev] = stats["por_severidad"].get(sev, 0) + count
            # Hora de la asignación
            m_ts = re_ts.match(line)
            hora = m_ts.group(1) if m_ts else "??"
            stats["por_hora"][hora] = stats["por_hora"].get(hora, 0) + count
            # Extraer números de ticket
            ticket_nums = []
            m_nums = re_ticket_nums.search(line)
            if m_nums:
                ticket_nums = [n.strip() for n in m_nums.group(1).split(",") if n.strip()]
            stats["asignaciones"].append({
                "hora": f"{hora}:{m_ts.group(2)}" if m_ts else "??:??",
                "sev": sev, "count": count,
                "analyst": analyst, "customer": customer,
                "tickets": ticket_nums,
            })

        # Resumen de jornada (bloque al final del log)
        m_res = re_resumen.search(line)
        if m_res:
            name = m_res.group(1)
            stats["resumen"][name] = {
                "asignados": int(m_res.group(2)),
                "resueltos": int(m_res.group(3)),
                "pct": int(m_res.group(4)),
                "pendientes": int(m_res.group(5)),
            }
            # Capturar estancados si aparece
            m_stale = re.search(r'(\d+)\s+estancados', line)
            if m_stale:
                stats["resumen"][name]["estancados"] = int(m_stale.group(1))

        m_total = re_total_resumen.search(line)
        if m_total:
            stats["total_resueltos"] = int(m_total.group(2))
            stats["total_pendientes_cierre"] = int(m_total.group(4))

    # Calcular duración
    if stats["inicio"] and stats["fin"]:
        try:
            from datetime import datetime
            fmt = "%d/%m/%Y %H:%M:%S"
            t0 = datetime.strptime(stats["inicio"], fmt)
            t1 = datetime.strptime(stats["fin"], fmt)
            delta = t1 - t0
            total_min = int(delta.total_seconds() // 60)
            h, m = divmod(total_min, 60)
            stats["duracion"] = f"{h}h {m:02d}m" if h else f"{m}m"
        except Exception:
            pass

    # Ordenar analistas por cantidad desc
    stats["por_analista"] = dict(
        sorted(stats["por_analista"].items(), key=lambda x: x[1], reverse=True)
    )

    return stats


@app.route("/historico")
def historico_view():
    """Visualizador de logs históricos de sesiones de auto-asignación."""
    tree = []  # [(year, [(month_name, [log_info, ...])])]
    if os.path.isdir(HISTORICO_DIR):
        years = sorted(os.listdir(HISTORICO_DIR), reverse=True)
        for y in years:
            year_path = os.path.join(HISTORICO_DIR, y)
            if not os.path.isdir(year_path):
                continue
            months_data = []
            month_dirs = sorted(os.listdir(year_path), reverse=True)
            for m in month_dirs:
                month_path = os.path.join(year_path, m)
                if not os.path.isdir(month_path):
                    continue
                logs = []
                for f in sorted(os.listdir(month_path), reverse=True):
                    if not f.endswith(".log"):
                        continue
                    # Parse filename: DD_HHMM-HHMM.log
                    name = f[:-4]  # strip .log
                    parts = name.split("_", 1)
                    day = parts[0] if parts else name
                    hours = parts[1].replace("-", " → ") if len(parts) > 1 else ""
                    # Format hours: 0854 → 1730  →  08:54 → 17:30
                    if hours:
                        h = hours.replace(" → ", "-")
                        segments = h.split("-")
                        if len(segments) == 2 and len(segments[0]) == 4 and len(segments[1]) == 4:
                            hours = f"{segments[0][:2]}:{segments[0][2:]} → {segments[1][:2]}:{segments[1][2:]}"
                    rel_path = f"{y}/{m}/{f}"
                    logs.append({"path": rel_path, "day": day, "hours": hours})
                if logs:
                    # Clean month name: "02-febrero" → "Febrero"
                    month_label = m.split("-", 1)[1].capitalize() if "-" in m else m
                    months_data.append((month_label, logs))
            if months_data:
                tree.append((y, months_data))

    # Selected file
    selected = request.args.get("file", "")
    lines = []
    selected_label = ""
    if selected:
        # Sanitize: prevent path traversal
        safe = selected.replace("\\", "/")
        if ".." not in safe:
            full_path = os.path.join(HISTORICO_DIR, safe)
            if os.path.isfile(full_path) and full_path.startswith(HISTORICO_DIR):
                try:
                    with open(full_path, "r", encoding="utf-8") as f:
                        lines = [l.rstrip() for l in f.readlines()]
                    selected_label = os.path.basename(full_path)
                except Exception:
                    pass

    stats = _parse_log_stats(lines) if lines else {}

    return render_template(
        "historico.html",
        tree=tree,
        selected=selected,
        selected_label=selected_label,
        lines=lines,
        stats=stats,
    )


def _read_log_safe(rel_path):
    """Lee un fichero de log con validación de path traversal. Retorna lista de lineas o None."""
    safe = rel_path.replace("\\", "/")
    if ".." in safe:
        return None
    full_path = os.path.join(HISTORICO_DIR, safe)
    if not os.path.isfile(full_path) or not full_path.startswith(HISTORICO_DIR):
        return None
    try:
        with open(full_path, "r", encoding="utf-8") as f:
            return [l.rstrip() for l in f.readlines()]
    except Exception:
        return None


@app.route("/api/historico/log")
def api_historico_log():
    """AJAX: devuelve contenido y stats de un log."""
    file_path = request.args.get("file", "")
    lines = _read_log_safe(file_path) if file_path else None
    if lines is None:
        return jsonify({"error": "Archivo no encontrado"}), 404
    stats = _parse_log_stats(lines)
    # Comprobar si es la sesión activa
    with auto_assign_lock:
        active_file = auto_assign_state.get("session_log_file", "")
    is_active = bool(active_file and file_path.replace("/", os.sep) in (active_file or ""))
    return jsonify({"lines": lines, "stats": stats, "is_active": is_active,
                     "label": os.path.basename(file_path)})


@app.route("/api/historico/summary")
def api_historico_summary():
    """Dashboard: stats agregadas de todas las sesiones de un mes (o todas)."""
    year = request.args.get("year", "")
    month = request.args.get("month", "")

    # Recopilar todos los logs del periodo
    all_stats = []
    if not os.path.isdir(HISTORICO_DIR):
        return jsonify({"sessions": 0})

    years = [year] if year else sorted(os.listdir(HISTORICO_DIR), reverse=True)
    for y in years:
        year_path = os.path.join(HISTORICO_DIR, y)
        if not os.path.isdir(year_path):
            continue
        month_dirs = [month] if month else sorted(os.listdir(year_path))
        for m in month_dirs:
            month_path = os.path.join(year_path, m)
            if not os.path.isdir(month_path):
                continue
            for f in sorted(os.listdir(month_path)):
                if not f.endswith(".log"):
                    continue
                fpath = os.path.join(month_path, f)
                try:
                    with open(fpath, "r", encoding="utf-8") as fh:
                        lines = [l.rstrip() for l in fh.readlines()]
                    s = _parse_log_stats(lines)
                    s["file"] = os.path.join(y, m, f)
                    s["filename"] = f
                    all_stats.append(s)
                except Exception:
                    pass

    # Agregar
    agg = {
        "sessions": len(all_stats),
        "total_asignados": sum(s["total_asignados"] for s in all_stats),
        "total_ciclos": sum(s["total_ciclos"] for s in all_stats),
        "total_detectados": sum(s["tickets_detectados"] for s in all_stats),
        "por_analista": {},
        "por_severidad": {},
        "por_hora": {},
        "por_dia": [],  # [{date, label, assigned, detected}]
    }
    for s in all_stats:
        for a, c in s.get("por_analista", {}).items():
            agg["por_analista"][a] = agg["por_analista"].get(a, 0) + c
        for sv, c in s.get("por_severidad", {}).items():
            agg["por_severidad"][sv] = agg["por_severidad"].get(sv, 0) + c
        for h, c in s.get("por_hora", {}).items():
            agg["por_hora"][h] = agg["por_hora"].get(h, 0) + c
        # Día de la sesión (del filename DD_HHMM-HHMM.log)
        fname = s.get("filename", "")
        day_part = fname.split("_")[0] if "_" in fname else ""
        hours_part = fname[:-4].split("_", 1)[1] if "_" in fname else ""
        agg["por_dia"].append({
            "file": s["file"],
            "day": day_part,
            "hours": hours_part,
            "assigned": s["total_asignados"],
            "detected": s["tickets_detectados"],
            "ciclos": s["total_ciclos"],
        })

    # Ordenar
    agg["por_analista"] = dict(sorted(agg["por_analista"].items(), key=lambda x: x[1], reverse=True))
    agg["por_dia"].sort(key=lambda x: x["file"])
    return jsonify(agg)


@app.route("/api/historico/compare")
def api_historico_compare():
    """Compara N sesiones seleccionadas. Devuelve datos para gráfico."""
    files = request.args.getlist("files")
    if not files:
        return jsonify({"error": "No files"}), 400
    sessions = []
    all_analysts = set()
    all_sevs = set()
    for fp in files[:10]:  # max 10
        lines = _read_log_safe(fp)
        if lines is None:
            continue
        s = _parse_log_stats(lines)
        label = os.path.basename(fp)[:-4] if fp.endswith(".log") else fp
        # Format label: 25_0800-1730 → 25 (08:00-17:30)
        parts = label.split("_", 1)
        if len(parts) == 2 and len(parts[1]) >= 9:
            h = parts[1]
            label = f"{parts[0]} ({h[:2]}:{h[2:4]}-{h[5:7]}:{h[7:9]})"
        sessions.append({"label": label, "file": fp, "stats": s})
        all_analysts.update(s.get("por_analista", {}).keys())
        all_sevs.update(s.get("por_severidad", {}).keys())
    return jsonify({"sessions": sessions, "analysts": sorted(all_analysts),
                     "severities": sorted(all_sevs)})


@app.route("/api/historico/export")
def api_historico_export():
    """Exporta las stats de una sesión como Excel (.xlsx) con estilo y gráficos."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.chart import BarChart, PieChart, Reference
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.series import DataPoint
    from openpyxl.utils import get_column_letter

    file_path = request.args.get("file", "")
    lines = _read_log_safe(file_path) if file_path else None
    if lines is None:
        return "Archivo no encontrado", 404
    stats = _parse_log_stats(lines)

    OTRS_BASE = "https://otrs.alhambra-eidos.es/otrs/index.pl?Action=AgentTicketZoom;TicketNumber="

    # ── Paleta de colores ──
    PRIMARY = "5B6273"
    PRIMARY_DARK = "474D5E"
    ACCENT = "BF8D07"
    ACCENT_LIGHT = "D9A51A"
    BG = "F6F7F6"
    WHITE = "FFFFFF"
    TEXT_DARK = "2D2F36"
    TEXT_LIGHT = "6B6E7A"
    BORDER_CLR = "E2E3E5"

    SEV_COLORS = {
        "CRITICAL": "7B1FA2", "HIGH": "C62828",
        "MEDIUM": "E65100", "LOW": "2E7D32",
    }

    # ── Estilos reutilizables ──
    thin_border = Border(
        left=Side(style="thin", color=BORDER_CLR),
        right=Side(style="thin", color=BORDER_CLR),
        top=Side(style="thin", color=BORDER_CLR),
        bottom=Side(style="thin", color=BORDER_CLR),
    )
    header_font = Font(name="Calibri", bold=True, color=WHITE, size=11)
    header_fill = PatternFill(start_color=PRIMARY, end_color=PRIMARY, fill_type="solid")
    header_align = Alignment(horizontal="center", vertical="center")
    accent_font = Font(name="Calibri", bold=True, color=ACCENT, size=12)
    title_font = Font(name="Calibri", bold=True, color=PRIMARY_DARK, size=14)
    subtitle_font = Font(name="Calibri", bold=True, color=PRIMARY, size=11)
    data_font = Font(name="Calibri", color=TEXT_DARK, size=11)
    muted_font = Font(name="Calibri", color=TEXT_LIGHT, size=10)
    data_align = Alignment(horizontal="center", vertical="center")
    left_align = Alignment(horizontal="left", vertical="center")
    wrap_align = Alignment(horizontal="left", vertical="center", wrap_text=True)
    accent_fill = PatternFill(start_color=ACCENT, end_color=ACCENT, fill_type="solid")
    bg_fill = PatternFill(start_color=BG, end_color=BG, fill_type="solid")
    white_fill = PatternFill(start_color=WHITE, end_color=WHITE, fill_type="solid")
    link_font = Font(name="Calibri", color="1565C0", underline="single", size=10)

    def style_header_row(ws, row, cols):
        for c in range(1, cols + 1):
            cell = ws.cell(row=row, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
            cell.border = thin_border

    def style_data_cell(ws, row, col, center=True):
        cell = ws.cell(row=row, column=col)
        cell.font = data_font
        cell.alignment = data_align if center else left_align
        cell.border = thin_border
        if row % 2 == 0:
            cell.fill = bg_fill
        else:
            cell.fill = white_fill
        return cell

    wb = Workbook()

    # ════════════════════════════════════════════════
    # HOJA 1: Resumen
    # ════════════════════════════════════════════════
    ws1 = wb.active
    ws1.title = "Resumen"
    ws1.sheet_properties.tabColor = PRIMARY

    # Título
    ws1.merge_cells("A1:D1")
    c = ws1["A1"]
    c.value = "OTRS BOT — Informe de Sesión"
    c.font = Font(name="Calibri", bold=True, color=WHITE, size=16)
    c.fill = PatternFill(start_color=PRIMARY_DARK, end_color=PRIMARY_DARK, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws1.row_dimensions[1].height = 36

    # Subtítulo
    ws1.merge_cells("A2:D2")
    c = ws1["A2"]
    c.value = os.path.basename(file_path)
    c.font = Font(name="Calibri", color=WHITE, size=11)
    c.fill = PatternFill(start_color=PRIMARY, end_color=PRIMARY, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws1.row_dimensions[2].height = 24

    # Ficha resumen — KPIs destacados
    ws1.row_dimensions[3].height = 6  # spacer

    kpi_labels = ["Asignados", "Resueltos", "Detectados", "Ciclos", "Duración"]
    total_res = stats.get("total_resueltos", 0)
    total_asig = stats.get("total_asignados", 0)
    pct_str = f"{round(total_res / total_asig * 100)}%" if total_asig and total_res else "—"
    kpi_values = [
        total_asig,
        f"{total_res} ({pct_str})" if total_res else "—",
        stats.get("tickets_detectados", 0),
        stats.get("total_ciclos", 0),
        stats.get("duracion", "—"),
    ]
    for i, (lbl, val) in enumerate(zip(kpi_labels, kpi_values), start=1):
        cell_val = ws1.cell(row=4, column=i, value=val)
        cell_val.font = Font(name="Calibri", bold=True, color=ACCENT, size=18)
        cell_val.alignment = Alignment(horizontal="center", vertical="center")
        cell_val.border = thin_border
        cell_val.fill = white_fill
        cell_lbl = ws1.cell(row=5, column=i, value=lbl)
        cell_lbl.font = Font(name="Calibri", color=TEXT_LIGHT, size=9)
        cell_lbl.alignment = Alignment(horizontal="center", vertical="center")
        cell_lbl.border = thin_border
        cell_lbl.fill = white_fill
    ws1.row_dimensions[4].height = 32
    ws1.row_dimensions[5].height = 18

    # Info de sesión
    resumen_data = [
        ("Sesión", os.path.basename(file_path)),
        ("Inicio", stats.get("inicio", "")),
        ("Fin", stats.get("fin", "")),
    ]
    start_row = 7
    for i, (label, value) in enumerate(resumen_data, start=start_row):
        cl = ws1.cell(row=i, column=1, value=label)
        cl.font = subtitle_font
        cl.alignment = left_align
        cl.border = thin_border
        cl.fill = bg_fill
        cv = ws1.cell(row=i, column=2, value=value)
        cv.font = data_font
        cv.alignment = data_align
        cv.border = thin_border
        cv.fill = white_fill

    ws1.column_dimensions["A"].width = 22
    ws1.column_dimensions["B"].width = 28
    ws1.column_dimensions["C"].width = 22
    ws1.column_dimensions["D"].width = 22
    ws1.column_dimensions["E"].width = 16

    resumen_analysts = stats.get("resumen", {})
    has_resumen = bool(resumen_analysts)

    # ── Tabla: por analista ──
    row_offset = start_row + len(resumen_data) + 1
    ws1.cell(row=row_offset, column=1, value="Asignaciones por Analista").font = title_font
    row_offset += 1
    if has_resumen:
        an_headers = ["Analista", "Asignados", "Resueltos", "% Resolución", "Pendientes"]
    else:
        an_headers = ["Analista", "Tickets asignados", "% del total"]
    for i, h in enumerate(an_headers, 1):
        ws1.cell(row=row_offset, column=i, value=h)
    style_header_row(ws1, row_offset, len(an_headers))
    ws1.row_dimensions[row_offset].height = 26
    row_offset += 1
    total_assigned = stats.get("total_asignados", 0) or 1
    for analyst, count in stats.get("por_analista", {}).items():
        short_name = analyst.split("@")[0]
        name_parts = short_name.replace(".", " ").title()
        style_data_cell(ws1, row_offset, 1, center=False).value = name_parts
        style_data_cell(ws1, row_offset, 2).value = count
        if has_resumen and short_name in resumen_analysts:
            r = resumen_analysts[short_name]
            style_data_cell(ws1, row_offset, 3).value = r["resueltos"]
            pct_cell = style_data_cell(ws1, row_offset, 4)
            pct_cell.value = r["pct"] / 100
            pct_cell.number_format = '0%'
            # Color rojo si < 50%, naranja < 75%, verde >= 75%
            if r["pct"] < 50:
                pct_cell.font = Font(name="Calibri", bold=True, color="C62828", size=11)
            elif r["pct"] < 75:
                pct_cell.font = Font(name="Calibri", bold=True, color="E65100", size=11)
            else:
                pct_cell.font = Font(name="Calibri", bold=True, color="2E7D32", size=11)
            style_data_cell(ws1, row_offset, 5).value = r["pendientes"]
        else:
            pct_cell = style_data_cell(ws1, row_offset, 3)
            pct_cell.value = count / total_assigned
            pct_cell.number_format = '0.0%'
        row_offset += 1

    # ── Tabla: por severidad ──
    row_offset += 1
    ws1.cell(row=row_offset, column=1, value="Distribución por Severidad").font = title_font
    row_offset += 1
    sev_headers = ["Severidad", "Tickets", "% del total"]
    for i, h in enumerate(sev_headers, 1):
        ws1.cell(row=row_offset, column=i, value=h)
    style_header_row(ws1, row_offset, 3)
    ws1.row_dimensions[row_offset].height = 26
    row_offset += 1
    for sev, count in stats.get("por_severidad", {}).items():
        c1 = style_data_cell(ws1, row_offset, 1, center=False)
        c1.value = sev
        sev_color = SEV_COLORS.get(sev.upper(), PRIMARY)
        c1.font = Font(name="Calibri", bold=True, color=sev_color, size=11)
        style_data_cell(ws1, row_offset, 2).value = count
        pct_cell = style_data_cell(ws1, row_offset, 3)
        pct_cell.value = count / total_assigned
        pct_cell.number_format = '0.0%'
        row_offset += 1

    # ── Tabla: por hora ──
    por_hora = stats.get("por_hora", {})
    if por_hora:
        row_offset += 1
        ws1.cell(row=row_offset, column=1, value="Actividad por Hora").font = title_font
        row_offset += 1
        hr_headers = ["Hora", "Tickets"]
        for i, h in enumerate(hr_headers, 1):
            ws1.cell(row=row_offset, column=i, value=h)
        style_header_row(ws1, row_offset, 2)
        ws1.row_dimensions[row_offset].height = 26
        row_offset += 1
        for hora, cnt in sorted(por_hora.items()):
            style_data_cell(ws1, row_offset, 1).value = f"{hora}:00"
            style_data_cell(ws1, row_offset, 2).value = cnt
            row_offset += 1

    # ════════════════════════════════════════════════
    # HOJA 2: Detalle de Asignaciones
    # ════════════════════════════════════════════════
    ws2 = wb.create_sheet("Detalle")
    ws2.sheet_properties.tabColor = ACCENT

    # Título
    ws2.merge_cells("A1:G1")
    c = ws2["A1"]
    c.value = "Detalle de Asignaciones"
    c.font = Font(name="Calibri", bold=True, color=WHITE, size=14)
    c.fill = PatternFill(start_color=ACCENT, end_color=ACCENT, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws2.row_dimensions[1].height = 32

    headers = ["#", "Hora", "Severidad", "Tickets", "Analista", "Cliente", "Abrir en OTRS"]
    for i, h in enumerate(headers, 1):
        ws2.cell(row=2, column=i, value=h)
    style_header_row(ws2, 2, len(headers))
    ws2.row_dimensions[2].height = 26

    asignaciones = stats.get("asignaciones", [])
    detail_row = 3
    for assign_idx, a in enumerate(asignaciones):
        ticket_nums = a.get("tickets", [])
        if not ticket_nums:
            # Single row sin tickets detallados
            style_data_cell(ws2, detail_row, 1).value = assign_idx + 1
            style_data_cell(ws2, detail_row, 2).value = a["hora"]
            sev_cell = style_data_cell(ws2, detail_row, 3, center=False)
            sev_cell.value = a["sev"]
            sev_clr = SEV_COLORS.get(a["sev"].upper(), PRIMARY)
            sev_cell.font = Font(name="Calibri", bold=True, color=sev_clr, size=11)
            style_data_cell(ws2, detail_row, 4).value = a["count"]
            name_parts = a["analyst"].split("@")[0].replace(".", " ").title()
            style_data_cell(ws2, detail_row, 5, center=False).value = name_parts
            style_data_cell(ws2, detail_row, 6, center=False).value = a["customer"]
            style_data_cell(ws2, detail_row, 7).value = "—"
            detail_row += 1
        else:
            # One row per ticket number for clickable links
            for t_idx, tnum in enumerate(ticket_nums):
                style_data_cell(ws2, detail_row, 1).value = assign_idx + 1
                style_data_cell(ws2, detail_row, 2).value = a["hora"]
                sev_cell = style_data_cell(ws2, detail_row, 3, center=False)
                sev_cell.value = a["sev"]
                sev_clr = SEV_COLORS.get(a["sev"].upper(), PRIMARY)
                sev_cell.font = Font(name="Calibri", bold=True, color=sev_clr, size=11)
                style_data_cell(ws2, detail_row, 4).value = 1
                name_parts = a["analyst"].split("@")[0].replace(".", " ").title()
                style_data_cell(ws2, detail_row, 5, center=False).value = name_parts
                style_data_cell(ws2, detail_row, 6, center=False).value = a["customer"]
                # Enlace OTRS
                link_cell = style_data_cell(ws2, detail_row, 7)
                link_cell.value = f"Ticket {tnum}"
                link_cell.hyperlink = f"{OTRS_BASE}{tnum}"
                link_cell.font = link_font
                detail_row += 1

    ws2.column_dimensions["A"].width = 5
    ws2.column_dimensions["B"].width = 10
    ws2.column_dimensions["C"].width = 14
    ws2.column_dimensions["D"].width = 10
    ws2.column_dimensions["E"].width = 24
    ws2.column_dimensions["F"].width = 16
    ws2.column_dimensions["G"].width = 28

    # Fila de totales
    if asignaciones:
        total_r = detail_row
        dark_fill = PatternFill(start_color=PRIMARY_DARK, end_color=PRIMARY_DARK, fill_type="solid")
        dark_font = Font(name="Calibri", bold=True, color=WHITE, size=11)
        for cc in range(1, len(headers) + 1):
            cell = ws2.cell(row=total_r, column=cc)
            cell.fill = dark_fill
            cell.border = thin_border
            cell.font = dark_font
            cell.alignment = data_align
        ws2.cell(row=total_r, column=3, value="TOTAL").alignment = Alignment(
            horizontal="right", vertical="center")
        total_cell = ws2.cell(row=total_r, column=4,
                              value=sum(a["count"] for a in asignaciones))
        total_cell.font = Font(name="Calibri", bold=True, color=WHITE, size=12)

    # ════════════════════════════════════════════════
    # HOJA 3: Log Completo
    # ════════════════════════════════════════════════
    ws_log = wb.create_sheet("Log")
    ws_log.sheet_properties.tabColor = TEXT_LIGHT

    ws_log.merge_cells("A1:B1")
    c = ws_log["A1"]
    c.value = "Log Completo de Sesión"
    c.font = Font(name="Calibri", bold=True, color=WHITE, size=14)
    c.fill = PatternFill(start_color=PRIMARY, end_color=PRIMARY, fill_type="solid")
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws_log.row_dimensions[1].height = 30

    ws_log.cell(row=2, column=1, value="Línea")
    ws_log.cell(row=2, column=2, value="Contenido")
    style_header_row(ws_log, 2, 2)

    for i, line in enumerate(lines, start=3):
        ws_log.cell(row=i, column=1, value=i - 2).font = muted_font
        ws_log.cell(row=i, column=1).alignment = data_align
        ws_log.cell(row=i, column=1).border = thin_border
        # Escapar líneas que Excel interpreta como fórmulas
        safe_line = line
        if safe_line and safe_line[0] in ('=', '+', '-', '@'):
            safe_line = "'" + safe_line
        lc = ws_log.cell(row=i, column=2)
        lc.value = safe_line
        lc.data_type = 's'
        lc.number_format = '@'
        lc.font = Font(name="Consolas", color=TEXT_DARK, size=9)
        lc.alignment = left_align
        lc.border = thin_border
        if i % 2 == 0:
            ws_log.cell(row=i, column=1).fill = bg_fill
            lc.fill = bg_fill

    ws_log.column_dimensions["A"].width = 8
    ws_log.column_dimensions["B"].width = 120

    # ════════════════════════════════════════════════
    # HOJA 4: Gráficos
    # ════════════════════════════════════════════════
    ws3 = wb.create_sheet("Gráficos")
    ws3.sheet_properties.tabColor = "2E7D32"

    # Layout: gráficos en cuadrícula 2 columnas
    # Columna C (col 3) y columna O (col 15) → 12 columnas de separación
    # Cada gráfico ocupa 11 columnas y 26 filas
    CHART_W = 18   # ancho en cm-ish openpyxl units
    CHART_H = 14   # alto
    CHART_ROW_SPAN = 28  # filas que reservar entre filas de gráficos
    COL_1 = "C"    # primera columna de gráficos
    COL_2 = "O"    # segunda columna de gráficos

    # ── Datos auxiliares (columnas A-B, ocultos al lado de los gráficos) ──
    # Bloque 1: Severidad
    ws3.cell(row=1, column=1, value="Severidad").font = subtitle_font
    ws3.cell(row=1, column=2, value="Tickets").font = subtitle_font
    sev_data = stats.get("por_severidad", {})
    for i, (sev, cnt) in enumerate(sev_data.items(), start=2):
        ws3.cell(row=i, column=1, value=sev).font = data_font
        ws3.cell(row=i, column=2, value=cnt).font = data_font
    chart_sev_end = 1 + len(sev_data)

    # Bloque 2: Analistas
    analyst_data = stats.get("por_analista", {})
    a_data_start = chart_sev_end + 2
    ws3.cell(row=a_data_start, column=1, value="Analista").font = subtitle_font
    ws3.cell(row=a_data_start, column=2, value="Tickets").font = subtitle_font
    for i, (analyst, cnt) in enumerate(analyst_data.items(), start=a_data_start + 1):
        name = analyst.split("@")[0].replace(".", " ").title()
        ws3.cell(row=i, column=1, value=name).font = data_font
        ws3.cell(row=i, column=2, value=cnt).font = data_font
    a_data_end = a_data_start + len(analyst_data)

    # Bloque 3: Horas
    por_hora = stats.get("por_hora", {})
    h_data_start = a_data_end + 2
    h_data_end = h_data_start
    if por_hora:
        ws3.cell(row=h_data_start, column=1, value="Hora").font = subtitle_font
        ws3.cell(row=h_data_start, column=2, value="Tickets").font = subtitle_font
        sorted_hours = sorted(por_hora.items())
        for i, (hora, cnt) in enumerate(sorted_hours, start=h_data_start + 1):
            ws3.cell(row=i, column=1, value=f"{hora}:00").font = data_font
            ws3.cell(row=i, column=2, value=cnt).font = data_font
        h_data_end = h_data_start + len(sorted_hours)

    # ── Gráfico 1: Pie severidad → C1 ──
    if sev_data:
        pie = PieChart()
        pie.title = "Distribución por Severidad"
        pie.style = 10
        pie.width = CHART_W
        pie.height = CHART_H
        labels = Reference(ws3, min_col=1, min_row=2, max_row=chart_sev_end)
        data_ref = Reference(ws3, min_col=2, min_row=1, max_row=chart_sev_end)
        pie.add_data(data_ref, titles_from_data=True)
        pie.set_categories(labels)
        pie.dataLabels = DataLabelList()
        pie.dataLabels.showPercent = True
        pie.dataLabels.showVal = True
        pie.dataLabels.showCatName = True
        sev_list = list(sev_data.keys())
        for idx_s, sev_key in enumerate(sev_list):
            clr = SEV_COLORS.get(sev_key.upper(), PRIMARY)
            pt = DataPoint(idx=idx_s)
            pt.graphicalProperties.solidFill = clr
            pie.series[0].data_points.append(pt)
        ws3.add_chart(pie, f"{COL_1}1")

    # ── Gráfico 2: Bar analistas → O1 ──
    if analyst_data:
        bar = BarChart()
        bar.type = "col"
        bar.title = "Tickets por Analista"
        bar.style = 10
        bar.width = CHART_W
        bar.height = CHART_H
        bar.y_axis.title = "Tickets"
        bar.x_axis.title = "Analista"
        data_ref = Reference(ws3, min_col=2, min_row=a_data_start,
                             max_row=a_data_end)
        cats = Reference(ws3, min_col=1, min_row=a_data_start + 1,
                         max_row=a_data_end)
        bar.add_data(data_ref, titles_from_data=True)
        bar.set_categories(cats)
        bar.shape = 4
        if bar.series:
            bar.series[0].graphicalProperties.solidFill = ACCENT
        bar.dataLabels = DataLabelList()
        bar.dataLabels.showVal = True
        ws3.add_chart(bar, f"{COL_2}1")

    # ── Gráfico 3: Bar horaria → C29 (segunda fila de gráficos) ──
    if por_hora:
        bar2 = BarChart()
        bar2.type = "col"
        bar2.title = "Distribución Horaria"
        bar2.style = 10
        bar2.width = CHART_W
        bar2.height = CHART_H
        bar2.y_axis.title = "Tickets"
        bar2.x_axis.title = "Hora"
        data_ref = Reference(ws3, min_col=2, min_row=h_data_start,
                             max_row=h_data_end)
        cats = Reference(ws3, min_col=1, min_row=h_data_start + 1,
                         max_row=h_data_end)
        bar2.add_data(data_ref, titles_from_data=True)
        bar2.set_categories(cats)
        if bar2.series:
            bar2.series[0].graphicalProperties.solidFill = PRIMARY
        bar2.dataLabels = DataLabelList()
        bar2.dataLabels.showVal = True
        ws3.add_chart(bar2, f"{COL_1}{1 + CHART_ROW_SPAN}")

    ws3.column_dimensions["A"].width = 20
    ws3.column_dimensions["B"].width = 12

    # ── Guardar en buffer ──
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    fname = os.path.basename(file_path).replace(".log", ".xlsx")
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.route("/api/stream/historico-live")
def sse_historico_live():
    """SSE: streaming del log de la sesión activa para el histórico."""
    def generate():
        last_size = 0
        while True:
            time.sleep(2)
            with auto_assign_lock:
                fpath = auto_assign_state.get("session_log_file")
                enabled = auto_assign_state["enabled"]
            if not enabled or not fpath:
                yield f"event: status\ndata: {json.dumps({'active': False})}\n\n"
                time.sleep(5)
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    content = f.read()
                if len(content) != last_size:
                    last_size = len(content)
                    lines = [l.rstrip() for l in content.splitlines()]
                    stats = _parse_log_stats(lines)
                    yield f"event: update\ndata: {json.dumps({'active': True, 'lines': lines, 'stats': stats})}\n\n"
            except Exception:
                pass

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/header-status")
@require_login
def api_header_status():
    """Devuelve el estado resumido para el header: total tickets + auto."""
    try:
        _, total = get_new_tickets(page=1, per_page=1)
    except Exception:
        total = 0
    with auto_assign_lock:
        auto = auto_assign_state["enabled"]
    return jsonify({"total_tickets": total, "auto_enabled": auto})


@app.route("/api/auto-assign", methods=["POST"])
def api_auto_assign():
    """Activar/desactivar auto-asignación."""
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled", False))

    with auto_assign_lock:
        was_enabled = auto_assign_state["enabled"]
        auto_assign_state["enabled"] = enabled

    if enabled and not was_enabled:
        # Inicio de sesión
        with auto_assign_lock:
            auto_assign_state["log"] = []
            auto_assign_state["stopped_msg"] = None
            _open_session_log()
            _reset_daily_counters()
        auto_assign_log("Auto-asignación ACTIVADA")
        # Notificación de monitorización
        try:
            _analysts = get_available_analysts() or get_analysts()
            _busy = get_busy_analysts(_analysts) if _analysts else {}
            monitor_bot_started(_analysts, _busy)
        except Exception:
            pass
    elif not enabled and was_enabled:
        # Fin de sesión → guardar histórico
        auto_assign_log("Auto-asignación DESACTIVADA")
        try:
            _analysts = get_available_analysts() or get_analysts()
            if _analysts:
                monitor_bot_stopped(_analysts)
        except Exception:
            pass
        _close_session_log()

    return jsonify({"enabled": enabled, "stopped_msg": auto_assign_state.get("stopped_msg")})


@app.route("/api/health-check")
def api_health_check():
    """Comprueba el estado completo del sistema: OTRS API, worker, cache, config."""
    import requests as _req
    from db import _cache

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
        health["checks"]["otrs_read"] = {
            "ok": r.status_code == 200, "ms": ms,
            "url": OTRS_API["base_url"].split("/nph-genericinterface")[0],
        }
    except Exception as e:
        health["checks"]["otrs_read"] = {"ok": False, "error": str(e)[:100]}
        health["ok"] = False

    # 2. OTRS Write API
    try:
        from config import OTRS_API_WRITE
        t0 = time.time()
        # Just test connectivity — HEAD-like minimal request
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

    # Overall status
    if not health["checks"].get("otrs_read", {}).get("ok"):
        health["ok"] = False

    return jsonify(health)


# ── Workspace (espacio de trabajo por analista) ──────────────────────────────

@app.route("/workspace")
def workspace_view():
    """Página de espacio de trabajo: tickets del analista seleccionado."""
    all_analysts = get_all_analysts()
    selected = request.args.get("analyst", "")
    tickets = []
    error = None
    if selected and selected in all_analysts:
        try:
            tickets = get_owner_tickets(selected)
        except Exception as e:
            error = f"Error cargando tickets: {e}"
    # Encode logo as base64 for embedding in HTML reports
    import base64, os
    logo_b64 = ""
    logo_path = os.path.join(app.static_folder, "logo.png")
    if os.path.exists(logo_path):
        with open(logo_path, "rb") as f:
            logo_b64 = base64.b64encode(f.read()).decode("ascii")
    return render_template(
        "workspace.html",
        all_analysts=all_analysts,
        selected=selected,
        tickets=tickets,
        error=error,
        vt_available=bool(VT_API_KEY),
        stellar_available=bool(STELLAR_URL and STELLAR_API_KEY),
        logo_b64=logo_b64,
        ws_templates=_load_settings().get("templates", []),
        stellar_users=_load_settings().get("stellar_users", {}),
    )


@app.route("/api/workspace/ticket/<int:ticket_id>/articles")
def api_ticket_articles(ticket_id):
    """Devuelve los artículos de un ticket (para leer cuerpo del email)."""
    from db import get_tickets_with_articles
    try:
        raw = get_tickets_with_articles([ticket_id])
        if not raw:
            return jsonify({"error": "Ticket no encontrado"}), 404
        t = raw[0]
        articles = t.get("Article", [])
        if isinstance(articles, dict):
            articles = [articles]
        result = []
        for art in articles:
            result.append({
                "article_id": art.get("ArticleID"),
                "sender_type": art.get("SenderType", ""),
                "article_type": art.get("ArticleType", ""),
                "from": art.get("From", ""),
                "subject": art.get("Subject", ""),
                "body": art.get("Body", ""),
                "created": art.get("Created", ""),
            })
        return jsonify({"articles": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _resolve_from_addr(email):
    """Devuelve 'Nombre Completo <email>' a partir del email del analista."""
    if not email:
        return ""
    settings = _load_settings()
    name_map = settings.get("schedule", {}).get("name_map", {})
    for full_name, mapped_email in name_map.items():
        if mapped_email == email:
            return f"{full_name} <{email}>"
    return email


@app.route("/api/workspace/ticket/<int:ticket_id>/note", methods=["POST"])
def api_add_note(ticket_id):
    """Añade una nota interna a un ticket."""
    data = request.get_json(silent=True) or {}
    subject = data.get("subject", "Triaje BOT-OTRS (semiautomático)").strip()
    body = data.get("body", "").strip()
    from_addr = _resolve_from_addr(data.get("from", "").strip())
    if not body:
        return jsonify({"error": "El cuerpo de la nota no puede estar vacío"}), 400
    try:
        result = add_note_to_ticket(ticket_id, subject, body, from_addr=from_addr)
        if result.get("TicketID") or result.get("ArticleID"):
            return jsonify({"ok": True})
        return jsonify({"error": result.get("Error", {}).get("ErrorMessage", "Error desconocido")}), 500
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/workspace/ticket/<int:ticket_id>/resolve", methods=["POST"])
def api_resolve_ticket(ticket_id):
    """Descarta un ticket: añade nota + cambia estado a descartado/no aplica + cola Junk."""
    data = request.get_json(silent=True) or {}
    note_body = data.get("note", "").strip()
    subject = data.get("subject", "Triaje BOT-OTRS (semiautomático)").strip()
    from_addr = _resolve_from_addr(data.get("from", "").strip())
    try:
        if note_body:
            add_note_to_ticket(ticket_id, subject, note_body, from_addr=from_addr)
        result = resolve_ticket(ticket_id)
        if result.get("TicketID"):
            return jsonify({"ok": True})
        return jsonify({"error": result.get("Error", {}).get("ErrorMessage", "Error desconocido")}), 500
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/workspace/virustotal/<path:ip>")
def api_virustotal_check(ip):
    """Consulta VirusTotal para una IP y devuelve si está reportada."""
    import ipaddress
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return jsonify({"error": "IP no válida"}), 400

    if not VT_API_KEY:
        return jsonify({"error": "API key de VirusTotal no configurada"}), 503

    try:
        headers = {"x-apikey": VT_API_KEY}
        r = http_requests.get(
            f"https://www.virustotal.com/api/v3/ip_addresses/{ip}",
            headers=headers,
            timeout=15,
        )
        if r.status_code == 404:
            return jsonify({"ip": ip, "found": False, "malicious": 0, "suspicious": 0, "reported": False})
        r.raise_for_status()
        data = r.json().get("data", {}).get("attributes", {})
        stats = data.get("last_analysis_stats", {})
        malicious = stats.get("malicious", 0)
        suspicious = stats.get("suspicious", 0)
        reported = (malicious + suspicious) > 0
        return jsonify({
            "ip": ip,
            "found": True,
            "malicious": malicious,
            "suspicious": suspicious,
            "reported": reported,
            "country": data.get("country", ""),
            "as_owner": data.get("as_owner", ""),
            "reputation": data.get("reputation", 0),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Stellar Cyber API ────────────────────────────────────────────────────────

@app.route("/api/workspace/stellar/case/<case_id>")
def api_stellar_case(case_id):
    """Devuelve datos del caso Stellar + alertas."""
    stellar = _get_stellar()
    if not stellar:
        return jsonify({"error": "Stellar Cyber no configurado"}), 503
    try:
        case = stellar.get_case(case_id)
        alerts = stellar.get_case_alerts(case_id, limit=200)
        return jsonify({"ok": True, "case": case, "alerts": alerts})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/workspace/stellar/case/<case_id>", methods=["PUT"])
def api_stellar_update_case(case_id):
    """Actualiza un caso Stellar (status, assignee, resolution)."""
    stellar = _get_stellar()
    if not stellar:
        return jsonify({"error": "Stellar Cyber no configurado"}), 503
    data = request.get_json(silent=True) or {}
    updates = {}
    if "status" in data:
        valid_statuses = {"New", "In Progress", "Resolved", "Cancelled", "Escalated"}
        if data["status"] not in valid_statuses:
            return jsonify({"error": f"Status inválido. Válidos: {valid_statuses}"}), 400
        updates["status"] = data["status"]
    if "resolution" in data:
        valid_res = {"", "False Positive", "Benign", "True Positive"}
        if data["resolution"] not in valid_res:
            return jsonify({"error": f"Resolution inválido. Válidos: {valid_res}"}), 400
        updates["resolution"] = data["resolution"]
    if "assignee" in data:
        updates["assignee"] = data["assignee"]
    if not updates:
        return jsonify({"error": "No hay campos para actualizar"}), 400
    try:
        result = stellar.update_case(case_id, updates)
        # Update alert statuses via update_ser
        if updates.get("status") in ("In Progress", "Resolved", "Cancelled"):
            alert_status = {"In Progress": "In Progress", "Resolved": "Closed", "Cancelled": "Closed"}.get(updates["status"], updates["status"])
            try:
                stellar.assign_case_alerts(case_id, status=alert_status)
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning("assign_case_alerts failed: %s", e)
        return jsonify({"ok": True, "case": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/workspace/stellar/resolve", methods=["POST"])
def api_stellar_resolve_combined():
    """Resolución combinada: cierra caso en Stellar + nota + cierra ticket OTRS."""
    data = request.get_json(silent=True) or {}
    ticket_id = data.get("ticket_id")
    case_id = data.get("case_id", "").strip()
    resolution = data.get("resolution", "False Positive")
    assignee = data.get("assignee", "").strip()
    comment = data.get("comment", "").strip()
    note_body = data.get("note", "").strip()
    subject = data.get("subject", "Triaje BOT-OTRS (semiautomático)").strip()
    from_addr = _resolve_from_addr(data.get("from", "").strip())

    if not ticket_id:
        return jsonify({"error": "ticket_id requerido"}), 400

    errors = []

    # 1. Close Stellar + OTRS en paralelo
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _stellar_close():
        """Cierra caso Stellar: update_case + alerts + comment."""
        stellar = _get_stellar()
        if not stellar:
            return
        updates = {"status": "Resolved", "resolution": resolution}
        if assignee:
            updates["assignee"] = assignee
        stellar.update_case(case_id, updates)
        try:
            stellar.assign_case_alerts(case_id, status="Closed")
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("assign_case_alerts on resolve failed: %s", exc)
        if comment:
            stellar.add_comment(case_id, comment)

    def _otrs_resolve():
        resolve_ticket(ticket_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        if case_id:
            futures[pool.submit(_stellar_close)] = "Stellar"
        futures[pool.submit(_otrs_resolve)] = "OTRS"

        for future in as_completed(futures):
            label = futures[future]
            try:
                future.result()
            except Exception as e:
                errors.append(f"{label}: {e}")

    if errors:
        return jsonify({"ok": False, "errors": errors}), 500
    return jsonify({"ok": True})


@app.route("/api/workspace/stellar/users")
def api_stellar_users():
    """Devuelve el mapa de analistas → user_id de Stellar."""
    settings = _load_settings()
    return jsonify(settings.get("stellar_users", {}))


# ── Contraste OTRS vs Stellar ───────────────────────────────────────────────

@app.route("/contraste")
@require_login
def contraste_view():
    """Página de contraste: tickets OTRS vs estado Stellar."""
    all_analysts = get_all_analysts()
    return render_template(
        "contraste.html",
        all_analysts=all_analysts,
        stellar_available=bool(STELLAR_URL and STELLAR_API_KEY),
    )


@app.route("/api/contraste/search", methods=["POST"])
@require_login
def api_contraste_search():
    """Busca tickets de un analista en un rango de fechas y contrasta con Stellar."""
    data = request.get_json(silent=True) or {}
    analyst = data.get("analyst", "").strip()
    date_from = data.get("date_from", "").strip()
    date_to = data.get("date_to", "").strip()

    if not analyst or not date_from or not date_to:
        return jsonify({"error": "Analista, fecha inicio y fecha fin son requeridos"}), 400

    # Validar formato de fechas
    try:
        dt_from = datetime.strptime(date_from, "%Y-%m-%d")
        dt_to = datetime.strptime(date_to, "%Y-%m-%d")
    except ValueError:
        return jsonify({"error": "Formato de fecha inválido (YYYY-MM-DD)"}), 400

    # No permitir buscar el día actual
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if dt_to >= today:
        dt_to = today - timedelta(days=1)
        date_to = dt_to.strftime("%Y-%m-%d")

    if dt_from > dt_to:
        return jsonify({"error": "La fecha inicio no puede ser posterior a la fecha fin"}), 400

    # Buscar tickets en OTRS
    tickets = get_tickets_by_owner_date_range(analyst, date_from, date_to)

    total_tickets = len(tickets)

    def generate():
        # Fase 1: tickets encontrados
        yield f"event: init\ndata: {json.dumps({'total': total_tickets})}\n\n"

        stellar = _get_stellar()
        results = []

        for idx, t in enumerate(tickets):
            entry = {
                "ticket_id": t["ticket_id"],
                "ticket_number": t["ticket_number"],
                "title": t["title"],
                "create_time": t["create_time"].strftime("%Y-%m-%d %H:%M") if t.get("create_time") else "",
                "otrs_state": t["close_state"],
                "queue": t["queue"],
                "stellar_link": t.get("stellar_link", ""),
                "stellar_case_id": t.get("stellar_case_id", ""),
                "stellar_status": "",
                "stellar_resolution": "",
                "incidencia": False,
                "incidencia_tipo": "",
            }

            # Consultar Stellar
            if stellar and entry["stellar_case_id"]:
                try:
                    case = stellar.get_case(entry["stellar_case_id"])
                    entry["stellar_status"] = case.get("status", "")
                    entry["stellar_resolution"] = case.get("resolution", "")
                except Exception:
                    entry["stellar_status"] = "Error al consultar"

            # Detectar incidencias
            otrs = entry["otrs_state"]
            st_status = entry["stellar_status"]

            if entry["stellar_case_id"] and not st_status:
                entry["incidencia"] = True
                entry["incidencia_tipo"] = "Error al obtener estado Stellar"
            elif entry["stellar_case_id"]:
                if otrs == "closed successful" and st_status not in ("Resolved",):
                    entry["incidencia"] = True
                    entry["incidencia_tipo"] = f"OTRS cerrado con éxito pero Stellar: {st_status}"
                elif otrs == "descartado/no aplica" and st_status not in ("Cancelled", "Resolved"):
                    entry["incidencia"] = True
                    entry["incidencia_tipo"] = f"OTRS descartado pero Stellar: {st_status}"

            results.append(entry)

            # Enviar progreso cada ticket
            yield f"event: progress\ndata: {json.dumps({'current': idx + 1, 'total': total_tickets, 'ticket': entry['ticket_number']})}\n\n"

        # Fase final: resultados completos
        ok_count = sum(1 for r in results if not r["incidencia"])
        inc_count = sum(1 for r in results if r["incidencia"])

        yield f"event: done\ndata: {json.dumps({'tickets': results, 'stats': {'total': total_tickets, 'ok': ok_count, 'incidencias': inc_count}})}\n\n"

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/settings")
def settings_view():
    """Página de configuración: gestión de analistas y parámetros."""
    analysts = get_analysts()
    analysts_n2 = get_analysts_n2()
    analysts_n3 = get_analysts_n3()
    analysts_n4 = get_analysts_n4()
    schedule_cfg = get_schedule_settings()
    settings = _load_settings()
    return render_template(
        "settings.html",
        analysts=analysts,
        analysts_n2=analysts_n2,
        analysts_n3=analysts_n3,
        analysts_n4=analysts_n4,
        config=get_config(),
        holidays=settings.get("holidays", []),
        vacations=get_vacations(),
        now_date=datetime.now().strftime("%Y-%m-%d"),
        schedule_path=schedule_cfg.get("excel_path", ""),
        schedule_penalty=get_config().get("schedule_busy_penalty", 3),
        ws_templates=settings.get("templates", []),
    )


TIER_KEYS = {"n1": "analysts", "n2": "analysts_n2", "n3": "analysts_n3", "n4": "analysts_n4"}


@app.route("/api/settings/analysts", methods=["POST"])
def api_add_analyst():
    """Añadir un analista a un nivel (n1/n2/n3)."""
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    tier = data.get("tier", "n1").lower()
    if not email or "@" not in email:
        return jsonify({"error": "Email no válido"}), 400
    key = TIER_KEYS.get(tier)
    if not key:
        return jsonify({"error": "Nivel no válido (n1/n2/n3)"}), 400

    settings = _load_settings()
    # Comprobar que no existe en NINGÚN nivel
    tier_labels = {"analysts": "N1", "analysts_n2": "N2", "analysts_n3": "N3", "analysts_n4": "N4"}
    for k in TIER_KEYS.values():
        if email in settings.get(k, []):
            return jsonify({"error": f"El analista ya existe en {tier_labels.get(k, k)}"}), 409

    analysts = settings.get(key, [])
    analysts.append(email)
    settings[key] = analysts
    _save_settings(settings)
    return jsonify({"analysts": analysts})


@app.route("/api/settings/analysts", methods=["DELETE"])
def api_remove_analyst():
    """Eliminar un analista de cualquier nivel (genera tributo si se indican fechas)."""
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    tier = data.get("tier", "n1").lower()
    date_from = data.get("date_from", "").strip()
    date_to = data.get("date_to", "").strip()
    if not email:
        return jsonify({"error": "Email requerido"}), 400
    key = TIER_KEYS.get(tier)
    if not key:
        return jsonify({"error": "Nivel no válido (n1/n2/n3)"}), 400

    settings = _load_settings()
    analysts = settings.get(key, [])
    if email not in analysts:
        return jsonify({"error": "Analista no encontrado en ese nivel"}), 404

    analysts.remove(email)
    settings[key] = analysts
    _save_settings(settings)

    # Generar tributo si se proporcionaron fechas
    tribute_file = None
    if date_from and date_to:
        local_part = email.split("@")[0]
        name = local_part.replace(".", " ").title()
        try:
            path = generate_tribute(name, date_from, date_to)
            tribute_file = os.path.basename(path)
        except Exception:
            pass  # no bloquear la eliminación por fallo en tributo

    return jsonify({"analysts": analysts, "tribute": tribute_file})


@app.route("/tributes/<path:filename>")
@require_login
def serve_tribute(filename):
    """Servir imágenes de tributos."""
    safe = os.path.basename(filename)
    tribute_path = os.path.join("tributes", safe)
    if not os.path.isfile(tribute_path):
        return "Not found", 404
    return send_file(tribute_path, mimetype="image/png")


@app.route("/api/tributes")
@require_login
def api_list_tributes():
    """Listar todos los tributos generados."""
    tributes_dir = "tributes"
    if not os.path.isdir(tributes_dir):
        return jsonify([])
    files = []
    for f in sorted(os.listdir(tributes_dir)):
        if f.lower().endswith(".png"):
            name_part = f.replace("_tribute.png", "").replace("_", " ").title()
            stat = os.stat(os.path.join(tributes_dir, f))
            files.append({
                "filename": f,
                "name": name_part,
                "url": f"/tributes/{f}",
                "created": datetime.fromtimestamp(stat.st_mtime).strftime("%d/%m/%Y"),
            })
    return jsonify(files)


@app.route("/api/settings/vacations", methods=["POST"])
def api_add_vacation():
    """Añadir un periodo de vacaciones para un analista."""
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    start = data.get("start", "").strip()
    end = data.get("end", "").strip()
    label = data.get("label", "").strip()

    if not email or "@" not in email:
        return jsonify({"error": "Email no válido"}), 400
    if email not in get_all_analysts():
        return jsonify({"error": "Analista no encontrado"}), 404
    try:
        d_start = datetime.strptime(start, "%Y-%m-%d")
        d_end = datetime.strptime(end, "%Y-%m-%d")
    except (ValueError, TypeError):
        return jsonify({"error": "Formato de fecha no válido (YYYY-MM-DD)"}), 400
    if d_end < d_start:
        return jsonify({"error": "La fecha fin no puede ser anterior a la de inicio"}), 400

    settings = _load_settings()
    vacations = settings.get("vacations", {})
    analyst_vacs = vacations.get(email, [])
    # Comprobar solapamiento
    for v in analyst_vacs:
        if not (end < v["start"] or start > v["end"]):
            return jsonify({"error": f"Se solapa con vacaciones existentes ({v['start']} → {v['end']})"}), 409
    analyst_vacs.append({"start": start, "end": end, "label": label})
    analyst_vacs.sort(key=lambda v: v["start"])
    vacations[email] = analyst_vacs
    settings["vacations"] = vacations
    _save_settings(settings)
    return jsonify({"vacations": vacations})


@app.route("/api/settings/vacations", methods=["DELETE"])
def api_remove_vacation():
    """Eliminar un periodo de vacaciones."""
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    start = data.get("start", "").strip()
    if not email or not start:
        return jsonify({"error": "Email y fecha inicio requeridos"}), 400

    settings = _load_settings()
    vacations = settings.get("vacations", {})
    analyst_vacs = vacations.get(email, [])
    before = len(analyst_vacs)
    analyst_vacs = [v for v in analyst_vacs if v["start"] != start]
    if len(analyst_vacs) == before:
        return jsonify({"error": "Vacaciones no encontradas"}), 404
    if analyst_vacs:
        vacations[email] = analyst_vacs
    else:
        vacations.pop(email, None)
    settings["vacations"] = vacations
    _save_settings(settings)
    return jsonify({"vacations": vacations})


@app.route("/api/settings/holidays", methods=["POST"])
def api_add_holiday():
    """Añadir un día festivo."""
    data = request.get_json(silent=True) or {}
    date_str = data.get("date", "").strip()
    label = data.get("label", "").strip()
    # Validar formato YYYY-MM-DD
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except (ValueError, TypeError):
        return jsonify({"error": "Formato de fecha no válido (YYYY-MM-DD)"}), 400

    settings = _load_settings()
    holidays = settings.get("holidays", [])
    # holidays puede ser lista de strings o lista de dicts
    # Migramos a lista de dicts {date, label}
    normalized = []
    for h in holidays:
        if isinstance(h, str):
            normalized.append({"date": h, "label": ""})
        else:
            normalized.append(h)
    # Comprobar duplicado
    if any(h["date"] == date_str for h in normalized):
        return jsonify({"error": "Ese día festivo ya existe"}), 409
    normalized.append({"date": date_str, "label": label})
    normalized.sort(key=lambda h: h["date"])
    settings["holidays"] = normalized
    _save_settings(settings)
    return jsonify({"holidays": normalized})


@app.route("/api/settings/holidays", methods=["DELETE"])
def api_remove_holiday():
    """Eliminar un día festivo."""
    data = request.get_json(silent=True) or {}
    date_str = data.get("date", "").strip()
    if not date_str:
        return jsonify({"error": "Fecha requerida"}), 400

    settings = _load_settings()
    holidays = settings.get("holidays", [])
    normalized = []
    for h in holidays:
        if isinstance(h, str):
            normalized.append({"date": h, "label": ""})
        else:
            normalized.append(h)
    before = len(normalized)
    normalized = [h for h in normalized if h["date"] != date_str]
    if len(normalized) == before:
        return jsonify({"error": "Festivo no encontrado"}), 404
    settings["holidays"] = normalized
    _save_settings(settings)
    return jsonify({"holidays": normalized})


@app.route("/api/settings/config", methods=["POST"])
def api_update_config():
    """Actualizar parámetros de configuración."""
    data = request.get_json(silent=True) or {}
    settings = _load_settings()
    saved = settings.get("config", {})

    # Validar y aplicar cada campo
    validators = {
        "per_page": lambda v: isinstance(v, int) and 10 <= v <= 500,
        "work_start": lambda v: isinstance(v, str) and len(v.split(":")) == 2,
        "work_end": lambda v: isinstance(v, str) and len(v.split(":")) == 2,
        "work_end_fri": lambda v: isinstance(v, str) and len(v.split(":")) == 2,
        "auto_check_interval": lambda v: isinstance(v, int) and 10 <= v <= 300,
        "max_load_cap": lambda v: isinstance(v, int) and 1 <= v <= 100,
        "max_daily_cap": lambda v: isinstance(v, int) and 5 <= v <= 200,
        "stale_hours": lambda v: isinstance(v, (int, float)) and 0.5 <= v <= 48,
        "schedule_busy_penalty": lambda v: isinstance(v, int) and 0 <= v <= 20,
    }
    errors = []
    for key, validate in validators.items():
        if key in data:
            val = data[key]
            if validate(val):
                saved[key] = val
            else:
                errors.append(f"{key}: valor no válido")

    if errors:
        return jsonify({"error": "; ".join(errors)}), 400

    settings["config"] = saved
    _save_settings(settings)
    return jsonify({"config": {**CONFIG_DEFAULTS, **saved}})


# ── Schedule API ─────────────────────────────────────────────────────────

@app.route("/api/schedule")
def api_schedule():
    """Devuelve la planificación actual + estado."""
    cfg = get_schedule_settings()
    schedule = get_current_schedule()
    today_roles = get_today_schedule()
    busy = get_busy_analysts(get_analysts()) if today_roles else {}
    return jsonify({
        "excel_path": cfg.get("excel_path", ""),
        "resolved_path": _schedule_cache.get("resolved_path", ""),
        "name_map": cfg.get("name_map", {}),
        "schedule": schedule,
        "today": today_roles,
        "busy_now": busy,
        "has_openpyxl": HAS_OPENPYXL,
    })


@app.route("/api/settings/schedule", methods=["POST"])
def api_save_schedule():
    """Guardar ruta del Excel y mapeo de nombres."""
    data = request.get_json(silent=True) or {}
    settings = _load_settings()
    schedule_cfg = settings.get("schedule", {})

    if "excel_path" in data:
        path = data["excel_path"].strip()
        schedule_cfg["excel_path"] = path

    if "name_map" in data and isinstance(data["name_map"], dict):
        schedule_cfg["name_map"] = data["name_map"]

    settings["schedule"] = schedule_cfg
    _save_settings(settings)

    # Forzar recarga del cache
    _schedule_cache["mtime"] = 0
    _schedule_cache["data"] = None

    schedule = get_current_schedule()
    return jsonify({"ok": True, "schedule": schedule})


@app.route("/api/schedule/detect-names", methods=["POST"])
def api_detect_names():
    """Auto-detectar mapeo nombre→email desde el Excel."""
    cfg = get_schedule_settings()
    excel_path = cfg.get("excel_path", "")
    if not excel_path:
        return jsonify({"error": "No hay ruta de Excel configurada"}), 400

    known_emails = get_all_analysts()
    resolved = _resolve_schedule_path(excel_path)
    mapping = auto_detect_names(resolved, known_emails)
    return jsonify({"mapping": mapping})


@app.route("/api/states")
def api_states():
    """Endpoint auxiliar: ver todos los estados disponibles."""
    try:
        states = get_all_states()
        return jsonify(states)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── SSE: Server-Sent Events para actualizaciones en tiempo real ──────────

def _sse_auto_log_stream():
    """Genera eventos SSE con el log de auto-asignación y estado."""
    last_log_len = 0
    last_enabled = None
    last_stopped = None
    while True:
        time.sleep(2)
        with auto_assign_lock:
            log = list(auto_assign_state["log"])
            enabled = auto_assign_state["enabled"]
            stopped = auto_assign_state.get("stopped_msg")
        # Enviar estado si cambió
        if enabled != last_enabled or stopped != last_stopped:
            last_enabled = enabled
            last_stopped = stopped
            yield f"event: status\ndata: {json.dumps({'enabled': enabled, 'stopped_msg': stopped})}\n\n"
        # Enviar nuevas líneas de log
        cur_len = len(log)
        if cur_len != last_log_len:
            last_log_len = cur_len
            yield f"event: log\ndata: {json.dumps({'lines': log})}\n\n"


@app.route("/api/stream/auto-log")
def sse_auto_log():
    """SSE endpoint para el log de auto-asignación en tiempo real."""
    return Response(
        _sse_auto_log_stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/resolution-metrics")
def api_resolution_metrics():
    """Métricas de resolución de tickets cerrados/descartados hoy + estado de respuestas."""
    analysts = get_analysts()

    # 1. Métricas de resolución (cerrados + descartados)
    try:
        resolved_data = get_analyst_resolved_today(analysts)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    # 2. Detección de respuestas en tickets pendientes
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

    # Media global
    global_avg = sum(total_res_minutes) / len(total_res_minutes) if total_res_minutes else None

    return jsonify({
        "analysts": metrics,
        "total_closed": total_closed,
        "total_discarded": total_discarded,
        "total_treated": total_closed + total_discarded,
        "global_avg_resolution": _fmt_minutes(global_avg),
    })


# ── Templates CRUD ──────────────────────────────────────────────
@app.route("/api/settings/templates", methods=["GET"])
def api_get_templates():
    """Return workspace templates list."""
    settings = _load_settings()
    return jsonify(settings.get("templates", []))


@app.route("/api/settings/templates", methods=["POST"])
def api_add_template():
    """Add or update a workspace template."""
    data = request.get_json(silent=True) or {}
    name = data.get("name", "").strip()
    text = data.get("text", "").strip()
    has_x = bool(data.get("has_x", False))
    tpl_id = data.get("id", "").strip()
    if not name or not text:
        return jsonify({"error": "Nombre y texto son obligatorios"}), 400

    settings = _load_settings()
    templates = settings.get("templates", [])

    if tpl_id:
        # Update existing
        found = False
        for t in templates:
            if t["id"] == tpl_id:
                t["name"] = name
                t["text"] = text
                t["has_x"] = has_x
                found = True
                break
        if not found:
            return jsonify({"error": "Plantilla no encontrada"}), 404
    else:
        # New template — generate id
        import re as _re
        slug = _re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        tpl_id = slug or f"tpl_{len(templates)}"
        # Ensure unique id
        existing_ids = {t["id"] for t in templates}
        base = tpl_id
        counter = 1
        while tpl_id in existing_ids:
            tpl_id = f"{base}_{counter}"
            counter += 1
        templates.append({"id": tpl_id, "name": name, "text": text, "has_x": has_x})

    settings["templates"] = templates
    _save_settings(settings)
    return jsonify({"ok": True, "templates": templates})


@app.route("/api/settings/templates", methods=["DELETE"])
def api_delete_template():
    """Delete a workspace template by id."""
    data = request.get_json(silent=True) or {}
    tpl_id = data.get("id", "").strip()
    if not tpl_id:
        return jsonify({"error": "ID de plantilla requerido"}), 400

    settings = _load_settings()
    templates = settings.get("templates", [])
    new_list = [t for t in templates if t["id"] != tpl_id]
    if len(new_list) == len(templates):
        return jsonify({"error": "Plantilla no encontrada"}), 404

    settings["templates"] = new_list
    _save_settings(settings)
    return jsonify({"ok": True, "templates": new_list})


if __name__ == "__main__":
    print(f"=== OTRS BOT - Asignador de Tickets ===")
    print(f"Abre http://localhost:{WEB_PORT} en tu navegador")
    app.run(host="0.0.0.0", port=WEB_PORT, debug=FLASK_DEBUG, use_reloader=False)


# ── Auto-reminder 24h (business hours) ──────────────────────────────────────

REMINDERS_FILE = os.path.join(os.path.dirname(__file__), "reminders.json")
_reminders_lock = threading.Lock()

REMINDER_NOTE_TEXT = (
    "Recordatorio automático: han transcurrido más de 24 horas laborables "
    "sin respuesta del cliente en este ticket. Se procede a cerrar el caso "
    "por falta de respuesta. Si necesita asistencia adicional, no dude en "
    "contactarnos de nuevo."
)


def _load_reminders():
    with _reminders_lock:
        if os.path.exists(REMINDERS_FILE):
            with open(REMINDERS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    return {}


def _save_reminders(data):
    with _reminders_lock:
        with open(REMINDERS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)


def _next_business_dt(from_dt, hours=24):
    """
    Calculate the datetime that is `hours` business-hours away from `from_dt`.
    Business hours: Mon-Fri, work_start to work_end (work_end_fri on Fridays).
    Skips weekends and holidays.
    """
    settings = _load_settings()
    cfg = settings.get("config", {})
    holidays = set(settings.get("holidays", []))
    work_start_str = cfg.get("work_start", "08:00")
    work_end_str = cfg.get("work_end", "17:30")
    work_end_fri_str = cfg.get("work_end_fri", "14:00")

    ws_h, ws_m = map(int, work_start_str.split(":"))
    we_h, we_m = map(int, work_end_str.split(":"))
    wef_h, wef_m = map(int, work_end_fri_str.split(":"))

    remaining_minutes = hours * 60
    current = from_dt

    while remaining_minutes > 0:
        day_str = current.strftime("%Y-%m-%d")
        wd = current.weekday()  # 0=Mon .. 6=Sun
        is_weekend = wd >= 5
        is_holiday = day_str in holidays

        if is_weekend or is_holiday:
            # Skip to next day start
            current = current.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0) + timedelta(days=1)
            continue

        # Determine work end for this day
        if wd == 4:  # Friday
            day_end_h, day_end_m = wef_h, wef_m
        else:
            day_end_h, day_end_m = we_h, we_m

        day_start = current.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
        day_end = current.replace(hour=day_end_h, minute=day_end_m, second=0, microsecond=0)

        # If before work start, jump to start
        if current < day_start:
            current = day_start

        # If after work end, skip to next day
        if current >= day_end:
            current = (current + timedelta(days=1)).replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
            continue

        # Minutes left in this business day
        avail = (day_end - current).total_seconds() / 60
        if remaining_minutes <= avail:
            current += timedelta(minutes=remaining_minutes)
            remaining_minutes = 0
        else:
            remaining_minutes -= avail
            current = (current + timedelta(days=1)).replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)

    return current


@app.route("/api/workspace/ticket/<int:ticket_id>/reminder", methods=["POST"])
@require_login
def api_set_reminder(ticket_id):
    """Activa un auto-recordatorio de 24h laborables para un ticket."""
    data = request.get_json(silent=True) or {}
    analyst = data.get("analyst", "")
    now = datetime.now()
    send_at = _next_business_dt(now, hours=24)
    send_at_str = send_at.strftime("%d/%m %H:%M")

    reminders = _load_reminders()
    reminders[str(ticket_id)] = {
        "active": True,
        "analyst": analyst,
        "created": now.isoformat(),
        "send_at": send_at.isoformat(),
        "send_at_display": send_at_str,
    }
    _save_reminders(reminders)
    return jsonify({"ok": True, "send_at": send_at_str})


@app.route("/api/workspace/ticket/<int:ticket_id>/reminder", methods=["DELETE"])
@require_login
def api_delete_reminder(ticket_id):
    """Desactiva un auto-recordatorio."""
    reminders = _load_reminders()
    reminders.pop(str(ticket_id), None)
    _save_reminders(reminders)
    return jsonify({"ok": True})


@app.route("/api/workspace/reminders")
@require_login
def api_list_reminders():
    """Lista todos los recordatorios activos."""
    reminders = _load_reminders()
    result = {}
    for tid, info in reminders.items():
        if info.get("active"):
            result[tid] = {"active": True, "send_at": info.get("send_at_display", "")}
    return jsonify({"reminders": result})


def _process_reminders():
    """
    Check active reminders and send auto-note for any that have passed their send_at.
    Called periodically by the background scheduler.
    """
    reminders = _load_reminders()
    if not reminders:
        return
    now = datetime.now()
    changed = False
    for tid, info in list(reminders.items()):
        if not info.get("active"):
            continue
        send_at = datetime.fromisoformat(info["send_at"])
        if now >= send_at:
            # Check if client has responded since the reminder was set
            try:
                from db import get_tickets_with_articles
                raw = get_tickets_with_articles([int(tid)])
                if raw:
                    articles = raw[0].get("Article", [])
                    if isinstance(articles, dict):
                        articles = [articles]
                    created_dt = datetime.fromisoformat(info["created"])
                    client_replied = False
                    for art in articles:
                        art_created = art.get("Created", "")
                        if art_created and art.get("SenderType") == "customer":
                            try:
                                art_dt = datetime.strptime(art_created, "%Y-%m-%d %H:%M:%S")
                                if art_dt > created_dt:
                                    client_replied = True
                                    break
                            except ValueError:
                                pass
                    if not client_replied:
                        # Auto-close without adding note
                        resolve_ticket(int(tid))
                        print(f"[Reminder] Auto-closed ticket {tid} — no client response in 24h biz")
                    else:
                        print(f"[Reminder] Ticket {tid} — client replied, skipping auto-close")
            except Exception as e:
                print(f"[Reminder] Error processing ticket {tid}: {e}")
            # Remove the reminder regardless
            del reminders[tid]
            changed = True
    if changed:
        _save_reminders(reminders)


def _reminder_loop():
    """Background thread that checks reminders every 5 minutes."""
    while True:
        time.sleep(300)  # 5 minutes
        try:
            _process_reminders()
        except Exception as e:
            print(f"[Reminder] Loop error: {e}")


# Start the reminder background thread
_reminder_thread = threading.Thread(target=_reminder_loop, daemon=True)
_reminder_thread.start()
