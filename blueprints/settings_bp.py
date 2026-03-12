import logging
import os
import re as _re
from datetime import datetime, timedelta

_logger = logging.getLogger(__name__)

from flask import Blueprint, render_template, request, jsonify, send_file

from schedule import auto_detect_names, HAS_OPENPYXL
from tribute import generate_tribute
from services.settings_service import (
    _load_settings, _save_settings,
    get_analysts, get_analysts_n2, get_analysts_n3, get_analysts_n4,
    get_all_analysts, get_config, get_vacations,
    get_schedule_settings, CONFIG_DEFAULTS,
)
from services.schedule_service import (
    get_current_schedule, get_busy_analysts, get_today_schedule,
    _schedule_cache, _resolve_schedule_path,
)

settings_bp = Blueprint("settings", __name__)

TIER_KEYS = {"n1": "analysts", "n2": "analysts_n2", "n3": "analysts_n3", "n4": "analysts_n4"}


@settings_bp.route("/settings")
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


# ── Analysts CRUD ────────────────────────────────────────────────────────────

@settings_bp.route("/api/settings/analysts", methods=["POST"])
def api_add_analyst():
    """Añadir un analista a un nivel (n1/n2/n3/n4)."""
    data = request.get_json(silent=True) or {}
    email = data.get("email", "").strip().lower()
    tier = data.get("tier", "n1").lower()
    if not email or "@" not in email:
        return jsonify({"error": "Email no válido"}), 400
    key = TIER_KEYS.get(tier)
    if not key:
        return jsonify({"error": "Nivel no válido (n1/n2/n3)"}), 400

    settings = _load_settings()
    tier_labels = {"analysts": "N1", "analysts_n2": "N2", "analysts_n3": "N3", "analysts_n4": "N4"}
    for k in TIER_KEYS.values():
        if email in settings.get(k, []):
            return jsonify({"error": f"El analista ya existe en {tier_labels.get(k, k)}"}), 409

    analysts = settings.get(key, [])
    analysts.append(email)
    settings[key] = analysts
    _save_settings(settings)
    return jsonify({"analysts": analysts})


@settings_bp.route("/api/settings/analysts", methods=["DELETE"])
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

    tribute_file = None
    if date_from and date_to:
        local_part = email.split("@")[0]
        name = local_part.replace(".", " ").title()
        try:
            path = generate_tribute(name, date_from, date_to)
            tribute_file = os.path.basename(path)
        except Exception:
            _logger.exception("Error generando tributo para %s", name)

    return jsonify({"analysts": analysts, "tribute": tribute_file})


@settings_bp.route("/tributes/<path:filename>")
def serve_tribute(filename):
    """Servir imágenes de tributos."""
    safe = os.path.basename(filename)
    tribute_path = os.path.join("tributes", safe)
    if not os.path.isfile(tribute_path):
        return "Not found", 404
    return send_file(tribute_path, mimetype="image/png")


@settings_bp.route("/api/tributes")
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


# ── Vacations CRUD ───────────────────────────────────────────────────────────

@settings_bp.route("/api/settings/vacations", methods=["POST"])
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
    for v in analyst_vacs:
        if not (end < v["start"] or start > v["end"]):
            return jsonify({"error": f"Se solapa con vacaciones existentes ({v['start']} → {v['end']})"}), 409
    analyst_vacs.append({"start": start, "end": end, "label": label})
    analyst_vacs.sort(key=lambda v: v["start"])
    vacations[email] = analyst_vacs
    settings["vacations"] = vacations
    _save_settings(settings)
    return jsonify({"vacations": vacations})


@settings_bp.route("/api/settings/vacations", methods=["DELETE"])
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


# ── Holidays CRUD ────────────────────────────────────────────────────────────

@settings_bp.route("/api/settings/holidays", methods=["POST"])
def api_add_holiday():
    """Añadir un día festivo."""
    data = request.get_json(silent=True) or {}
    date_str = data.get("date", "").strip()
    label = data.get("label", "").strip()
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except (ValueError, TypeError):
        return jsonify({"error": "Formato de fecha no válido (YYYY-MM-DD)"}), 400

    settings = _load_settings()
    holidays = settings.get("holidays", [])
    normalized = []
    for h in holidays:
        if isinstance(h, str):
            normalized.append({"date": h, "label": ""})
        else:
            normalized.append(h)
    if any(h["date"] == date_str for h in normalized):
        return jsonify({"error": "Ese día festivo ya existe"}), 409
    normalized.append({"date": date_str, "label": label})
    normalized.sort(key=lambda h: h["date"])
    settings["holidays"] = normalized
    _save_settings(settings)
    return jsonify({"holidays": normalized})


@settings_bp.route("/api/settings/holidays", methods=["DELETE"])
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


# ── Config ───────────────────────────────────────────────────────────────────

@settings_bp.route("/api/settings/config", methods=["POST"])
def api_update_config():
    """Actualizar parámetros de configuración."""
    data = request.get_json(silent=True) or {}
    settings = _load_settings()
    saved = settings.get("config", {})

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


# ── Schedule API ─────────────────────────────────────────────────────────────

@settings_bp.route("/api/schedule")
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


@settings_bp.route("/api/settings/schedule", methods=["POST"])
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

    _schedule_cache["mtime"] = 0
    _schedule_cache["data"] = None

    schedule = get_current_schedule()
    return jsonify({"ok": True, "schedule": schedule})


@settings_bp.route("/api/schedule/detect-names", methods=["POST"])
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


# ── Templates CRUD ───────────────────────────────────────────────────────────

@settings_bp.route("/api/settings/templates", methods=["GET"])
def api_get_templates():
    """Return workspace templates list."""
    settings = _load_settings()
    return jsonify(settings.get("templates", []))


@settings_bp.route("/api/settings/templates", methods=["POST"])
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
        slug = _re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        tpl_id = slug or f"tpl_{len(templates)}"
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


@settings_bp.route("/api/settings/templates", methods=["DELETE"])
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


# ── Planner (Excel) CRUD ────────────────────────────────────────────────────

PLANNER_PATH = os.path.join("planner", "planner-2026.xlsx")
PLANNER_SHEET = "t_planning"

# 1-indexed column positions inside the t_planning sheet
_TP_COL = {
    "date": 1,
    "dow": 2,
    "workday": 24,
    "pto_l1": 25,
    "pto_l2": 26,
    "oncall_l1": 27,
    "oncall_l2": 28,
    "checklist": 38,
    "monitoring_am": 39,
    "otrs": 40,
    "monitoring_pm": 45,
    "bubble": 51,
}
_PLANNER_LABELS = {
    "oncall_l1": "On Call 24x7 L1",
    "oncall_l2": "On Call 24x7 L2",
    "checklist": "Checklist",
    "monitoring_am": "Monitoring AM",
    "otrs": "OTRS",
    "monitoring_pm": "Monitoring PM",
    "bubble": "Bubble",
}
# Editable columns
_EDITABLE = {"oncall_l1", "oncall_l2", "checklist", "monitoring_am", "otrs", "monitoring_pm", "bubble"}


def _iso_week_dates(year, week):
    """Return list of 7 dates (Mon–Sun) for the given ISO year/week."""
    jan4 = datetime(year, 1, 4)
    start = jan4 - timedelta(days=jan4.isoweekday() - 1) + timedelta(weeks=week - 1)
    return [start + timedelta(days=i) for i in range(7)]


def _read_planner_week(year, week):
    """Read planner data for a given ISO week from t_planning."""
    import openpyxl

    if not os.path.isfile(PLANNER_PATH):
        return None, "Archivo no encontrado: " + PLANNER_PATH

    wb = openpyxl.load_workbook(PLANNER_PATH, data_only=True)
    ws = wb[PLANNER_SHEET]

    week_dates = _iso_week_dates(year, week)
    date_strs = {d.strftime("%Y-%m-%d") for d in week_dates}

    rows = []
    for excel_row in ws.iter_rows(min_row=2, max_col=max(_TP_COL.values()), values_only=False):
        cell_date = excel_row[_TP_COL["date"] - 1].value
        if cell_date is None:
            continue
        if isinstance(cell_date, datetime):
            ds = cell_date.strftime("%Y-%m-%d")
        else:
            ds = str(cell_date)[:10]
        if ds in date_strs:
            def _v(key):
                val = excel_row[_TP_COL[key] - 1].value
                return val if val is not None else ""
            rows.append({
                "date": ds,
                "dow": _v("dow"),
                "workday": _v("workday"),
                "pto_l1": _v("pto_l1"),
                "pto_l2": _v("pto_l2"),
                "oncall_l1": _v("oncall_l1"),
                "oncall_l2": _v("oncall_l2"),
                "checklist": _v("checklist"),
                "monitoring_am": _v("monitoring_am"),
                "otrs": _v("otrs"),
                "monitoring_pm": _v("monitoring_pm"),
                "bubble": _v("bubble"),
            })
    wb.close()

    rows.sort(key=lambda r: r["date"])
    return rows, None


def _read_planner_resources():
    """Read eligible resource names from lookup sheets."""
    import openpyxl

    if not os.path.isfile(PLANNER_PATH):
        return {}

    wb = openpyxl.load_workbook(PLANNER_PATH, data_only=True)
    resources = {}

    sheet_map = {
        "checklist": ("lv_resources_checklist", 1),
        "monitoring_am": ("lv_resources_monitoring", 1),
        "monitoring_pm": ("lv_resources_monitoring_aft", 1),
        "otrs": ("lv_resources_otrs", 1),
        "oncall_l1": ("lv_resources_24x7", 1),
        "oncall_l2": ("lv_resources_24x7", 1),
    }

    for role, (sheet_name, name_col) in sheet_map.items():
        if sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            names = set()
            for row in ws.iter_rows(min_row=2, values_only=True):
                if row[name_col]:
                    names.add(str(row[name_col]))
            resources[role] = sorted(names)

    # For oncall, use resource names from lv_resources_24x7 col 1 (name)
    if "lv_resources_24x7" in wb.sheetnames:
        ws = wb["lv_resources_24x7"]
        names_24x7 = set()
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row[1]:  # resource_name (col B)
                names_24x7.add(str(row[1]))
        if names_24x7:
            resources["oncall_l1"] = sorted(names_24x7)
            resources["oncall_l2"] = sorted(names_24x7)

    # Bubble values (static list)
    resources["bubble"] = ["ALFA", "BETA", "DUAL"]

    wb.close()
    return resources


@settings_bp.route("/api/planner")
def api_get_planner():
    """Return planner data for a given ISO week."""
    if not HAS_OPENPYXL:
        return jsonify({"error": "openpyxl no instalado"}), 400

    year = request.args.get("year", type=int, default=datetime.now().year)
    week = request.args.get("week", type=int, default=datetime.now().isocalendar()[1])

    rows, err = _read_planner_week(year, week)
    if err:
        return jsonify({"error": err}), 400

    resources = _read_planner_resources()
    return jsonify({
        "year": year,
        "week": week,
        "rows": rows,
        "resources": resources,
        "editable": list(_EDITABLE),
        "labels": _PLANNER_LABELS,
    })


@settings_bp.route("/api/planner", methods=["POST"])
def api_update_planner():
    """Update a cell in the planner Excel."""
    if not HAS_OPENPYXL:
        return jsonify({"error": "openpyxl no instalado"}), 400

    import openpyxl

    data = request.get_json(silent=True) or {}
    date_str = data.get("date", "").strip()
    column = data.get("column", "").strip()
    value = data.get("value", "")

    if not date_str or not column:
        return jsonify({"error": "date y column son obligatorios"}), 400
    if column not in _EDITABLE:
        return jsonify({"error": f"Columna '{column}' no es editable"}), 400

    col_1idx = _TP_COL.get(column)
    if not col_1idx:
        return jsonify({"error": f"Columna '{column}' desconocida"}), 400

    if not os.path.isfile(PLANNER_PATH):
        return jsonify({"error": "Archivo no encontrado: " + PLANNER_PATH}), 400

    wb = openpyxl.load_workbook(PLANNER_PATH)
    ws = wb[PLANNER_SHEET]

    found = False
    date_col = _TP_COL["date"]
    for row_num in range(2, ws.max_row + 1):
        cell_date = ws.cell(row=row_num, column=date_col).value
        if cell_date is None:
            continue
        if isinstance(cell_date, datetime):
            ds = cell_date.strftime("%Y-%m-%d")
        else:
            ds = str(cell_date)[:10]
        if ds == date_str:
            ws.cell(row=row_num, column=col_1idx, value=value if value else None)
            found = True
            break

    if not found:
        wb.close()
        return jsonify({"error": f"Fecha {date_str} no encontrada en el planner"}), 404

    wb.save(PLANNER_PATH)
    wb.close()
    _logger.info("Planner updated: %s [%s] = %s", date_str, column, value)
    return jsonify({"ok": True})
