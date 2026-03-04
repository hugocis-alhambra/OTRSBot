import re

from services.state import SEVERITY_ORDER


def detect_severity(title):
    t = title.upper()
    if re.search(r'\bCRITICAL\b', t):
        return "critical"
    if re.search(r'\bHIGH\b', t):
        return "high"
    if re.search(r'\bMEDIUM\b', t):
        return "medium"
    if re.search(r'\b(LOW|INFO|INFORMATIONAL)\b', t):
        return "low"
    return "other"


def normalize_alert_pattern(title):
    s = title
    s = re.sub(r'\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b', '', s)
    s = re.sub(r'\b[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}\b', '', s)
    s = re.sub(r'\b[0-9a-fA-F]{32,}\b', '', s)
    s = re.sub(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?', '', s)
    s = re.sub(r'\b\d{4,}\b', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def group_tickets(tickets):
    groups = {}
    for t in tickets:
        customer = t.get("customer_id", "")
        customer_name = t.get("customer_name") or customer
        title = t.get("title", "")
        pattern = normalize_alert_pattern(title)
        key = (customer, pattern)
        sev = detect_severity(title)
        if key not in groups:
            groups[key] = {
                "severity": sev,
                "customer_id": customer,
                "customer_name": customer_name,
                "pattern": pattern,
                "ticket_ids": [],
                "ticket_numbers": [],
                "titles": set(),
            }
        else:
            if SEVERITY_ORDER.get(sev, 4) < SEVERITY_ORDER.get(groups[key]["severity"], 4):
                groups[key]["severity"] = sev
        groups[key]["ticket_ids"].append(t["ticket_id"])
        groups[key]["ticket_numbers"].append(t.get("ticket_number", ""))
        groups[key]["titles"].add(title)

    result = list(groups.values())
    result.sort(key=lambda g: SEVERITY_ORDER.get(g["severity"], 4))
    return result
