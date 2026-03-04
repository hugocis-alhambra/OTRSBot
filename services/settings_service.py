import json
import os
import threading
from datetime import datetime

from config import N1_ANALYSTS

CONFIG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "settings.json")
_settings_lock = threading.Lock()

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


def _load_settings():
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
    s = _load_settings()
    return (
        s.get("analysts", list(N1_ANALYSTS))
        + s.get("analysts_n2", [])
        + s.get("analysts_n3", [])
        + s.get("analysts_n4", [])
    )


def get_config():
    settings = _load_settings()
    saved = settings.get("config", {})
    return {**CONFIG_DEFAULTS, **saved}


def get_holidays():
    raw = _load_settings().get("holidays", [])
    dates = []
    for h in raw:
        if isinstance(h, str):
            dates.append(h)
        elif isinstance(h, dict):
            dates.append(h.get("date", ""))
    return dates


def get_vacations():
    return _load_settings().get("vacations", {})


def get_schedule_settings():
    return _load_settings().get("schedule", {})


def get_available_analysts(date_str=None):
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
    parts = t_str.split(":")
    return int(parts[0]) * 60 + int(parts[1])
