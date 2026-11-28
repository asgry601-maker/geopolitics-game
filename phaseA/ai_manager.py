# -*- coding: utf-8 -*-
"""AI Manager foundation for the local geopolitics game.

This module deliberately contains no provider network calls yet. It provides
provider registration, role ownership, health snapshots and a bounded event
log. Provider adapters and API calls will be added in later, separately tested
steps. Python 3.8 compatible; standard library only.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque

_LOCK = threading.RLock()
_EVENT_LIMIT = 200
_EVENTS = deque(maxlen=_EVENT_LIMIT)

# Role ownership is explicit and centralized. The Gemini role is limited to
# abstract, non-operational conflict-state summaries for the game's UI.
PROVIDER_ROLES = {
    "openai": ("quality_monitor",),
    "gemini": ("abstract_conflict_overview",),
    "deepseek": ("diplomacy", "world_reactions", "news_chat"),
}

ENV_KEYS = {
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}

_PROVIDER_STATE = {}
for _provider in PROVIDER_ROLES:
    _configured = bool(os.environ.get(ENV_KEYS[_provider], "").strip())
    _PROVIDER_STATE[_provider] = {
        "configured": _configured,
        "status": "configured_not_tested" if _configured else "not_configured",
        "last_success": None,
        "last_error": None,
        "last_latency_ms": None,
        "consecutive_failures": 0,
    }


def _record_event(kind, provider=None, detail=None):
    """Append a small, bounded diagnostic event; never store API keys."""
    event = {
        "time": time.time(),
        "kind": str(kind)[:40],
        "provider": str(provider)[:30] if provider else None,
        "detail": str(detail)[:240] if detail is not None else None,
    }
    with _LOCK:
        _EVENTS.append(event)
    return event


def provider_roles():
    """Return a defensive copy of provider-to-role assignments."""
    return dict((name, tuple(roles)) for name, roles in PROVIDER_ROLES.items())


def provider_status(provider=None):
    """Return health metadata without exposing credentials."""
    with _LOCK:
        if provider is not None:
            state = _PROVIDER_STATE.get(str(provider))
            return dict(state) if state is not None else None
        return dict((name, dict(state))
                    for name, state in _PROVIDER_STATE.items())


def report_provider_success(provider, latency_ms=None):
    """Called by a future adapter after a validated successful response."""
    name = str(provider)
    with _LOCK:
        if name not in _PROVIDER_STATE:
            return False
        state = _PROVIDER_STATE[name]
        state["configured"] = True
        state["status"] = "online"
        state["last_success"] = time.time()
        state["last_error"] = None
        state["last_latency_ms"] = (
            max(0, int(latency_ms)) if latency_ms is not None else None
        )
        state["consecutive_failures"] = 0
    _record_event("provider_success", name)
    return True


def report_provider_failure(provider, error, retryable=True):
    """Record a provider failure without storing request/credential contents."""
    name = str(provider)
    with _LOCK:
        if name not in _PROVIDER_STATE:
            return False
        state = _PROVIDER_STATE[name]
        state["status"] = "degraded" if retryable else "error"
        state["last_error"] = str(error)[:240]
        state["consecutive_failures"] += 1
    _record_event("provider_failure", name, error)
    return True


def record_event(kind, detail=None, provider=None):
    """Record a game/monitoring event in the bounded diagnostic buffer."""
    return _record_event(kind, provider, detail)


def recent_events(limit=50):
    """Return the newest diagnostic events; maximum is always bounded."""
    try:
        count = max(0, min(int(limit), _EVENT_LIMIT))
    except (TypeError, ValueError):
        count = 50
    with _LOCK:
        if count == 0:
            return []
        return list(_EVENTS)[-count:]


def health_snapshot():
    """Return a JSON-serializable overview suitable for a future local API."""
    return {
        "ok": True,
        "manager": "initialized",
        "provider_roles": dict(
            (name, list(roles)) for name, roles in PROVIDER_ROLES.items()
        ),
        "providers": provider_status(),
        "event_count": len(recent_events(_EVENT_LIMIT)),
        "network_adapters_enabled": False,
    }


def validate_envelope(envelope):
    """Validate only the common response envelope, not domain-specific actions.

    The caller must still validate each feature's schema and game rules before
    accepting any model-generated state change.
    """
    if not isinstance(envelope, dict):
        return False, "response_must_be_object"
    if envelope.get("provider") not in PROVIDER_ROLES:
        return False, "unknown_provider"
    if not isinstance(envelope.get("content"), (dict, list, str)):
        return False, "invalid_content"
    return True, None


_record_event("manager_initialized", detail="network adapters disabled")
