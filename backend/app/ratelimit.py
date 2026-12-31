"""How often a person or a service may write. Counted on each replica, so with two the limit is up to twice this."""
import threading
import time

from app.config import settings
from app.problems import refuse

_buckets: dict[str, tuple[float, float]] = {}
_lock = threading.Lock()


def take(key: str, per_minute: int, burst: int) -> bool:
    now = time.monotonic()
    with _lock:
        if len(_buckets) > 20000:
            for k in [k for k, (_, at) in _buckets.items() if now - at > 120]:
                del _buckets[k]
        left, at = _buckets.get(key, (float(burst), now))
        left = min(float(burst), left + (now - at) * per_minute / 60)
        ok = left >= 1
        _buckets[key] = (left - 1 if ok else left, now)
        return ok


def writes(person_id: str) -> None:
    n = settings.writes_per_minute
    if n and not take(f"w:{person_id}", n, max(10, n // 4)):
        raise refuse(429, "You are writing too fast. Wait a few seconds.", headers={"Retry-After": "5"})
