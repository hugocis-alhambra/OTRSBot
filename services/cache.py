import threading
import time as _time


class _TTLCache:
    """Cache thread-safe con expiración por clave. Invalidación tras escritura."""

    def __init__(self):
        self._store = {}       # key → (value, expires_at)
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if _time.time() > expires_at:
                del self._store[key]
                return None
            return value

    def set(self, key, value, ttl):
        with self._lock:
            self._store[key] = (value, _time.time() + ttl)

    def invalidate(self, *prefixes):
        """Elimina entradas cuya clave empiece por alguno de los prefijos."""
        with self._lock:
            keys = [k for k in self._store
                    if any(k.startswith(p) for p in prefixes)]
            for k in keys:
                del self._store[k]

    def clear(self):
        with self._lock:
            self._store.clear()


_cache = _TTLCache()

# TTLs (segundos)
CACHE_TTL_NEW     = 15   # tickets nuevos: refresco rápido
CACHE_TTL_PENDING = 30   # tickets pendientes por analista
CACHE_TTL_RESOLVED = 60  # resueltos hoy: cambian poco
