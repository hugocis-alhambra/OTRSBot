import json
import os
import tempfile
import threading
from datetime import datetime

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


def _load_settings() -> dict:
    with _settings_lock:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"analysts": []}


def _save_settings(data: dict) -> None:
    with _settings_lock:
        dir_name = os.path.dirname(CONFIG_FILE)
        fd, tmp_path = tempfile.mkstemp(suffix=".tmp", dir=dir_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            try:
                os.replace(tmp_path, CONFIG_FILE)
            except OSError:
                import shutil
                shutil.copyfile(tmp_path, CONFIG_FILE)
                os.unlink(tmp_path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise


def get_analysts() -> list[str]:
    return _load_settings().get("analysts", [])


def get_analysts_n2():
    return _load_settings().get("analysts_n2", [])


def get_analysts_n3():
    return _load_settings().get("analysts_n3", [])


def get_analysts_n4():
    return _load_settings().get("analysts_n4", [])


def get_all_analysts():
    s = _load_settings()
    return (
        s.get("analysts", [])
        + s.get("analysts_n2", [])
        + s.get("analysts_n3", [])
        + s.get("analysts_n4", [])
    )


def get_config() -> dict:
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


def get_available_analysts(date_str: str | None = None) -> list[str]:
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
