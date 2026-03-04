import json
from datetime import datetime, timedelta

from flask import Blueprint, render_template, request, jsonify, Response

from config import STELLAR_URL, STELLAR_API_KEY
from ticket_ops import get_tickets_by_owner_date_range
from services.auth import require_login
from services.settings_service import get_all_analysts
from services.stellar_client import get_stellar

contraste_bp = Blueprint("contraste", __name__)


@contraste_bp.route("/contraste")
@require_login
def contraste_view():
    """Página de contraste: tickets OTRS vs estado Stellar."""
    all_analysts = get_all_analysts()
    return render_template(
        "contraste.html",
        all_analysts=all_analysts,
        stellar_available=bool(STELLAR_URL and STELLAR_API_KEY),
    )


@contraste_bp.route("/api/contraste/search", methods=["POST"])
@require_login
def api_contraste_search():
    """Busca tickets de un analista en un rango de fechas y contrasta con Stellar."""
    data = request.get_json(silent=True) or {}
    analyst = data.get("analyst", "").strip()
    date_from = data.get("date_from", "").strip()
    date_to = data.get("date_to", "").strip()

    if not analyst or not date_from or not date_to:
        return jsonify({"error": "Analista, fecha inicio y fecha fin son requeridos"}), 400

    try:
        dt_from = datetime.strptime(date_from, "%Y-%m-%d")
        dt_to = datetime.strptime(date_to, "%Y-%m-%d")
    except ValueError:
        return jsonify({"error": "Formato de fecha inválido (YYYY-MM-DD)"}), 400

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if dt_to >= today:
        dt_to = today - timedelta(days=1)
        date_to = dt_to.strftime("%Y-%m-%d")

    if dt_from > dt_to:
        return jsonify({"error": "La fecha inicio no puede ser posterior a la fecha fin"}), 400

    tickets = get_tickets_by_owner_date_range(analyst, date_from, date_to)
    total_tickets = len(tickets)

    def generate():
        yield f"event: init\ndata: {json.dumps({'total': total_tickets})}\n\n"

        stellar = get_stellar()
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

            if stellar and entry["stellar_case_id"]:
                try:
                    case = stellar.get_case(entry["stellar_case_id"])
                    entry["stellar_status"] = case.get("status", "")
                    entry["stellar_resolution"] = case.get("resolution", "")
                except Exception:
                    entry["stellar_status"] = "Error al consultar"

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
            yield f"event: progress\ndata: {json.dumps({'current': idx + 1, 'total': total_tickets, 'ticket': entry['ticket_number']})}\n\n"

        ok_count = sum(1 for r in results if not r["incidencia"])
        inc_count = sum(1 for r in results if r["incidencia"])

        yield f"event: done\ndata: {json.dumps({'tickets': results, 'stats': {'total': total_tickets, 'ok': ok_count, 'incidencias': inc_count}})}\n\n"

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
