import json
import logging
import os
import tempfile
import threading
from datetime import datetime

_logger = logging.getLogger(__name__)

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DAILY_STATE_FILE = os.path.join(_BASE_DIR, "daily_state.json")
HISTORICO_DIR = os.path.join(_BASE_DIR, "historico")

MONTH_NAMES = {
    1: "01-enero", 2: "02-febrero", 3: "03-marzo", 4: "04-abril",
    5: "05-mayo", 6: "06-junio", 7: "07-julio", 8: "08-agosto",
    9: "09-septiembre", 10: "10-octubre", 11: "11-noviembre", 12: "12-diciembre",
}

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "other": 4}

OTRS_TICKET_URL = os.environ.get(
    "OTRS_TICKET_URL",
    "https://otrs.alhambra-eidos.es/otrs/index.pl?Action=AgentTicketZoom;TicketID=",
)

DAY_NAMES = {
    0: "lunes", 1: "martes", 2: "miércoles", 3: "jueves",
    4: "viernes", 5: "sábado", 6: "domingo",
}

auto_assign_state = {
    "enabled": False,
    "log": [],
    "session_start": None,
    "session_log_file": None,
    "stopped_msg": None,
    "daily_assigned": {},
    "daily_assigned_ids": {},
    "daily_date": None,
}
auto_assign_lock = threading.Lock()


def _save_daily_state():
    data = {
        "daily_assigned": auto_assign_state["daily_assigned"],
        "daily_assigned_ids": auto_assign_state["daily_assigned_ids"],
        "daily_date": auto_assign_state["daily_date"],
    }
    try:
        dir_name = os.path.dirname(DAILY_STATE_FILE)
        fd, tmp_path = tempfile.mkstemp(suffix=".tmp", dir=dir_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        try:
            os.replace(tmp_path, DAILY_STATE_FILE)
        except OSError:
            # Bind-mounted files in Docker can't be replaced atomically;
            # fall back to copying content and removing the temp file.
            import shutil
            shutil.copyfile(tmp_path, DAILY_STATE_FILE)
            os.unlink(tmp_path)
    except Exception:
        _logger.exception("Error guardando daily_state.json")
        if 'tmp_path' in locals() and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _load_daily_state():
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
