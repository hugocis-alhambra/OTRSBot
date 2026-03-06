import logging
import smtplib
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

_logger = logging.getLogger(__name__)

import requests as http_requests

from config import TEAMS_WEBHOOK_URL, TEAMS_MONITOR_URL, TEAMS_SETUP_URL, SMTP_CONFIG, WEB_PORT
from services.state import OTRS_TICKET_URL
from services.metrics import _load_monitor_metrics, _build_analyst_rows


def auto_assign_log(msg):
    """Proxy importado en tiempo de ejecución para evitar importación circular."""
    from services.auto_assign import auto_assign_log as _log
    _log(msg)


# ── Envío genérico de tarjetas Teams ─────────────────────────────────────

def _send_teams_card(webhook_url, card_body, label="Teams"):
    if not webhook_url:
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
        resp = http_requests.post(webhook_url, json=card, timeout=10)
        if resp.status_code not in (200, 202):
            auto_assign_log(f"{label} webhook error: HTTP {resp.status_code}")
    except Exception as e:
        auto_assign_log(f"{label} webhook error: {e}")


def _send_monitor(card_body):
    _send_teams_card(TEAMS_MONITOR_URL, card_body, "Monitor")


def _send_setup(card_body):
    _send_teams_card(TEAMS_SETUP_URL, card_body, "Setup")


# ── IP pública ───────────────────────────────────────────────────────────

def _get_external_ip():
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            resp = http_requests.get(url, timeout=5)
            if resp.status_code == 200:
                return resp.text.strip()
        except Exception:
            continue
    return "No disponible"


# ── Notificaciones de monitorización ─────────────────────────────────────

def monitor_setup_info():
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
                        {"type": "TextBlock", "text": "🔧", "size": "Large"},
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
                    {"type": "TextBlock", "text": "Acceso",
                     "size": "Small", "isSubtle": True, "spacing": "None"},
                    {"type": "TextBlock", "text": "**Credenciales en `.env`**",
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

    try:
        monitor_setup_info()
    except Exception:
        _logger.exception("Error enviando setup info al monitor")


def monitor_bot_stopped(analysts):
    now_str = datetime.now().strftime("%H:%M")
    daily_assigned, real_load, stale, resolved = _load_monitor_metrics(analysts)

    total_assigned = sum(daily_assigned.get(a, 0) for a in analysts)
    total_resolved = sum(resolved.get(a, 0) for a in analysts)
    total_pending = sum(real_load.get(a, 0) for a in analysts)
    pct = round(total_resolved / total_assigned * 100) if total_assigned else 0

    analyst_rows = _build_analyst_rows(
        analysts, daily_assigned, resolved, real_load, stale,
        fmt=lambda a, r, p, w: f"{a}→{r}✓ ({round(r/a*100) if a else 0}%) · {p}⏳{w}",
    )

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
    now_str = datetime.now().strftime("%H:%M")
    daily_assigned, real_load, stale, resolved = _load_monitor_metrics(analysts)

    total_assigned = sum(daily_assigned.get(a, 0) for a in analysts)
    total_resolved = sum(resolved.get(a, 0) for a in analysts)
    total_pending = sum(real_load.get(a, 0) for a in analysts)

    total_stale = sum(stale.get(a, 0) for a in analysts)
    status_icon = "🟢" if total_stale == 0 else "🟡" if total_stale < 5 else "🔴"

    analyst_rows = _build_analyst_rows(
        analysts, daily_assigned, resolved, real_load, stale,
        fmt=lambda a, r, p, w: f"{a}↑ {r}✓ {p}⏳{w}",
    )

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
    daily_assigned, real_load, stale, resolved = _load_monitor_metrics(analysts)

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


# ── Notificación de alertas CRITICAL/HIGH ────────────────────────────────

def send_teams_notification(severity, count, customer, analyst, ticket_numbers,
                            ticket_ids, titles=None, pending_count=0):
    if not TEAMS_WEBHOOK_URL:
        return
    sev_upper = severity.upper()
    analyst_name = analyst.split('@')[0].replace('.', ' ').title()
    now_str = datetime.now().strftime("%H:%M")
    is_urgent = severity in ("critical", "high")
    sev_color = "attention" if is_urgent else "warning"
    sev_emoji = "🚨" if severity == "critical" else "🔴" if severity == "high" else "🟠"
    urgent_label = "  ‼️ URGENTE" if is_urgent else ""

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
                        "items": [{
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
                        }],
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
                    "entities": [{
                        "type": "mention",
                        "text": f"<at>{analyst_name}</at>",
                        "mentioned": {"id": analyst, "name": analyst_name},
                    }]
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


# ── Email ────────────────────────────────────────────────────────────────

def send_email_notification(severity, count, customer, analyst, ticket_numbers, ticket_ids):
    cfg = SMTP_CONFIG
    if not cfg["user"] or not cfg["password"]:
        return
    sev_upper = severity.upper()
    analyst_name = analyst.split('@')[0].replace('.', ' ').title()
    emoji = "🔴" if severity == "critical" else "🟠"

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
