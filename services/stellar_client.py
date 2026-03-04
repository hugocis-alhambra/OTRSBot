from config import STELLAR_URL, STELLAR_USERNAME, STELLAR_API_KEY

_stellar_api = None


def get_stellar():
    global _stellar_api
    if _stellar_api is None and STELLAR_URL and STELLAR_API_KEY:
        from stellar_api import StellarCyberAPI
        _stellar_api = StellarCyberAPI(STELLAR_URL, STELLAR_USERNAME, STELLAR_API_KEY)
    return _stellar_api
