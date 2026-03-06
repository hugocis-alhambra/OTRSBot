import base64
import os
from datetime import datetime

import requests as http_requests
from flask import Blueprint, render_template, request, jsonify, current_app

from config import VT_API_KEY, STELLAR_URL, STELLAR_API_KEY
from ticket_ops import get_owner_tickets, add_note_to_ticket, resolve_ticket
from services.settings_service import get_all_analysts, _load_settings
from services.reminders import (
    _load_reminders, _save_reminders, _next_business_dt,
)

workspace_bp = Blueprint("workspace", __name__)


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


@workspace_bp.route("/workspace")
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
    logo_b64 = ""
    logo_path = os.path.join(current_app.static_folder, "logo.png")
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


@workspace_bp.route("/api/workspace/ticket/<int:ticket_id>/articles")
def api_ticket_articles(ticket_id):
    """Devuelve los artículos de un ticket."""
    from ticket_ops import get_tickets_with_articles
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


@workspace_bp.route("/api/workspace/ticket/<int:ticket_id>/note", methods=["POST"])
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


@workspace_bp.route("/api/workspace/ticket/<int:ticket_id>/resolve", methods=["POST"])
def api_resolve_ticket(ticket_id):
    """Descarta un ticket: añade nota + cambia estado."""
    import time
    data = request.get_json(silent=True) or {}
    note_body = data.get("note", "").strip()
    subject = data.get("subject", "Triaje BOT-OTRS (semiautomático)").strip()
    from_addr = _resolve_from_addr(data.get("from", "").strip())
    timings = {}
    try:
        if note_body:
            t0 = time.time()
            add_note_to_ticket(ticket_id, subject, note_body, from_addr=from_addr)
            timings["note_ms"] = int((time.time() - t0) * 1000)
        t0 = time.time()
        result = resolve_ticket(ticket_id)
        timings["resolve_ms"] = int((time.time() - t0) * 1000)
        timings["total_ms"] = sum(timings.values())
        if result.get("TicketID"):
            return jsonify({"ok": True, "timings": timings})
        return jsonify({"error": result.get("Error", {}).get("ErrorMessage", "Error desconocido"), "timings": timings}), 500
    except Exception as e:
        return jsonify({"error": str(e), "timings": timings}), 500


@workspace_bp.route("/api/workspace/virustotal/<path:ip>")
def api_virustotal_check(ip):
    """Consulta VirusTotal para una IP."""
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


# ── Reminders API ────────────────────────────────────────────────────────────

@workspace_bp.route("/api/workspace/ticket/<int:ticket_id>/reminder", methods=["POST"])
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


@workspace_bp.route("/api/workspace/ticket/<int:ticket_id>/reminder", methods=["DELETE"])
def api_delete_reminder(ticket_id):
    """Desactiva un auto-recordatorio."""
    reminders = _load_reminders()
    reminders.pop(str(ticket_id), None)
    _save_reminders(reminders)
    return jsonify({"ok": True})


@workspace_bp.route("/api/workspace/reminders")
def api_list_reminders():
    """Lista todos los recordatorios activos."""
    reminders = _load_reminders()
    result = {}
    for tid, info in reminders.items():
        if info.get("active"):
            result[tid] = {"active": True, "send_at": info.get("send_at_display", "")}
    return jsonify({"reminders": result})
