from ticket_ops import get_analyst_pending_tickets
from services.settings_service import get_config
from services.state import auto_assign_state, auto_assign_lock
from services.time_utils import _work_hours_elapsed


def _get_analyst_load(analysts):
    """Devuelve (real_load, stale_counts, pending_ids, analyst_data)."""
    cfg = get_config()
    stale_h = cfg["stale_hours"]
    data = get_analyst_pending_tickets(analysts)
    real_load = {}
    stale_counts = {}
    pending_ids = {}
    for a, info in data.items():
        count = info["count"]
        real_load[a] = count
        pending_ids[a] = {t["ticket_id"] for t in info.get("tickets", [])}
        stale = 0
        for t in info.get("tickets", []):
            if t.get("replied"):
                continue
            ref = t.get("last_agent_activity") or t.get("create_time")
            if ref and _work_hours_elapsed(ref) > stale_h:
                stale += 1
        stale_counts[a] = stale
    return real_load, stale_counts, pending_ids, data


def _calc_resolved(analysts, pending_ids):
    resolved = {}
    assigned_ids = auto_assign_state.get("daily_assigned_ids", {})
    for a in analysts:
        today_ids = set(assigned_ids.get(a, []))
        still_pending = today_ids & pending_ids.get(a, set())
        resolved[a] = len(today_ids - still_pending)
    return resolved


def _load_monitor_metrics(analysts):
    with auto_assign_lock:
        daily_assigned = dict(auto_assign_state.get("daily_assigned", {}))
    real_load, stale, pending_ids, _ = _get_analyst_load(analysts)
    resolved = _calc_resolved(analysts, pending_ids)
    return daily_assigned, real_load, stale, resolved


def _build_analyst_rows(analysts, daily_assigned, resolved, real_load, stale, *, fmt):
    rows = []
    for a in sorted(analysts, key=lambda x: daily_assigned.get(x, 0), reverse=True):
        name = a.split("@")[0]
        asig = daily_assigned.get(a, 0)
        res = resolved.get(a, 0)
        pend = real_load.get(a, 0)
        st = stale.get(a, 0)
        warn = f" ⚠️{st}" if st else ""
        rows.append({
            "type": "ColumnSet",
            "spacing": "Small",
            "columns": [
                {"type": "Column", "width": "stretch", "items": [
                    {"type": "TextBlock", "text": f"**{name}**", "size": "Small"},
                ]},
                {"type": "Column", "width": "auto", "items": [
                    {"type": "TextBlock",
                     "text": fmt(asig, res, pend, warn),
                     "size": "Small", "isSubtle": True,
                     "horizontalAlignment": "Right"},
                ]},
            ],
        })
    return rows
