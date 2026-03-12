import json
import os
import tempfile
import threading
from datetime import datetime, timedelta

from ticket_ops import resolve_ticket
from services.settings_service import _load_settings
from services.time_utils import is_work_hours

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REMINDERS_FILE = os.path.join(_BASE_DIR, "reminders.json")
_reminders_lock = threading.Lock()

REMINDER_NOTE_TEXT = (
    "Recordatorio automático: han transcurrido más de 24 horas laborables "
    "sin respuesta del cliente en este ticket. Se procede a cerrar el caso "
    "por falta de respuesta. Si necesita asistencia adicional, no dude en "
    "contactarnos de nuevo."
)


def _load_reminders():
    with _reminders_lock:
        if os.path.exists(REMINDERS_FILE):
            with open(REMINDERS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    return {}


def _save_reminders(data):
    with _reminders_lock:
        dir_name = os.path.dirname(REMINDERS_FILE)
        fd, tmp_path = tempfile.mkstemp(suffix=".tmp", dir=dir_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            try:
                os.replace(tmp_path, REMINDERS_FILE)
            except OSError:
                import shutil
                shutil.copyfile(tmp_path, REMINDERS_FILE)
                os.unlink(tmp_path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise


def _next_business_dt(from_dt, hours=24):
    settings = _load_settings()
    cfg = settings.get("config", {})
    holidays_raw = settings.get("holidays", [])
    holidays = set()
    for h in holidays_raw:
        if isinstance(h, str):
            holidays.add(h)
        elif isinstance(h, dict):
            holidays.add(h.get("date", ""))

    work_start_str = cfg.get("work_start", "08:00")
    work_end_str = cfg.get("work_end", "17:30")
    work_end_fri_str = cfg.get("work_end_fri", "14:00")

    ws_h, ws_m = map(int, work_start_str.split(":"))
    we_h, we_m = map(int, work_end_str.split(":"))
    wef_h, wef_m = map(int, work_end_fri_str.split(":"))

    remaining_minutes = hours * 60
    current = from_dt

    while remaining_minutes > 0:
        day_str = current.strftime("%Y-%m-%d")
        wd = current.weekday()
        is_weekend = wd >= 5
        is_holiday = day_str in holidays

        if is_weekend or is_holiday:
            current = current.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0) + timedelta(days=1)
            continue

        if wd == 4:
            day_end_h, day_end_m = wef_h, wef_m
        else:
            day_end_h, day_end_m = we_h, we_m

        day_start = current.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
        day_end = current.replace(hour=day_end_h, minute=day_end_m, second=0, microsecond=0)

        if current < day_start:
            current = day_start

        if current >= day_end:
            current = (current + timedelta(days=1)).replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
            continue

        avail = (day_end - current).total_seconds() / 60
        if remaining_minutes <= avail:
            current += timedelta(minutes=remaining_minutes)
            remaining_minutes = 0
        else:
            remaining_minutes -= avail
            current = (current + timedelta(days=1)).replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)

    return current


def _process_reminders():
    reminders = _load_reminders()
    if not reminders:
        return
    now = datetime.now()
    changed = False
    for tid, info in list(reminders.items()):
        if not info.get("active"):
            continue
        send_at = datetime.fromisoformat(info["send_at"])
        if now >= send_at:
            try:
                from ticket_ops import get_tickets_with_articles
                raw = get_tickets_with_articles([int(tid)])
                if raw:
                    articles = raw[0].get("Article", [])
                    if isinstance(articles, dict):
                        articles = [articles]
                    created_dt = datetime.fromisoformat(info["created"])
                    client_replied = False
                    for art in articles:
                        art_created = art.get("Created", "")
                        if art_created and art.get("SenderType") == "customer":
                            try:
                                art_dt = datetime.strptime(art_created, "%Y-%m-%d %H:%M:%S")
                                if art_dt > created_dt:
                                    client_replied = True
                                    break
                            except ValueError:
                                pass
                    if not client_replied:
                        resolve_ticket(int(tid))
                        print(f"[Reminder] Auto-closed ticket {tid} — no client response in 24h biz")
                    else:
                        print(f"[Reminder] Ticket {tid} — client replied, skipping auto-close")
            except Exception as e:
                print(f"[Reminder] Error processing ticket {tid}: {e}")
            del reminders[tid]
            changed = True
    if changed:
        _save_reminders(reminders)


def _reminder_loop():
    while True:
        import time
        time.sleep(300)
        try:
            _process_reminders()
        except Exception as e:
            print(f"[Reminder] Loop error: {e}")


_reminder_thread = threading.Thread(target=_reminder_loop, daemon=True)
_reminder_thread.start()
