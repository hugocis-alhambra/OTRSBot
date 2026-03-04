import os
import time
from datetime import datetime

from schedule import parse_schedule, auto_detect_names, HAS_OPENPYXL
from services.settings_service import (
    _load_settings, _save_settings, get_analysts, get_schedule_settings,
)

_schedule_cache = {
    "data": None, "mtime": 0, "last_check": 0,
    "resolved_path": "", "week_refreshed": None,
}


def _resolve_schedule_path(template):
    if not template:
        return template
    now = datetime.now()
    iso_year, iso_week, _ = now.isocalendar()
    return template.replace("{year}", str(iso_year)).replace("{week}", str(iso_week).zfill(2))


def get_current_schedule():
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

    if 480 <= hour_min < 540:
        ck = day.get("checklist")
        if ck and ck in emails_set:
            busy[ck] = "checklist"

    if 480 <= hour_min < 840:
        am = day.get("alert_am")
        if am and am in emails_set:
            busy[am] = "alert_monitoring"

    if hour_min >= 840:
        pm = day.get("alert_pm")
        if pm and pm in emails_set:
            busy[pm] = "alert_monitoring"

    return busy


def get_today_schedule():
    schedule = get_current_schedule()
    if not schedule or schedule.get("error"):
        return None
    return schedule.get("days", {}).get(datetime.now().strftime("%Y-%m-%d"))
