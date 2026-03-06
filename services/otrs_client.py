import logging
import os
import time
import requests
import urllib3
from requests.adapters import HTTPAdapter
from config import OTRS_API, OTRS_API_WRITE

_logger = logging.getLogger(__name__)

# Lectura: webservice "oneseq" (TicketSearch, TicketGet)
BASE_URL = OTRS_API["base_url"]
AUTH = {"UserLogin": OTRS_API["user"], "Password": OTRS_API["password"]}

# Escritura: webservice "BDNOTIF" (UpdateTicket, NewTicket)
BASE_URL_W = OTRS_API_WRITE["base_url"]
AUTH_W = {"UserLogin": OTRS_API_WRITE["user"], "Password": OTRS_API_WRITE["password"]}

# Verificación SSL: usar CA bundle custom si se proporciona, o desactivar
# para CAs internas corporativas (variable OTRS_SSL_CERT_PATH).
_ssl_verify = os.environ.get("OTRS_SSL_CERT_PATH", "false")
if _ssl_verify.lower() in ("false", "0", "no", ""):
    _ssl_verify = False
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Sesiones reutilizables (connection pooling / keep-alive)
_adapter = HTTPAdapter(pool_connections=2, pool_maxsize=10)
_session_read = requests.Session()
_session_read.verify = _ssl_verify
_session_read.mount("https://", _adapter)
_session_read.mount("http://", _adapter)
_session_write = requests.Session()
_session_write.verify = _ssl_verify
_session_write.mount("https://", _adapter)
_session_write.mount("http://", _adapter)


def _api_get(endpoint, params=None):
    """GET request a la API REST de OTRS."""
    p = {**AUTH}
    if params:
        p.update(params)
    t0 = time.time()
    r = _session_read.get(f"{BASE_URL}/{endpoint}", params=p, timeout=15)
    elapsed = int((time.time() - t0) * 1000)
    if elapsed > 3000:
        _logger.warning("OTRS GET %s tardó %d ms", endpoint.split("/")[0], elapsed)
    r.raise_for_status()
    return r.json()


def _api_patch(data):
    """PATCH /UpdateTicket en el webservice BDNOTIF."""
    t0 = time.time()
    r = _session_write.patch(
        f"{BASE_URL_W}/UpdateTicket",
        json={**AUTH_W, **data},
        timeout=15,
    )
    elapsed = int((time.time() - t0) * 1000)
    if elapsed > 3000:
        _logger.warning("OTRS PATCH UpdateTicket tardó %d ms", elapsed)
    r.raise_for_status()
    return r.json()


def _search_tickets(**filters):
    """
    Busca tickets via TicketSearch.  Devuelve lista de TicketIDs (int).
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


def get_tickets_with_articles(ticket_ids):
    """
    Obtiene tickets con todos sus artículos (AllArticles=1).
    Retorna lista de dicts raw de la API incluyendo Article[].
    """
    if not ticket_ids:
        return []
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
