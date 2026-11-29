# -*- coding: utf-8 -*-
"""Per-provider circuit breaker for isolated AI network adapters.

The breaker is deliberately in-memory and contains no credentials or prompts.
Python 3.8 compatible.
"""
from __future__ import unicode_literals

import threading
import time

_LOCK = threading.RLock()
_FAILURE_THRESHOLD = 3
_COOLDOWN_SECONDS = 30
_STATES = {
    name: {"state": "closed", "failures": 0, "opened_until": None,
           "last_error": None}
    for name in ("openai", "gemini", "deepseek")
}


def allow_request(provider, now=None):
    """Return (allowed, safe_reason); only one half-open probe is admitted."""
    name = str(provider)
    current = time.time() if now is None else float(now)
    with _LOCK:
        state = _STATES.get(name)
        if state is None:
            return False, "unknown_provider"
        if state["state"] == "closed":
            return True, None
        if state["state"] == "open":
            if current < (state["opened_until"] or 0):
                return False, "circuit_open"
            state["state"] = "half_open"
            return True, None
        return False, "circuit_probe_in_progress"


def record_success(provider):
    """A successful validated provider response closes and resets the breaker."""
    with _LOCK:
        state = _STATES.get(str(provider))
        if state is None:
            return False
        state.update({"state": "closed", "failures": 0,
                      "opened_until": None, "last_error": None})
        return True


def record_failure(provider, error, now=None):
    """Count transport/provider failures and open after threshold or failed probe."""
    name = str(provider)
    current = time.time() if now is None else float(now)
    with _LOCK:
        state = _STATES.get(name)
        if state is None:
            return False
        state["failures"] += 1
        state["last_error"] = str(error)[:100]
        if state["state"] == "half_open" or state["failures"] >= _FAILURE_THRESHOLD:
            state["state"] = "open"
            state["opened_until"] = current + _COOLDOWN_SECONDS
        return True


def snapshot():
    """Return defensive, non-secret status metadata."""
    with _LOCK:
        return dict((name, dict(value)) for name, value in _STATES.items())


def public_status(now=None):
    """Return display-safe breaker state, including a live cooldown estimate."""
    current = time.time() if now is None else float(now)
    result = {}
    with _LOCK:
        for name, state in _STATES.items():
            opened_until = state.get("opened_until")
            remaining = 0
            if state.get("state") == "open" and opened_until is not None:
                remaining = max(0, int(opened_until - current + 0.999))
            result[name] = {
                "state": state.get("state", "closed"),
                "consecutive_failures": int(state.get("failures", 0)),
                "cooldown_remaining_seconds": remaining,
                "last_error": state.get("last_error"),
                "failure_threshold": _FAILURE_THRESHOLD,
                "cooldown_seconds": _COOLDOWN_SECONDS,
            }
    return result


def reset(provider=None):
    """Test helper and local maintenance hook."""
    names = (str(provider),) if provider is not None else tuple(_STATES)
    with _LOCK:
        for name in names:
            if name in _STATES:
                _STATES[name].update({
                    "state": "closed", "failures": 0,
                    "opened_until": None, "last_error": None,
                })
