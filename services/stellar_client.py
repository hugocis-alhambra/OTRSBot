from config import (STELLAR_URL, STELLAR_USERNAME, STELLAR_API_KEY,
                    STELLAR_USERNAME_LR, STELLAR_API_KEY_LR)

_stellar_api = None
_stellar_api_lr = None


def get_stellar():
    global _stellar_api
    if _stellar_api is None and STELLAR_URL and STELLAR_API_KEY:
        from stellar_api import StellarCyberAPI
        _stellar_api = StellarCyberAPI(STELLAR_URL, STELLAR_USERNAME, STELLAR_API_KEY)
    return _stellar_api


def get_stellar_lr():
    """Cliente Stellar Cyber con credenciales de Luis Ramos."""
    global _stellar_api_lr
    if _stellar_api_lr is None and STELLAR_URL and STELLAR_API_KEY_LR:
        from stellar_api import StellarCyberAPI
        _stellar_api_lr = StellarCyberAPI(STELLAR_URL, STELLAR_USERNAME_LR, STELLAR_API_KEY_LR)
    return _stellar_api_lr
