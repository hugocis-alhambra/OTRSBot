import os
from dotenv import load_dotenv

load_dotenv()

def _require_env(var: str) -> str:
    """Exige que una variable de entorno esté definida y no vacía."""
    val = os.environ.get(var, "").strip()
    if not val:
        raise RuntimeError(f"Variable de entorno '{var}' no definida. Configúrala en .env")
    return val

# Configuración de la API REST de OTRS (GenericInterface)
# Webservice "oneseq" — solo lectura (TicketSearch, TicketGet)
OTRS_API = {
    "base_url": _require_env("OTRS_API_URL"),
    "user": _require_env("OTRS_API_USER"),
    "password": _require_env("OTRS_API_PASSWORD"),
}

# Webservice "BDNOTIF" — escritura (UpdateTicket, NewTicket)
OTRS_API_WRITE = {
    "base_url": _require_env("OTRS_API_WRITE_URL"),
    "user": _require_env("OTRS_API_WRITE_USER"),
    "password": _require_env("OTRS_API_WRITE_PASSWORD"),
}

# Analistas N1 disponibles para asignación
N1_ANALYSTS = [
    "luis.albarran@oneseq.es",
    "luis.ramos@oneseq.es",
    "juanramon.gonzalez@oneseq.es",
    "hugo.cisneros@oneseq.es",
]

# Puerto del servidor web
WEB_PORT = int(os.environ.get("WEB_PORT", 5050))
FLASK_DEBUG = os.environ.get("FLASK_DEBUG", "false").lower() in ("true", "1", "yes")

# Microsoft Teams webhooks
TEAMS_WEBHOOK_URL = os.environ.get("TEAMS_WEBHOOK_URL", "").strip()
TEAMS_MONITOR_URL = os.environ.get("TEAMS_MONITOR_URL", "").strip()
TEAMS_SETUP_URL = os.environ.get("TEAMS_SETUP_URL", "").strip()

# SMTP para emails individuales
SMTP_CONFIG = {
    "server": os.environ.get("SMTP_SERVER", "smtp.office365.com"),
    "port": int(os.environ.get("SMTP_PORT", 587)),
    "user": os.environ.get("SMTP_USER", "").strip(),
    "password": os.environ.get("SMTP_PASSWORD", "").strip(),
}

# VirusTotal
VT_API_KEY = os.environ.get("VT_API_KEY", "").strip()

# Autenticación web (obligatorias)
AUTH_USER = _require_env("AUTH_USER")
AUTH_PASSWORD = _require_env("AUTH_PASSWORD")
SECRET_KEY = _require_env("SECRET_KEY")

# Stellar Cyber
STELLAR_URL = os.environ.get("STELLAR_URL", "").strip()
STELLAR_USERNAME = os.environ.get("STELLAR_USERNAME", "").strip()
STELLAR_API_KEY = os.environ.get("STELLAR_API_KEY", "").strip()