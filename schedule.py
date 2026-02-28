"""Reads the weekly SOC duty schedule from an Excel file.

Expected Excel format:
- Cell with "Year"     → value 2 columns right = year
- Cell with "ISO Week" → value 2 columns right = week number
- Day blocks (Monday–Sunday), each containing period rows:
      After Midnight · Day · Afternoon · Before Midnight
- "Duty Owners" columns: Checklist, Alert Monitoring, OTRS

Role active hours (hardcoded, independent of Excel time ranges):
    Checklist .............. 08:00 – 09:00
    Alert Monitoring AM .... 08:00 – 14:00  (from "Day" row)
    Alert Monitoring PM .... 14:00 – work_end (from "Afternoon" row)
    OTRS ................... full day (bot handles it → no penalty)
"""

import os
import unicodedata
from datetime import date, timedelta

try:
    import openpyxl
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

_DAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
]


# ── Helpers ──────────────────────────────────────────────────────────────

def _strip(val):
    """Safely convert a cell value to a stripped string."""
    return str(val).strip() if val is not None else ""


def _normalize_for_match(text):
    """Remove accents + lowercase for fuzzy name matching."""
    nfkd = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _iso_week_dates(year, week):
    """Return {weekday_index: 'YYYY-MM-DD'} for all 7 days of an ISO week."""
    jan4 = date(year, 1, 4)
    monday_w1 = jan4 - timedelta(days=jan4.weekday())
    monday = monday_w1 + timedelta(weeks=week - 1)
    return {i: (monday + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)}


# ── Public API ───────────────────────────────────────────────────────────

def parse_schedule(excel_path, name_map=None):
    """Parse the weekly duty schedule from the SOC Excel file.

    Args:
        excel_path: Path to the .xlsx file.
        name_map:   Optional {display_name: analyst_email} mapping.
                    When provided, names are translated to emails in output.

    Returns dict with keys: year, week, days, error.
    ``days``  is  {date_str: {checklist, alert_am, alert_pm, otrs}}.
    Values are emails (if mapped) or display names from the Excel.
    """
    if not HAS_OPENPYXL:
        return {"year": 0, "week": 0, "days": {},
                "error": "openpyxl no instalado (pip install openpyxl)"}

    if not excel_path or not os.path.isfile(excel_path):
        return {"year": 0, "week": 0, "days": {},
                "error": f"Archivo no encontrado: {excel_path}"}

    name_map = name_map or {}

    try:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            wb = openpyxl.load_workbook(excel_path, data_only=True)
        ws = wb.active

        # Read all cell values into a matrix
        data = []
        for row in ws.iter_rows(values_only=True):
            data.append(list(row))
        wb.close()

        if not data:
            return {"year": 0, "week": 0, "days": {}, "error": "Excel vacío"}

        ncols = max(len(r) for r in data)
        for r in data:                       # pad short rows
            while len(r) < ncols:
                r.append(None)

        # ── 1. Year & ISO Week ───────────────────────────────────────
        year = week = None
        for ri in range(min(15, len(data))):
            for ci in range(min(10, ncols)):
                v = _strip(data[ri][ci])
                if v == "Year":
                    for off in (1, 2, 3):
                        if ci + off < ncols:
                            try:
                                year = int(data[ri][ci + off])
                                break
                            except (TypeError, ValueError):
                                pass
                elif v == "ISO Week":
                    for off in (1, 2, 3):
                        if ci + off < ncols:
                            try:
                                week = int(data[ri][ci + off])
                                break
                            except (TypeError, ValueError):
                                pass

        if not year or not week:
            return {"year": 0, "week": 0, "days": {},
                    "error": "No se encontró Year / ISO Week en el Excel"}

        dates = _iso_week_dates(year, week)

        # ── 2. Column positions for Checklist / Alert Monitoring / OTRS
        col_ck = col_alert = col_otrs = None
        for ri in range(min(60, len(data))):
            for ci in range(ncols):
                v = _strip(data[ri][ci]).lower()
                if v.startswith("checklist") and col_ck is None:
                    col_ck = ci
                elif "alert monitoring" in v and col_alert is None:
                    col_alert = ci
                elif v == "otrs" and col_otrs is None:
                    col_otrs = ci
            if None not in (col_ck, col_alert, col_otrs):
                break

        if None in (col_ck, col_alert, col_otrs):
            return {"year": year, "week": week, "days": {},
                    "error": "No se encontraron columnas Checklist / Alert Monitoring / OTRS"}

        # ── 3. Find period column & the column holding day names ─────
        period_col = None
        day_name_col = None
        for ri in range(len(data)):
            for ci in range(min(4, ncols)):
                if _strip(data[ri][ci]) in _DAY_NAMES:
                    day_name_col = ci
                    for sub in range(ri + 1, min(ri + 6, len(data))):
                        for pci in range(min(8, ncols)):
                            if _strip(data[sub][pci]) == "Day":
                                period_col = pci
                                break
                        if period_col is not None:
                            break
                    break
            if period_col is not None:
                break

        if period_col is None or day_name_col is None:
            return {"year": year, "week": week, "days": {},
                    "error": "No se encontró la columna de periodos (Day / Afternoon)"}

        # ── 4.  Scan day blocks ──────────────────────────────────────
        current_day = None
        day_rows = {}           # {day_idx: {"day": ri, "afternoon": ri}}

        for ri in range(len(data)):
            cell = _strip(data[ri][day_name_col])
            if cell in _DAY_NAMES:
                current_day = _DAY_NAMES.index(cell)
                day_rows.setdefault(current_day, {})
                continue
            if current_day is not None:
                period = _strip(data[ri][period_col])
                if period == "Day":
                    day_rows[current_day]["day"] = ri
                elif period == "Afternoon":
                    day_rows[current_day]["afternoon"] = ri

        # ── 5.  Extract names ────────────────────────────────────────
        def _cell(ri, ci):
            if 0 <= ri < len(data) and 0 <= ci < ncols:
                return _strip(data[ri][ci])
            return ""

        def _map(name):
            if not name:
                return None
            return name_map.get(name, name)

        schedule_days = {}
        for day_idx, rows in day_rows.items():
            if day_idx not in dates:
                continue
            d = dates[day_idx]
            entry = {"checklist": None, "alert_am": None, "alert_pm": None, "otrs": None}

            if "day" in rows:
                r = rows["day"]
                entry["checklist"] = _map(_cell(r, col_ck))
                entry["alert_am"]  = _map(_cell(r, col_alert))
                entry["otrs"]      = _map(_cell(r, col_otrs))

            if "afternoon" in rows:
                r = rows["afternoon"]
                entry["alert_pm"] = _map(_cell(r, col_alert))

            schedule_days[d] = entry

        return {"year": year, "week": week, "days": schedule_days, "error": None}

    except Exception as e:
        return {"year": 0, "week": 0, "days": {}, "error": str(e)}


def auto_detect_names(excel_path, known_emails):
    """Read duty-owner names from the Excel and try to match them to emails.

    Returns {display_name: email_or_None}.
    """
    if not HAS_OPENPYXL or not excel_path or not os.path.isfile(excel_path):
        return {}

    schedule = parse_schedule(excel_path)
    if not schedule or not schedule.get("days"):
        return {}

    names = set()
    for day in schedule["days"].values():
        for role in ("checklist", "alert_am", "alert_pm", "otrs"):
            n = day.get(role)
            if n:
                names.add(n)

    result = {}
    for name in sorted(names):
        norm = _normalize_for_match(name)
        norm_ns = norm.replace(" ", "").replace("-", "")
        matched = None
        for email in known_emails:
            local = email.split("@")[0]
            parts = local.split(".")
            if all(p in norm or p in norm_ns for p in parts):
                matched = email
                break
        result[name] = matched

    return result
