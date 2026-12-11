"""Lightweight in-memory per-IP sliding-window rate limiter (zero external dependencies).

Used to protect /login (brute-force protection) and /privacy/remove (spam/takedown abuse).
Safe for single-process Flask / PythonAnywhere deployments and easy to reset in tests.
"""
import threading
import time
from collections import defaultdict, deque

from flask import current_app, request

_LOCK = threading.Lock()
_BUCKETS = defaultdict(deque)  # (bucket_name, client_key) -> deque[monotonic_ts]


def client_ip():
    """Return the caller's IP, honoring the first entry of X-Forwarded-For behind a proxy."""
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or request.remote_addr or "unknown"


def _prune(dq, now, window_seconds):
    cutoff = now - window_seconds
    while dq and dq[0] <= cutoff:
        dq.popleft()


def is_limited(bucket, max_attempts, window_seconds, key=None):
    """Return True if the caller has already reached max_attempts within window_seconds."""
    if current_app and not current_app.config.get("RATE_LIMIT_ENABLED", True):
        return False
    k = (bucket, key or client_ip())
    now = time.monotonic()
    with _LOCK:
        dq = _BUCKETS[k]
        _prune(dq, now, window_seconds)
        return len(dq) >= max_attempts


def record_hit(bucket, window_seconds, key=None):
    """Record one attempt (e.g., a failed login or a removal-form POST)."""
    if current_app and not current_app.config.get("RATE_LIMIT_ENABLED", True):
        return
    k = (bucket, key or client_ip())
    now = time.monotonic()
    with _LOCK:
        dq = _BUCKETS[k]
        _prune(dq, now, window_seconds)
        dq.append(now)


def clear_hits(bucket, key=None):
    """Clear recorded attempts for a caller (e.g., after a successful login)."""
    k = (bucket, key or client_ip())
    with _LOCK:
        _BUCKETS.pop(k, None)


def reset_all():
    """Clear all rate-limit buckets (for unit tests)."""
    with _LOCK:
        _BUCKETS.clear()
