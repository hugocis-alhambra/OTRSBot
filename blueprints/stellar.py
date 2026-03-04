import logging

from flask import Blueprint, request, jsonify

from ticket_ops import resolve_ticket
from services.auth import require_login
from services.stellar_client import get_stellar
from services.settings_service import _load_settings

stellar_bp = Blueprint("stellar", __name__)
_logger = logging.getLogger(__name__)


@stellar_bp.route("/api/workspace/stellar/case/<case_id>")
def api_stellar_case(case_id):
    """Devuelve datos del caso Stellar + alertas."""
    stellar = get_stellar()
    if not stellar:
        return jsonify({"error": "Stellar Cyber no configurado"}), 503
    try:
        case = stellar.get_case(case_id)
        alerts = stellar.get_case_alerts(case_id, limit=200)
        return jsonify({"ok": True, "case": case, "alerts": alerts})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@stellar_bp.route("/api/workspace/stellar/case/<case_id>", methods=["PUT"])
def api_stellar_update_case(case_id):
    """Actualiza un caso Stellar (status, assignee, resolution)."""
    stellar = get_stellar()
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
        if updates.get("status") in ("In Progress", "Resolved", "Cancelled"):
            alert_status = {"In Progress": "In Progress", "Resolved": "Closed", "Cancelled": "Closed"}.get(updates["status"], updates["status"])
            try:
                stellar.assign_case_alerts(case_id, status=alert_status)
            except Exception as e:
                _logger.warning("assign_case_alerts failed: %s", e)
        return jsonify({"ok": True, "case": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@stellar_bp.route("/api/workspace/stellar/resolve", methods=["POST"])
def api_stellar_resolve_combined():
    """Resolución combinada: cierra caso en Stellar + nota + cierra ticket OTRS."""
    data = request.get_json(silent=True) or {}
    ticket_id = data.get("ticket_id")
    case_id = data.get("case_id", "").strip()
    resolution = data.get("resolution", "False Positive")
    assignee = data.get("assignee", "").strip()
    comment = data.get("comment", "").strip()

    if not ticket_id:
        return jsonify({"error": "ticket_id requerido"}), 400

    errors = []

    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _stellar_close():
        stellar = get_stellar()
        if not stellar:
            return
        updates = {"status": "Resolved", "resolution": resolution}
        if assignee:
            updates["assignee"] = assignee
        stellar.update_case(case_id, updates)
        try:
            stellar.assign_case_alerts(case_id, status="Closed")
        except Exception as exc:
            _logger.warning("assign_case_alerts on resolve failed: %s", exc)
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


@stellar_bp.route("/api/workspace/stellar/users")
def api_stellar_users():
    """Devuelve el mapa de analistas → user_id de Stellar."""
    settings = _load_settings()
    return jsonify(settings.get("stellar_users", {}))
