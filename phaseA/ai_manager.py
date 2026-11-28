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

# In-memory inter-provider mailbox. Messages expire by age and are bounded.
_MESSAGE_LIMIT = 300
_MESSAGE_MAX_BYTES = 16384
_MESSAGE_TTL_SECONDS = 600
_MESSAGES = deque(maxlen=_MESSAGE_LIMIT)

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
        "mailbox": mailbox_snapshot(),
        "network_adapters_enabled": False,
    }



def enqueue_message(sender, sender_role, recipient, recipient_role,
                    content, correlation_id=None):
    """Queue a bounded message between providers with explicit role checks.

    This is an in-process mailbox only; it performs no network request and
    cannot mutate game state. A future adapter must separately validate any
    proposed game action before it reaches the engine.
    """
    sender = str(sender)
    recipient = str(recipient)
    sender_role = str(sender_role)
    recipient_role = str(recipient_role)
    if sender not in PROVIDER_ROLES or recipient not in PROVIDER_ROLES:
        return False, "unknown_provider"
    if sender_role not in PROVIDER_ROLES[sender]:
        return False, "sender_role_not_allowed"
    if recipient_role not in PROVIDER_ROLES[recipient]:
        return False, "recipient_role_not_allowed"
    try:
        import json
        encoded = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return False, "content_not_json_serializable"
    if not isinstance(content, (dict, list, str)):
        return False, "invalid_content"
    if len(encoded.encode("utf-8")) > _MESSAGE_MAX_BYTES:
        return False, "message_too_large"

    now = time.time()
    message = {
        "id": "%s-%s" % (int(now * 1000), str(int(now * 1000000) % 1000000)),
        "sender": sender,
        "sender_role": sender_role,
        "recipient": recipient,
        "recipient_role": recipient_role,
        "correlation_id": str(correlation_id)[:80] if correlation_id else None,
        "created_at": now,
        "status": "pending",
        "content": content,
    }
    with _LOCK:
        cutoff = now - _MESSAGE_TTL_SECONDS
        while _MESSAGES and _MESSAGES[0].get("created_at", 0) < cutoff:
            _MESSAGES.popleft()
        _MESSAGES.append(message)
    _record_event("inter_ai_message_queued", sender,
                  "%s -> %s" % (sender_role, recipient_role))
    return True, dict(message)


def poll_messages(recipient, limit=10):
    """Fetch pending messages addressed to a provider; mark them received."""
    recipient = str(recipient)
    if recipient not in PROVIDER_ROLES:
        return []
    try:
        count = max(1, min(int(limit), 30))
    except (TypeError, ValueError):
        count = 10
    now = time.time()
    cutoff = now - _MESSAGE_TTL_SECONDS
    results = []
    with _LOCK:
        for message in _MESSAGES:
            if message.get("created_at", 0) < cutoff:
                continue
            if message.get("recipient") == recipient and message.get("status") == "pending":
                message["status"] = "received"
                results.append(dict(message))
                if len(results) >= count:
                    break
    return results


def acknowledge_message(recipient, message_id, status="processed"):
    """Acknowledge only messages owned by the receiving provider."""
    recipient = str(recipient)
    if recipient not in PROVIDER_ROLES:
        return False
    if status not in ("processed", "rejected"):
        return False
    with _LOCK:
        for message in _MESSAGES:
            if (message.get("id") == str(message_id)
                    and message.get("recipient") == recipient
                    and message.get("status") == "received"):
                message["status"] = status
                _record_event("inter_ai_message_" + status, recipient,
                              message.get("sender"))
                return True
    return False


def mailbox_snapshot():
    """Return counts only; message contents are never included in health data."""
    now = time.time()
    cutoff = now - _MESSAGE_TTL_SECONDS
    with _LOCK:
        active = [m for m in _MESSAGES if m.get("created_at", 0) >= cutoff]
    counts = {}
    for status in ("pending", "received", "processed", "rejected"):
        counts[status] = sum(1 for item in active if item.get("status") == status)
    return {"active_messages": len(active), "counts": counts,
            "max_messages": _MESSAGE_LIMIT,
            "message_ttl_seconds": _MESSAGE_TTL_SECONDS}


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
