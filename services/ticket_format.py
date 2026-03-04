from datetime import datetime


def _customer_display_name(customer_id, customer_user_id):
    """Deriva un nombre legible del cliente a partir de CustomerUserID.

    Patrones:
      - 'macmillan-otrs@alhsys.es'  → 'Macmillan'
      - 'jesus.diaz@idae.es'         → 'IDAE'
      - email genérico               → dominio sin TLD
      - sin email                    → CustomerID tal cual
    """
    _CUSTOMER_ALIASES = {"Karnovglobal": "La Ley"}

    if not customer_user_id:
        return str(customer_id) if customer_id else ""
    local, _, domain = customer_user_id.partition("@")
    if not domain:
        return str(customer_id) if customer_id else customer_user_id
    if domain.split(".")[0].lower() in ("gmail", "hotmail", "outlook", "yahoo", "live"):
        return customer_user_id
    if local.endswith("-otrs"):
        name = local[:-5].replace(".", " ").title()
    else:
        org = domain.split(".")[0]
        name = org.upper() if len(org) <= 5 else org.title()
    return _CUSTOMER_ALIASES.get(name, name)


def _normalize_ticket(t):
    """Convierte el formato de la API al formato que espera el frontend."""
    created = t.get("Created", "")
    try:
        create_time = datetime.strptime(created, "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        create_time = None

    customer_id = t.get("CustomerID", "")
    customer_user = t.get("CustomerUserID", "")
    customer_name = (t.get("Organization")
                     or _customer_display_name(customer_id, customer_user)
                     or str(customer_id))

    return {
        "ticket_id": int(t.get("TicketID", 0)),
        "ticket_number": t.get("TicketNumber", ""),
        "title": t.get("Title", ""),
        "create_time": create_time,
        "customer_id": customer_id,
        "customer_name": customer_name,
        "state": t.get("State", ""),
        "queue": t.get("Queue", ""),
        "ticket_type": t.get("Type", ""),
        "owner": t.get("Owner", ""),
        "priority": t.get("Priority", ""),
    }
