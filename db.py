import requests
from datetime import datetime
from config import OTRS_API, OTRS_API_WRITE

# Desactivar warnings de SSL si el certificado es autofirmado
requests.packages.urllib3.disable_warnings(
    requests.packages.urllib3.exceptions.InsecureRequestWarning
)

# Lectura: webservice "oneseq" (TicketSearch, TicketGet)
BASE_URL = OTRS_API["base_url"]
AUTH = {"UserLogin": OTRS_API["user"], "Password": OTRS_API["password"]}

# Escritura: webservice "BDNOTIF" (UpdateTicket, NewTicket)
BASE_URL_W = OTRS_API_WRITE["base_url"]
AUTH_W = {"UserLogin": OTRS_API_WRITE["user"], "Password": OTRS_API_WRITE["password"]}


# ─── Helpers de bajo nivel ───────────────────────────────────────────────────

def _api_get(endpoint, params=None):
    """GET request a la API REST de OTRS."""
    p = {**AUTH}
    if params:
        p.update(params)
    r = requests.get(f"{BASE_URL}/{endpoint}", params=p, timeout=15, verify=False)
    r.raise_for_status()
    return r.json()


def _api_patch(data):
    """PATCH /UpdateTicket en el webservice BDNOTIF."""
    r = requests.patch(
        f"{BASE_URL_W}/UpdateTicket",
        json={**AUTH_W, **data},
        timeout=15,
        verify=False,
    )
    r.raise_for_status()
    return r.json()


# ─── Operaciones del webservice ──────────────────────────────────────────────

def _search_tickets(**filters):
    """
    Busca tickets via TicketSearch.  Devuelve lista de TicketIDs (int).
    Requiere que la operación TicketSearch esté configurada en el
    webservice 'oneseq' de OTRS.
    """
    result = _api_get("TicketSearch/_", params=filters)
    ticket_ids = result.get("TicketID", [])
    if isinstance(ticket_ids, (str, int)):
        ticket_ids = [ticket_ids]
    return [int(tid) for tid in ticket_ids]


def _get_tickets_detail(ticket_ids):
    """
    Obtiene datos completos de tickets por sus IDs via TicketGet.
    Divide en batches de 50 para evitar URLs demasiado largas.
    """
    if not ticket_ids:
        return []
    batch_size = 50
    all_tickets = []
    for i in range(0, len(ticket_ids), batch_size):
        batch = ticket_ids[i:i + batch_size]
        ids_str = ",".join(str(tid) for tid in batch)
        result = _api_get(f"TicketGet/{ids_str}")
        tickets = result.get("Ticket", [])
        if isinstance(tickets, dict):
            tickets = [tickets]
        all_tickets.extend(tickets)
    return all_tickets


def _customer_display_name(customer_id, customer_user_id):
    """Deriva un nombre legible del cliente a partir de CustomerUserID.

    Patrones:
      - 'macmillan-otrs@alhsys.es'  → 'Macmillan'
      - 'jesus.diaz@idae.es'         → 'IDAE'
      - email genérico               → dominio sin TLD
      - sin email                    → CustomerID tal cual
    """
    # Alias de clientes conocidos
    _CUSTOMER_ALIASES = {"Karnovglobal": "La Ley"}

    if not customer_user_id:
        return str(customer_id) if customer_id else ""
    local, _, domain = customer_user_id.partition("@")
    if not domain:
        return str(customer_id) if customer_id else customer_user_id
    # Correos genéricos (gmail, hotmail, etc.) → mostrar email completo
    if domain.split(".")[0].lower() in ("gmail", "hotmail", "outlook", "yahoo", "live"):
        return customer_user_id
    # Patrón *-otrs@alhsys.es  →  nombre antes de '-otrs'
    if local.endswith("-otrs"):
        name = local[:-5].replace(".", " ").title()
    else:
        # Otros: usar dominio sin TLD como nombre de organización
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


# ─── Funciones públicas ─────────────────────────────────────────────────────

def get_new_tickets(page=1, per_page=150):
    """
    Devuelve tickets en estado 'new' de la cola 'Incidentes-SOC' con paginación.
    Retorna (tickets, total_count).
    """
    year = datetime.now().year
    all_ids = _search_tickets(
        States="new",
        Types="Incident",
        Queues="Incidentes-SOC",
        SortBy="Age",
        OrderBy="Up",
        TicketCreateTimeNewerDate=f"{year}-01-01 00:00:00",
    )

    total = len(all_ids)
    offset = (page - 1) * per_page
    page_ids = all_ids[offset : offset + per_page]

    if not page_ids:
        return [], total

    raw_tickets = _get_tickets_detail(page_ids)
    tickets = [_normalize_ticket(t) for t in raw_tickets]
    tickets.sort(key=lambda t: t["create_time"] or datetime.min, reverse=True)

    return tickets, total


def assign_tickets(ticket_ids, analyst_login, new_state="pending reminder"):
    """
    Asigna una lista de tickets a un analista N1 y cambia su estado via API.
    Requiere que la operación TicketUpdate esté configurada en el
    webservice 'oneseq' de OTRS.
    """
    assigned_ids = []
    errors = []
    for tid in ticket_ids:
        try:
            payload = {
                "TicketID": tid,
                "Ticket": {
                    "State": new_state,
                    "Owner": analyst_login,
                },
            }
            if "pending" in new_state.lower():
                payload["Ticket"]["PendingTime"] = {"Diff": 1440}
            result = _api_patch(payload)
            if result.get("TicketID"):
                assigned_ids.append(tid)
            else:
                err = result.get("Error", {})
                errors.append(
                    f"#{tid}: {err.get('ErrorMessage', 'Error desconocido')}"
                )
        except Exception as e:
            errors.append(f"#{tid}: {e}")

    assigned = len(assigned_ids)
    if errors:
        return assigned > 0, f"{assigned} asignado(s). Errores: {'; '.join(errors)}", assigned_ids
    return True, f"{assigned} ticket(s) asignados a {analyst_login}.", assigned_ids


def get_all_states():
    """Devuelve estados conocidos (hardcoded)."""
    return [
        {"State": "new"},
        {"State": "open"},
        {"State": "pending reminder"},
        {"State": "closed successful"},
        {"State": "descartado/no aplica"},
    ]


def get_analyst_pending_tickets(analysts):
    """
    Devuelve los tickets en 'pending reminder' asignados a cada analista N1.
    Requiere TicketSearch configurado en el webservice.
    """
    year = datetime.now().year
    result = {}
    for a in analysts:
        result[a] = {"count": 0, "tickets": []}

    try:
        ids = _search_tickets(
            States="pending reminder",
            Queues="Incidentes-SOC",
            SortBy="Age",
            OrderBy="Up",
            TicketCreateTimeNewerDate=f"{year}-01-01 00:00:00",
        )
        if ids:
            raw = get_tickets_with_articles(ids)
            for t in raw:
                owner = t.get("Owner", "")
                if owner in result:
                    nt = _normalize_ticket(t)
                    # Detectar última actividad de agente (indica que se está tratando)
                    articles = t.get("Article", [])
                    if isinstance(articles, dict):
                        articles = [articles]
                    last_agent = None
                    has_reply = False
                    for art in articles:
                        sender_type = art.get("SenderType", "")
                        art_type = art.get("ArticleType", "")
                        # Última actividad (cualquier artículo agent/system)
                        if sender_type in ("agent", "system"):
                            try:
                                at = datetime.strptime(art.get("Created", ""), "%Y-%m-%d %H:%M:%S")
                                if last_agent is None or at > last_agent:
                                    last_agent = at
                            except (ValueError, TypeError):
                                pass
                        # Respuesta real de un analista (email, nota, llamada)
                        if sender_type == "agent" and art_type in ("note-internal", "note-external", "email-external", "phone"):
                            from_addr = art.get("From", "").lower()
                            if "morato" not in from_addr and "bbdd" not in from_addr and "notification" not in from_addr:
                                has_reply = True
                    nt["last_agent_activity"] = last_agent
                    nt["replied"] = has_reply
                    result[owner]["tickets"].append(nt)
                    result[owner]["count"] += 1
            for a in analysts:
                result[a]["tickets"].sort(
                    key=lambda t: t["create_time"] or datetime.min, reverse=True
                )
    except Exception:
        pass

    return result


def get_analyst_resolved_today(analysts):
    """
    Devuelve tickets cerrados/descartados hoy por cada analista.
    Busca en estados: closed successful (notificado a cliente) y merged (descartado/no aplica).
    Retorna {email: {closed: int, discarded: int, tickets: [...]}}.
    Cada ticket incluye: resolution_minutes, close_state.
    """
    today = datetime.now().strftime("%Y-%m-%d")
    result = {}
    for a in analysts:
        result[a] = {"closed": 0, "discarded": 0, "tickets": []}

    # Buscar ambos estados por separado y marcar el tipo
    # descartado/no aplica → cola Junk (OTRS mueve ahí los descartados)
    # closed successful → cola Incidentes-SOC
    state_config = [
        ("closed successful", "closed", "Incidentes-SOC"),
        ("descartado/no aplica", "discarded", "Junk"),
    ]
    for state, label, queue in state_config:
        try:
            ids = _search_tickets(
                States=state,
                Queues=queue,
                SortBy="Changed",
                OrderBy="Down",
                TicketChangeTimeNewerDate=f"{today} 00:00:00",
            )
            if not ids:
                continue
            raw = get_tickets_with_articles(ids)
            for t in raw:
                owner = t.get("Owner", "")
                if owner not in result:
                    continue
                nt = _normalize_ticket(t)
                changed = t.get("Changed", "")
                try:
                    nt["close_time"] = datetime.strptime(changed, "%Y-%m-%d %H:%M:%S")
                except (ValueError, TypeError):
                    nt["close_time"] = None

                # Tiempo de asignación: primer artículo del sistema/agente
                # que indica cambio de estado a pending (= momento de asignación)
                assign_time = None
                articles = t.get("Article", [])
                if isinstance(articles, dict):
                    articles = [articles]
                for art in articles:
                    sender = art.get("SenderType", "")
                    subj = (art.get("Subject", "") + " " + art.get("Body", "")).lower()
                    if sender in ("agent", "system") and ("pending" in subj or "owner update" in subj or sender == "agent"):
                        art_created = art.get("Created", "")
                        try:
                            assign_time = datetime.strptime(art_created, "%Y-%m-%d %H:%M:%S")
                            break
                        except (ValueError, TypeError):
                            pass

                # Resolución = close_time - assign_time (o create_time como fallback)
                start = assign_time or nt["create_time"]
                if start and nt["close_time"]:
                    delta = nt["close_time"] - start
                    nt["resolution_minutes"] = max(0, delta.total_seconds() / 60)
                else:
                    nt["resolution_minutes"] = None
                nt["close_state"] = label
                result[owner]["tickets"].append(nt)
                result[owner][label] += 1
        except Exception:
            pass

    return result


def get_tickets_with_articles(ticket_ids):
    """
    Obtiene tickets con todos sus artículos (AllArticles=1).
    Retorna lista de dicts raw de la API incluyendo Article[].
    """
    if not ticket_ids:
        return []
    # La API soporta hasta ~50 IDs por llamada, dividir en batches
    batch_size = 50
    all_tickets = []
    for i in range(0, len(ticket_ids), batch_size):
        batch = ticket_ids[i:i + batch_size]
        ids_str = ",".join(str(tid) for tid in batch)
        result = _api_get(f"TicketGet/{ids_str}", params={"AllArticles": 1})
        tickets = result.get("Ticket", [])
        if isinstance(tickets, dict):
            tickets = [tickets]
        all_tickets.extend(tickets)
    return all_tickets


def check_analyst_replies(analysts):
    """
    Comprueba qué tickets pendientes tienen respuesta/nota de un analista.
    Un ticket se considera 'contestado' si tiene un Article con:
      - SenderType='agent' y ArticleType='note-internal' o 'email-external'
      - From que contenga el email del analista (o cualquier @oneseq.es / @a-e.es)
    Retorna {email: {total_pending, replied, unreplied, replied_ids: []}}.
    """
    year = datetime.now().year
    result = {}
    for a in analysts:
        result[a] = {"total_pending": 0, "replied": 0, "unreplied": 0, "replied_ids": []}

    try:
        ids = _search_tickets(
            States="pending reminder",
            Queues="Incidentes-SOC",
            SortBy="Age",
            OrderBy="Up",
            TicketCreateTimeNewerDate=f"{year}-01-01 00:00:00",
        )
        if not ids:
            return result

        raw = get_tickets_with_articles(ids)
        for t in raw:
            owner = t.get("Owner", "")
            if owner not in result:
                continue
            result[owner]["total_pending"] += 1
            tid = int(t.get("TicketID", 0))

            # Revisar artículos
            articles = t.get("Article", [])
            if isinstance(articles, dict):
                articles = [articles]

            has_reply = False
            for art in articles:
                sender_type = art.get("SenderType", "")
                art_type = art.get("ArticleType", "")
                # Un agente ha escrito una nota interna o email externo
                if sender_type == "agent" and art_type in ("note-internal", "note-external", "email-external", "phone"):
                    from_addr = art.get("From", "").lower()
                    # Excluir artículos automáticos del sistema (morato, bbdd notification)
                    if "morato" not in from_addr and "bbdd" not in from_addr and "notification" not in from_addr:
                        has_reply = True
                        break

            if has_reply:
                result[owner]["replied"] += 1
                result[owner]["replied_ids"].append(tid)
            else:
                result[owner]["unreplied"] += 1
    except Exception:
        pass

    return result


# ─── Workspace: tickets de un analista con artículos ─────────────────────────

def get_owner_tickets(owner_email):
    """
    Devuelve todos los tickets en 'pending reminder' asignados a un analista,
    incluyendo artículos completos (para leer cuerpo del email).
    """
    year = datetime.now().year
    ids = _search_tickets(
        States="pending reminder",
        Queues="Incidentes-SOC",
        OwnerIDs=None,  # filtraremos por Owner después
        SortBy="Age",
        OrderBy="Up",
        TicketCreateTimeNewerDate=f"{year}-01-01 00:00:00",
    )
    if not ids:
        return []

    raw = get_tickets_with_articles(ids)
    tickets = []
    for t in raw:
        if t.get("Owner", "") != owner_email:
            continue
        nt = _normalize_ticket(t)
        # Extraer artículos relevantes
        articles = t.get("Article", [])
        if isinstance(articles, dict):
            articles = [articles]
        nt["articles"] = []
        for art in articles:
            nt["articles"].append({
                "article_id": art.get("ArticleID"),
                "sender_type": art.get("SenderType", ""),
                "article_type": art.get("ArticleType", ""),
                "from": art.get("From", ""),
                "subject": art.get("Subject", ""),
                "body": art.get("Body", ""),
                "created": art.get("Created", ""),
            })
        tickets.append(nt)

    tickets.sort(key=lambda t: t["create_time"] or datetime.min, reverse=True)
    return tickets


def add_note_to_ticket(ticket_id, subject, body, article_type="note-internal", time_unit=15, from_addr=""):
    """
    Añade una nota interna a un ticket via la API BDNOTIF (UpdateTicket).
    body puede ser HTML directo (si empieza con '<') o texto plano (se envuelve).
    """
    # Format From as "Nombre Apellido <email>" for proper OTRS display
    from_display = from_addr
    if from_addr and "@" in from_addr and "<" not in from_addr:
        local = from_addr.split("@")[0]
        name = local.replace(".", " ").title()
        from_display = f"{name} <{from_addr}>"

    # If body is already HTML, use it directly; otherwise wrap plain text
    if body.strip().startswith("<"):
        body_html = body
    else:
        body_html = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")
        body_html = f"<p>{body_html}</p>"

    article = {
        "Subject": subject,
        "Body": body_html,
        "ContentType": "text/html; charset=utf8",
        "ArticleType": article_type,
        "SenderType": "agent",
        "TimeUnit": time_unit,
    }
    if from_display:
        article["From"] = from_display
    payload = {
        "TicketID": ticket_id,
        "Article": article,
    }
    return _api_patch(payload)


def resolve_ticket(ticket_id, state="descartado/no aplica", queue="Junk"):
    """
    Cambia el estado y la cola de un ticket (para descartarlo).
    """
    payload = {
        "TicketID": ticket_id,
        "Ticket": {
            "State": state,
            "Queue": queue,
        },
    }
    return _api_patch(payload)
