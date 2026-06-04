# src/utils/cache.py
import json
import hashlib
import time
from pathlib import Path

CACHE_DIR = Path("cache")
CACHE_DIR.mkdir(exist_ok=True)

DEFAULT_MAX_AGE_HOURS = 24   # financial data; set to 0 to disable caching


def _cache_path(key: str) -> Path:
    digest = hashlib.md5(key.encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{digest}.json"


def get_cache(key: str, max_age_hours: float = DEFAULT_MAX_AGE_HOURS):
    path = _cache_path(key)
    if not path.exists():
        return None
    # Expire old entries
    if max_age_hours > 0:
        age_hours = (time.time() - path.stat().st_mtime) / 3600
        if age_hours > max_age_hours:
            path.unlink(missing_ok=True)
            return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def set_cache(key: str, value, max_age_hours: float = DEFAULT_MAX_AGE_HOURS):
    if max_age_hours == 0:
        return
    path = _cache_path(key)
    try:
        path.write_text(
            json.dumps(value, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass