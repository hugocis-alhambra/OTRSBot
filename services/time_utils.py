from datetime import datetime, timedelta

from services.settings_service import get_config, get_holidays, _parse_time_minutes
from services.state import DAY_NAMES


def _work_hours_elapsed(create_time):
    """Calcula las horas laborables transcurridas desde create_time."""
    cfg = get_config()
    holidays = get_holidays()
    start_min = _parse_time_minutes(cfg["work_start"])
    end_min = _parse_time_minutes(cfg["work_end"])
    end_fri_min = _parse_time_minutes(cfg["work_end_fri"])
    now = datetime.now()

    if create_time >= now:
        return 0.0

    total_minutes = 0.0
    current = create_time

    while current.date() <= now.date():
        wd = current.weekday()
        date_str = current.strftime("%Y-%m-%d")
        is_today = current.date() == now.date()

        if wd > 4 or date_str in holidays:
            current = current.replace(hour=0, minute=0, second=0) + timedelta(days=1)
            continue

        day_end = end_fri_min if wd == 4 else end_min

        if current.date() == create_time.date():
            cur_min = current.hour * 60 + current.minute
            eff_start = max(cur_min, start_min)
        else:
            eff_start = start_min

        if is_today:
            now_min = now.hour * 60 + now.minute
            eff_end = min(now_min, day_end)
        else:
            eff_end = day_end

        if eff_end > eff_start:
            total_minutes += eff_end - eff_start

        current = current.replace(hour=0, minute=0, second=0) + timedelta(days=1)

    return total_minutes / 60.0


def _next_work_start_msg():
    """Devuelve un mensaje con cuándo se reanudará la auto-asignación."""
    cfg = get_config()
    holidays = get_holidays()
    now = datetime.now()
    candidate = now + timedelta(days=1)
    for _ in range(30):
        wd = candidate.weekday()
        date_str = candidate.strftime("%Y-%m-%d")
        if wd <= 4 and date_str not in holidays:
            day_name = DAY_NAMES.get(wd, "")
            return f"Bloqueado hasta {day_name} {candidate.strftime('%d/%m')} a las {cfg['work_start']}"
        candidate += timedelta(days=1)
    return "Bloqueado hasta nuevo aviso"


def is_work_hours():
    cfg = get_config()
    now = datetime.now()
    minutes = now.hour * 60 + now.minute
    weekday = now.weekday()
    if weekday > 4:
        return False
    if now.strftime("%Y-%m-%d") in get_holidays():
        return False
    start = _parse_time_minutes(cfg["work_start"])
    end = _parse_time_minutes(cfg["work_end_fri"]) if weekday == 4 else _parse_time_minutes(cfg["work_end"])
    return start <= minutes < end
