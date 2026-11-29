# -*- coding: utf-8 -*-
"""AI Manager foundation for the local geopolitics game.

This module owns provider roles, health snapshots, bounded mailboxes and
workflow lifecycle state. Network transport is isolated in ai_provider_adapters.
Python 3.8 compatible; standard library only.
"""
from __future__ import annotations

import json
import os
import tempfile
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
    "deepseek": ("diplomacy", "world_reactions", "news_chat", "player_chat"),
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


def set_provider_configured(provider, configured):
    """Synchronize non-secret credential availability from the adapter layer."""
    name = str(provider)
    if name not in _PROVIDER_STATE:
        return False
    configured = bool(configured)
    with _LOCK:
        state = _PROVIDER_STATE[name]
        state["configured"] = configured
        if configured and state["status"] == "not_configured":
            state["status"] = "configured_not_tested"
        elif not configured and state["status"] == "configured_not_tested":
            state["status"] = "not_configured"
    return True


def report_provider_success(provider, latency_ms=None):
    """Called by a provider adapter after a validated successful response."""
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
        "network_adapters_enabled": any(
            state.get("configured", False)
            for state in provider_status().values()
        ),
    }



def enqueue_message(sender, sender_role, recipient, recipient_role,
                    content, correlation_id=None):
    """Queue a bounded message between providers with explicit role checks.

    This is an in-process mailbox only; it performs no network request and
    cannot mutate game state. A provider adapter must separately validate any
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
    """Fetch highest-priority pending messages; aging prevents starvation."""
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
        # Worker polling also drives lease recovery, even when the dashboard
        # is closed and no monitoring endpoint is being refreshed.
        _expire_requests_locked(now)
        pending = [
            message for message in _MESSAGES
            if message.get("created_at", 0) >= cutoff
            and message.get("recipient") == recipient
            and message.get("status") == "pending"
        ]
        pending.sort(key=lambda item: (
            -_message_priority_score(item, now),
            item.get("created_at", 0),
        ))
        for message in pending[:count]:
            message["status"] = "received"
            message["received_at"] = now
            results.append(dict(message))
        if results:
            _persist_state_locked()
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
                _persist_state_locked()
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


_record_event("manager_initialized", detail="provider adapters isolated")


# Role-specific output contracts. These describe informational outputs only;
# none of the roles can issue executable commands or directly change game state.
_ROLE_PAYLOAD_RULES = {
    "quality_monitor": {
        "required": ("severity", "findings"),
        "allowed": ("severity", "findings", "recommendations", "component"),
        "severity": ("info", "warning", "critical"),
        "list_fields": ("findings", "recommendations"),
        "dict_fields": {
            "findings": {
                "allowed": ("component", "severity", "summary"),
                "required": ("severity", "summary"),
            },
        },
    },
    "abstract_conflict_overview": {
        "required": ("overall_status", "summary", "regions"),
        "allowed": ("overall_status", "summary", "regions"),
        "overall_status": ("stable", "tense", "crisis", "unknown"),
        "list_fields": ("regions",),
        "dict_fields": {
            "regions": {
                "allowed": ("region", "status", "intensity", "summary"),
                "required": ("region", "status"),
            },
        },
    },
    "diplomacy": {
        "required": ("counterpart", "topic", "proposal_summary"),
        "allowed": ("counterpart", "topic", "proposal_summary",
                    "response_position", "public_message", "request_direction",
                    "support_category", "participation_status",
                    "participating_countries", "invitation_id",
                    "reviewing_country", "participation_decision",
                    "decision_summary", "initiating_country", "meeting_id",
                    "meeting_decision", "no_offer", "reply",
                    "conversation_id", "proposal_id", "agreement_decision"),
        "participation_decision": ("accept", "decline", "pending"),
        "agreement_decision": ("accept", "reject"),
        "meeting_decision": ("accept", "reject"),
        "meeting_chat_turn": {
            "required": ("counterpart", "topic", "proposal_summary", "meeting_id",
                         "responding_country", "in_reply_to_message_id", "reply"),
            "allowed": ("counterpart", "topic", "proposal_summary", "meeting_id",
                        "responding_country", "in_reply_to_message_id", "reply"),
        },
        "response_position": ("supportive", "neutral", "opposed", "pending"),
        "request_direction": ("player_requests_ai", "ai_requests_player",
                              "ai_offers_player", "player_offers_ai"),
        "support_category": ("political_support", "mediation",
                             "ceasefire_support", "humanitarian_support",
                             "civilian_economic_support",
                             "direct_conflict_participation", "refusal",
                             "not_applicable"),
        "participation_status": ("not_requested", "pending", "accepted",
                                 "declined", "not_applicable"),
        "list_fields": ("participating_countries",),
    },
    "world_reactions": {
        "required": ("event_id", "reactions"),
        "allowed": ("event_id", "reactions"),
        "list_fields": ("reactions",),
        "dict_fields": {
            "reactions": {
                "allowed": ("actor", "stance", "summary"),
                "required": ("actor", "stance"),
            },
        },
    },
    "news_chat": {
        "required": ("headline", "summary", "category"),
        "allowed": ("headline", "summary", "category"),
        "category": ("politics", "economy", "society", "diplomacy",
                     "infrastructure", "general"),
    },
    "player_chat": {
        "required": ("reply",),
        "allowed": ("reply", "topic"),
    },
}

_ENVELOPE_TYPES = ("request", "response", "notice")


def validate_role_payload(provider, role, payload):
    """Validate a provider's informational output against its assigned role.

    This is structural validation, not fact-checking. In particular, the
    conflict overview accepts only broad status labels and region summaries;
    it does not accept units, targets, routes, tactics, or executable actions.
    """
    provider = str(provider)
    role = str(role)
    if provider not in PROVIDER_ROLES:
        return False, "unknown_provider"
    if role not in PROVIDER_ROLES[provider]:
        return False, "role_not_assigned"
    if not isinstance(payload, dict):
        return False, "payload_must_be_object"
    rule = _ROLE_PAYLOAD_RULES.get(role)
    if rule is None:
        return False, "missing_role_contract"
    keys = set(payload.keys())
    missing = [key for key in rule.get("required", ()) if key not in keys]
    if missing:
        return False, "missing_fields:" + ",".join(missing)
    unknown = keys.difference(rule.get("allowed", ()))
    if unknown:
        return False, "unknown_fields:" + ",".join(sorted(str(k) for k in unknown))
    for field in ("severity", "overall_status", "response_position", "category",
                  "request_direction", "support_category", "participation_status",
                  "participation_decision", "agreement_decision", "meeting_decision"):
        if field in payload and field in rule:
            if payload[field] not in rule[field]:
                return False, "invalid_" + field
    if "no_offer" in payload and not isinstance(payload.get("no_offer"), bool):
        return False, "invalid_no_offer"
    for field in ("component", "counterpart", "topic", "proposal_summary",
                  "public_message", "summary", "headline", "event_id", "reply", "topic",
                  "invitation_id", "reviewing_country", "decision_summary",
                  "initiating_country", "conversation_id", "proposal_id", "meeting_id"):
        if field in payload:
            value = payload[field]
            if not isinstance(value, str) or not value.strip() or len(value) > 2000:
                return False, "invalid_" + field
    for field in rule.get("list_fields", ()):
        # List-valued fields may be optional; validate them only when supplied.
        if field not in payload:
            continue
        value = payload.get(field)
        if not isinstance(value, list) or len(value) > 30:
            return False, "invalid_" + field
        for item in value:
            if not isinstance(item, (str, dict)):
                return False, "invalid_" + field + "_item"
            if isinstance(item, str) and len(item) > 1000:
                return False, "oversized_" + field + "_item"
            if isinstance(item, dict):
                if len(item) > 12:
                    return False, "oversized_" + field + "_item"
                item_rule = rule.get("dict_fields", {}).get(field)
                if item_rule is None:
                    return False, "object_items_not_allowed_in_" + field
                item_keys = set(item.keys())
                item_missing = [key for key in item_rule.get("required", ())
                                if key not in item_keys]
                if item_missing:
                    return False, "missing_" + field + "_item_fields"
                item_unknown = item_keys.difference(item_rule.get("allowed", ()))
                if item_unknown:
                    return False, "unknown_" + field + "_item_fields"
                for key, value in item.items():
                    if key == "intensity" and field == "regions":
                        continue
                    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
                        return False, "invalid_" + field + "_item_value"
                if field == "regions":
                    if item.get("status") not in ("stable", "tense", "crisis", "unknown"):
                        return False, "invalid_region_status"
                    if "intensity" in item:
                        intensity = item.get("intensity")
                        if isinstance(intensity, bool) or not isinstance(intensity, int) or not 0 <= intensity <= 3:
                            return False, "invalid_region_intensity"
                if field == "findings" and item.get("severity") not in ("info", "warning", "critical"):
                    return False, "invalid_finding_severity"
                if field == "reactions" and item.get("stance") not in ("supportive", "neutral", "opposed", "concerned"):
                    return False, "invalid_reaction_stance"
    return True, None


def create_envelope(provider, role, message_type, correlation_id, content):
    """Build a standard, role-checked message envelope for the AI mailbox."""
    provider = str(provider)
    role = str(role)
    if provider not in PROVIDER_ROLES:
        return False, "unknown_provider"
    if role not in PROVIDER_ROLES[provider]:
        return False, "role_not_assigned"
    if message_type not in _ENVELOPE_TYPES:
        return False, "invalid_message_type"
    if not isinstance(correlation_id, str) or not correlation_id.strip():
        return False, "correlation_id_required"
    if len(correlation_id) > 80:
        return False, "correlation_id_too_long"
    valid, reason = validate_role_payload(provider, role, content)
    if not valid:
        return False, reason
    return True, {
        "provider": provider,
        "role": role,
        "message_type": message_type,
        "correlation_id": correlation_id,
        "created_at": time.time(),
        "content": content,
    }


def validate_standard_envelope(envelope):
    """Validate a complete standard envelope before it is routed or consumed."""
    if not isinstance(envelope, dict):
        return False, "envelope_must_be_object"
    provider = envelope.get("provider")
    role = envelope.get("role")
    message_type = envelope.get("message_type")
    correlation_id = envelope.get("correlation_id")
    if message_type not in _ENVELOPE_TYPES:
        return False, "invalid_message_type"
    if not isinstance(correlation_id, str) or not correlation_id.strip():
        return False, "correlation_id_required"
    if len(correlation_id) > 80:
        return False, "correlation_id_too_long"
    return validate_role_payload(provider, role, envelope.get("content"))


def role_contracts():
    """Return a safe, serializable summary of accepted output fields per role."""
    result = {}
    for role, rule in _ROLE_PAYLOAD_RULES.items():
        result[role] = {
            "required": list(rule.get("required", ())),
            "allowed": list(rule.get("allowed", ())),
            "list_fields": list(rule.get("list_fields", ())),
            "informational_only": True,
        }
        for field in ("severity", "overall_status", "response_position", "category",
                      "request_direction", "support_category", "participation_status"):
            if field in rule:
                result[role][field + "_values"] = list(rule[field])
    return result


# Request lifecycle registry. This tracks work independently from mailbox
# delivery, so requests can be audited even after a mailbox item is acknowledged.
import uuid as _uuid

_REQUEST_LIMIT = 120
_REQUEST_TTL_SECONDS = 1800
_PROVIDER_PENDING_LIMIT = 40
_PROVIDER_INFLIGHT_LIMIT = 3
_PROCESSING_LEASE_SECONDS = 90
_STALLED_RECOVERIES = 0
_CAPACITY_REJECTIONS = {"global": 0, "provider": 0}
_REQUESTS = {}
_DEAD_LETTER_LIMIT = 200
_DEAD_LETTERS = deque(maxlen=_DEAD_LETTER_LIMIT)
_PERSISTENCE_SCHEMA_VERSION = 1
_PERSISTENCE_LOCK = threading.Lock()
_PERSISTENCE_PATH = os.environ.get(
    "GEO_AI_WORKFLOW_STATE_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "ai_workflow_state.json")
)
_PERSISTENCE_STATUS = {
    "enabled": True, "last_save": None, "last_load": None,
    "last_error": None, "loaded_requests": 0, "loaded_dead_letters": 0,
}

def _finish_current_attempt_locked(request, outcome, now, error=None):
    """Close the latest attempt using safe outcome metadata only."""
    history = request.setdefault("attempt_history", [])
    if not history:
        history.append({
            "attempt": int(request.get("retry_count", 0)) + 1,
            "queued_at": request.get("created_at", now),
            "started_at": request.get("processing_started_at"),
            "finished_at": None, "outcome": "queued", "error_code": None,
        })
    current = history[-1]
    if current.get("finished_at") is not None:
        return
    current["finished_at"] = now
    current["outcome"] = outcome
    current["error_code"] = _dead_letter_error_code(error) if error else None

def _queue_next_attempt_locked(request, now):
    """Append a clean record for the next queued attempt."""
    request.setdefault("attempt_history", []).append({
        "attempt": int(request.get("retry_count", 0)) + 1,
        "queued_at": now, "started_at": None, "finished_at": None,
        "outcome": "queued", "error_code": None,
    })

def _dead_letter_error_code(error):
    """Map diagnostics to an allowlisted code; never archive arbitrary exception text."""
    value = str(error or "").strip().lower()
    known = {
        "worker_stalled", "server_restarted", "network_timeout", "provider_timeout",
        "provider_unavailable", "rate_limited", "circuit_open",
        "request_expired", "provider_error",
    }
    if value in known:
        return value
    if value.startswith("invalid_response"):
        return "invalid_response"
    if value.startswith("worker_stalled"):
        return "worker_stalled"
    return "provider_error"

def _archive_terminal_request_locked(request, now):
    """Archive safe metadata once when a request reaches a terminal failure."""
    status = request.get("status")
    if status not in ("failed", "expired"):
        return False
    request_id = request.get("request_id")
    if any(item.get("request_id") == request_id for item in _DEAD_LETTERS):
        return False
    _DEAD_LETTERS.append({
        "request_id": request_id,
        "recipient": request.get("recipient"),
        "role": request.get("recipient_role"),
        "status": status,
        "created_at": request.get("created_at"),
        "closed_at": request.get("updated_at", now),
        "retry_count": request.get("retry_count", 0),
        "priority": request.get("priority", 50),
        "error_code": _dead_letter_error_code(request.get("error")),
        "attempt_history": [dict(attempt) for attempt in request.get("attempt_history", [])],
    })
    return True

def dead_letter_snapshot(limit=20):
    """Return a bounded, read-only archive containing safe failure metadata only."""
    try:
        count = max(0, min(int(limit), 50))
    except (TypeError, ValueError):
        count = 20
    with _LOCK:
        records = list(_DEAD_LETTERS)
        records.reverse()
        return {
            "count": len(_DEAD_LETTERS),
            "max_entries": _DEAD_LETTER_LIMIT,
                        "records": [
                dict(item, attempt_history=[
                    dict(attempt) for attempt in item.get("attempt_history", [])
                ])
                for item in records[:count]
            ],
        }

# Higher values are delivered first within each provider mailbox.
# Waiting-time aging prevents low-priority work from being starved.
_ROLE_PRIORITIES = {
    "player_chat": 100,
    "diplomacy": 85,
    "news_chat": 60,
    "world_reactions": 50,
    "abstract_conflict_overview": 40,
    "quality_monitor": 30,
}
_PRIORITY_MAX = 100
_PRIORITY_AGING_SECONDS = 30.0


def _workflow_priority(role, task_metadata=None):
    """Return a bounded role priority with an optional internal override."""
    metadata = task_metadata if isinstance(task_metadata, dict) else {}
    requested = metadata.get("priority")
    if isinstance(requested, int) and not isinstance(requested, bool):
        return max(0, min(_PRIORITY_MAX, requested))
    return _ROLE_PRIORITIES.get(str(role), 50)


def _message_priority_score(message, now):
    """Priority plus bounded waiting-time aging; FIFO breaks ties."""
    try:
        priority = max(0, min(_PRIORITY_MAX, int(message.get("priority", 50))))
    except (TypeError, ValueError):
        priority = 50
    age = max(0.0, now - float(message.get("created_at", now)))
    return priority + min(20.0, age / _PRIORITY_AGING_SECONDS)



def _expire_requests_locked(now):
    global _STALLED_RECOVERIES
    cutoff = now - _REQUEST_TTL_SECONDS
    expired = []
    newly_expired = []
    recovered = []
    failed_stalled = []
    for request_id, request in list(_REQUESTS.items()):
        if request.get("created_at", 0) < cutoff:
            expired.append(request_id)
            continue
        if (request.get("status") in ("queued", "processing")
                and now > request.get("deadline", now + 1)):
            request["status"] = "expired"
            request["updated_at"] = now
            message_id = request.get("mailbox_message_id")
            for message in _MESSAGES:
                if (message.get("id") == message_id
                        and message.get("status") in ("pending", "received")):
                    message["status"] = "rejected"
                    break
            _finish_current_attempt_locked(request, "expired", now, "request_expired")
            _archive_terminal_request_locked(request, now)
            newly_expired.append(request_id)
            continue
        status = request.get("status")
        if status not in ("queued", "processing"):
            continue
        mailbox_item = None
        message_id = request.get("mailbox_message_id")
        for message in _MESSAGES:
            if message.get("id") == message_id:
                mailbox_item = message
                break
        if status == "processing":
            stalled_since = request.get("processing_started_at")
            if stalled_since is None:
                stalled_since = request.get("updated_at", now)
        elif mailbox_item is not None and mailbox_item.get("status") == "received":
            stalled_since = mailbox_item.get(
                "received_at", mailbox_item.get("created_at", now))
        else:
            continue
        if now - stalled_since < _PROCESSING_LEASE_SECONDS:
            continue
        if (request.get("retry_count", 0) < 2 and mailbox_item is not None
                and now < request.get("deadline", 0)
                and mailbox_item.get("status") in ("pending", "received")):
            # Rotate correlation on every recovery so a late response from the
            # abandoned worker attempt cannot complete the requeued request.
            _finish_current_attempt_locked(request, "retry_scheduled", now, "worker_stalled")
            correlation_id = _uuid.uuid4().hex
            mailbox_item["correlation_id"] = correlation_id
            mailbox_item["status"] = "pending"
            mailbox_item["created_at"] = now
            mailbox_item["received_at"] = None
            request["correlation_id"] = correlation_id
            request["retry_count"] = request.get("retry_count", 0) + 1
            request["status"] = "queued"
            request["processing_started_at"] = None
            request["error"] = "worker_stalled_requeued"
            request["updated_at"] = now
            _queue_next_attempt_locked(request, now)
            _STALLED_RECOVERIES += 1
            recovered.append(request_id)
        else:
            request["status"] = "failed"
            request["processing_started_at"] = None
            request["error"] = "worker_stalled"
            request["updated_at"] = now
            if mailbox_item is not None:
                mailbox_item["status"] = "rejected"
            _finish_current_attempt_locked(request, "failed", now, "worker_stalled")
            _archive_terminal_request_locked(request, now)
            failed_stalled.append(request_id)
    for request_id in expired:
        _REQUESTS.pop(request_id, None)
    for request_id in newly_expired:
        _record_event("ai_request_expired", detail=request_id)
    for request_id in recovered:
        _record_event("ai_request_stalled_requeued", detail=request_id)
    for request_id in failed_stalled:
        _record_event("ai_request_stalled_failed", detail=request_id)
    changed = len(expired) + len(newly_expired) + len(recovered) + len(failed_stalled)
    if changed:
        _persist_state_locked()
    return changed


def _copy_workflow_request(request):
    """Return a defensive request copy, including nested attempt metadata."""
    copied = dict(request)
    copied["attempt_history"] = [
        dict(attempt) for attempt in request.get("attempt_history", [])
    ]
    return copied

def create_workflow_request(sender, sender_role, recipient, recipient_role,
                            request_payload, timeout_seconds=180,
                            task_metadata=None):
    """Create a tracked provider request and enqueue its delivery atomically.

    The request is a coordination envelope only. The eventual provider output
    must pass its role contract before it is stored as a response.
    """
    sender = str(sender)
    recipient = str(recipient)
    sender_role = str(sender_role)
    recipient_role = str(recipient_role)
    if sender not in PROVIDER_ROLES and not (sender == "game_engine" and sender_role == "game_runtime"):
        return False, "unknown_sender"
    if recipient not in PROVIDER_ROLES:
        return False, "unknown_recipient"
    if sender != "game_engine" and sender_role not in PROVIDER_ROLES[sender]:
        return False, "sender_role_not_allowed"
    if sender == "game_engine" and sender_role != "game_runtime":
        return False, "sender_role_not_allowed"
    if recipient_role not in PROVIDER_ROLES[recipient]:
        return False, "recipient_role_not_allowed"
    if not isinstance(request_payload, (dict, list, str)):
        return False, "invalid_request_payload"
    try:
        import json
        encoded = json.dumps(request_payload, ensure_ascii=False,
                             separators=(",", ":"))
    except (TypeError, ValueError):
        return False, "request_not_json_serializable"
    if len(encoded.encode("utf-8")) > _MESSAGE_MAX_BYTES:
        return False, "request_too_large"
    try:
        timeout = max(15, min(int(timeout_seconds), 900))
    except (TypeError, ValueError):
        timeout = 180

    now = time.time()
    metadata = dict(task_metadata) if isinstance(task_metadata, dict) else {}
    priority = _workflow_priority(recipient_role, metadata)
    request_id = _uuid.uuid4().hex
    correlation_id = request_id
    message = {
        "id": _uuid.uuid4().hex,
        "sender": sender,
        "sender_role": sender_role,
        "recipient": recipient,
        "recipient_role": recipient_role,
        "correlation_id": correlation_id,
        "created_at": now,
        "priority": priority,
        "status": "pending",
        "content": {
            "request_id": request_id,
            "request": request_payload,
            "expected_response_role": recipient_role,
        },
    }
    if len(encoded.encode("utf-8")) + 200 > _MESSAGE_MAX_BYTES:
        return False, "request_too_large"
    request = {
        "request_id": request_id,
        "correlation_id": correlation_id,
        "sender": sender,
        "sender_role": sender_role,
        "recipient": recipient,
        "recipient_role": recipient_role,
        "status": "queued",
        "created_at": now,
        "updated_at": now,
        "deadline": now + timeout,
        "timeout_seconds": timeout,
        "error": None,
        "response": None,
        "mailbox_message_id": message["id"],
        "retry_count": 0,
        "priority": priority,
        "task_metadata": metadata,
        "attempt_history": [{
            "attempt": 1, "queued_at": now, "started_at": None,
            "finished_at": None, "outcome": "queued", "error_code": None,
        }],
    }
    with _LOCK:
        _expire_requests_locked(now)
        cutoff = now - _MESSAGE_TTL_SECONDS
        while _MESSAGES and _MESSAGES[0].get("created_at", 0) < cutoff:
            _MESSAGES.popleft()
        active = [
            item for item in _REQUESTS.values()
            if item.get("status") in ("queued", "processing")
        ]
        if len(active) >= _REQUEST_LIMIT:
            _CAPACITY_REJECTIONS["global"] += 1
            return False, "queue_full"
        provider_pending = sum(
            1 for item in active
            if item.get("recipient") == recipient
            and item.get("status") == "queued"
        )
        if provider_pending >= _PROVIDER_PENDING_LIMIT:
            _CAPACITY_REJECTIONS["provider"] += 1
            return False, "provider_capacity_reached"
        if len(_MESSAGES) >= _MESSAGE_LIMIT:
            return False, "mailbox_full"
        _REQUESTS[request_id] = request
        _MESSAGES.append(message)
        _persist_state_locked()
    _record_event("ai_request_queued", sender,
                  "%s -> %s" % (sender_role, recipient_role))
    return True, _copy_workflow_request(request)


def mark_workflow_processing(provider, request_id):
    """Mark a queued request as being handled by its assigned recipient."""
    provider = str(provider)
    now = time.time()
    with _LOCK:
        _expire_requests_locked(now)
        request = _REQUESTS.get(str(request_id))
        if request is None:
            return False, "request_not_found"
        if request.get("recipient") != provider:
            return False, "recipient_mismatch"
        if request.get("status") != "queued":
            return False, "invalid_status_transition"
        provider_inflight = sum(
            1 for item in _REQUESTS.values()
            if item.get("recipient") == provider
            and item.get("status") == "processing"
        )
        if provider_inflight >= _PROVIDER_INFLIGHT_LIMIT:
            return False, "provider_busy"
        if now > request.get("deadline", 0):
            request["status"] = "expired"
            request["updated_at"] = now
            _finish_current_attempt_locked(request, "expired", now, "request_expired")
            _archive_terminal_request_locked(request, now)
            return False, "request_expired"
        request["status"] = "processing"
        request["processing_started_at"] = now
        history = request.setdefault("attempt_history", [])
        if history:
            history[-1]["started_at"] = now
            history[-1]["outcome"] = "processing"
        request["updated_at"] = now
        _persist_state_locked()
    _record_event("ai_request_processing", provider, str(request_id))
    return True, None


def submit_workflow_response(provider, role, correlation_id, payload):
    """Accept a response only from the expected provider/role and schema."""
    provider = str(provider)
    role = str(role)
    correlation_id = str(correlation_id)
    now = time.time()
    with _LOCK:
        _expire_requests_locked(now)
        request = None
        for item in _REQUESTS.values():
            if item.get("correlation_id") == correlation_id:
                request = item
                break
        if request is None:
            return False, "request_not_found"
        if request.get("recipient") != provider:
            return False, "provider_mismatch"
        if request.get("recipient_role") != role:
            return False, "role_mismatch"
        if request.get("status") not in ("queued", "processing"):
            return False, "invalid_status_transition"
        if now > request.get("deadline", 0):
            request["status"] = "expired"
            request["updated_at"] = now
            _finish_current_attempt_locked(request, "expired", now, "request_expired")
            _archive_terminal_request_locked(request, now)
            return False, "request_expired"
        valid, reason = validate_role_payload(provider, role, payload)
        if not valid:
            request["status"] = "failed"
            request["error"] = "invalid_response:" + str(reason)
            request["updated_at"] = now
            _finish_current_attempt_locked(request, "failed", now, request["error"])
            _archive_terminal_request_locked(request, now)
            _persist_state_locked()
            _record_event("ai_response_rejected", provider, reason)
            return False, reason
        request["response"] = payload
        request["status"] = "completed"
        request["updated_at"] = now
        _finish_current_attempt_locked(request, "succeeded", now)
        _persist_state_locked()
    _record_event("ai_response_accepted", provider,
                  "%s:%s" % (role, correlation_id[:24]))
    return True, dict(request)


def fail_workflow_request(provider, request_id, error, retryable=False):
    """Close a request with a bounded diagnostic reason, never raw content."""
    provider = str(provider)
    now = time.time()
    with _LOCK:
        _expire_requests_locked(now)
        request = _REQUESTS.get(str(request_id))
        if request is None:
            return False, "request_not_found"
        if provider not in (request.get("sender"), request.get("recipient")):
            return False, "provider_mismatch"
        if request.get("status") in ("completed", "failed", "expired"):
            return False, "request_already_closed"
        if retryable and request.get("retry_count", 0) < 2:
            mailbox_item = None
            for message in _MESSAGES:
                if message.get("id") == request.get("mailbox_message_id"):
                    mailbox_item = message
                    break
            if mailbox_item is None:
                return False, "mailbox_message_unavailable"
            _finish_current_attempt_locked(request, "retry_scheduled", now, error)
            mailbox_item["status"] = "pending"
            mailbox_item["created_at"] = now
            correlation_id = _uuid.uuid4().hex
            mailbox_item["correlation_id"] = correlation_id
            request["correlation_id"] = correlation_id
            request["retry_count"] = request.get("retry_count", 0) + 1
            request["status"] = "queued"
            request["processing_started_at"] = None
            # Keep the original timeout policy across retry attempts.
            request["deadline"] = now + request.get("timeout_seconds", 180)
            _queue_next_attempt_locked(request, now)
        else:
            request["status"] = "failed"
        request["error"] = str(error)[:160]
        request["updated_at"] = now
        if request.get("status") == "failed":
            _finish_current_attempt_locked(request, "failed", now, error)
        _archive_terminal_request_locked(request, now)
        _persist_state_locked()
    _record_event("ai_request_retry" if request.get("status") == "queued"
                  else "ai_request_failed", provider, str(error)[:120])
    return True, None


def get_workflow_request(request_id):
    """Return a defensive copy of one tracked request."""
    now = time.time()
    with _LOCK:
        _expire_requests_locked(now)
        request = _REQUESTS.get(str(request_id))
        return _copy_workflow_request(request) if request is not None else None


def claim_restart_recovery(request_id):
    """Atomically claim one eligible restart-recovery record."""
    with _LOCK:
        request = _REQUESTS.get(str(request_id))
        if not request or request.get("recovery_action") != "manual_resubmit_required":
            return None
        metadata = request.get("task_metadata", {})
        if metadata.get("task") not in _RECOVERY_TASKS:
            return None
        request["recovery_action"] = "recovery_in_progress"
        request["updated_at"] = time.time()
        _persist_state_locked()
        return _copy_workflow_request(request)


def find_active_workflow(provider, role, task_metadata):
    """Find an active replacement by stable task identity, not prompt contents."""
    safe = _safe_recovery_task_metadata(task_metadata)
    task = safe.get("task")
    identity_keys = {
        "independent_diplomatic_review": (
            "invitation_id", "reviewing_country", "requesting_country"),
        "independent_meeting_review": (
            "meeting_id", "reviewing_country", "requesting_country"),
        "proactive_diplomatic_initiative": (
            "initiating_country", "counterpart", "game_date"),
        "initiative_chat_turn": ("conversation_id",),
        "inbox_message_chat_turn": ("conversation_id",),
        "conflict_proposal_chat_turn": ("conversation_id",),
    }.get(task)
    if not identity_keys or any(key not in safe for key in identity_keys):
        return None
    with _LOCK:
        for request in _REQUESTS.values():
            current = request.get("task_metadata", {})
            if (request.get("recipient") == str(provider)
                    and request.get("recipient_role") == str(role)
                    and request.get("status") in ("queued", "processing")
                    and current.get("task") == task
                    and all(current.get(key) == safe.get(key)
                            for key in identity_keys)):
                return _copy_workflow_request(request)
    return None



def find_workflow_by_identity(provider, role, task_metadata):
    """Find any retained workflow for a stable public-event identity.

    Unlike find_active_workflow, this also returns completed records so a
    replayed game event after restart cannot be queued a second time.
    """
    safe = _safe_recovery_task_metadata(task_metadata)
    if (safe.get("task") != "public_event_reaction"
            or not safe.get("event_id") or not safe.get("target_role")):
        return None
    with _LOCK:
        matches = [
            request for request in _REQUESTS.values()
            if request.get("recipient") == str(provider)
            and request.get("recipient_role") == str(role)
            and request.get("task_metadata", {}).get("task") == "public_event_reaction"
            and request.get("task_metadata", {}).get("event_id") == safe.get("event_id")
            and request.get("task_metadata", {}).get("target_role") == safe.get("target_role")
        ]
        if not matches:
            return None
        matches.sort(key=lambda item: item.get("created_at", 0), reverse=True)
        return _copy_workflow_request(matches[0])


def finish_restart_recovery(request_id, action, replacement_request_id=None):
    """Close a claimed recovery with safe status metadata only."""
    if action not in ("recovered", "recovery_not_applicable", "recovery_failed"):
        return False
    with _LOCK:
        request = _REQUESTS.get(str(request_id))
        if not request or request.get("recovery_action") != "recovery_in_progress":
            return False
        request["recovery_action"] = action
        if replacement_request_id:
            request["replacement_request_id"] = str(replacement_request_id)[:80]
        request["updated_at"] = time.time()
        _persist_state_locked()
        return True


def workflow_snapshot(limit=50):
    """Return recent request metadata, excluding request and response bodies."""
    try:
        count = max(0, min(int(limit), 100))
    except (TypeError, ValueError):
        count = 50
    now = time.time()
    with _LOCK:
        _expire_requests_locked(now)
        items = sorted(_REQUESTS.values(),
                       key=lambda item: item.get("created_at", 0),
                       reverse=True)[:count]
        public = []
        for item in items:
            public.append({
                "request_id": item.get("request_id"),
                "correlation_id": item.get("correlation_id"),
                "sender": item.get("sender"),
                "sender_role": item.get("sender_role"),
                "recipient": item.get("recipient"),
                "recipient_role": item.get("recipient_role"),
                "status": item.get("status"),
                "priority": item.get("priority", _ROLE_PRIORITIES.get(item.get("recipient_role"), 50)),
                "created_at": item.get("created_at"),
                "updated_at": item.get("updated_at"),
                "deadline": item.get("deadline"),
                "error": item.get("error"),
                "recovery_action": item.get("recovery_action"),
                "recovery_reason": item.get("recovery_reason"),
                "task_metadata": dict(item.get("task_metadata", {})),
                "attempt_history": [dict(attempt) for attempt in item.get("attempt_history", [])],
            })
        counts = {}
        for status in ("queued", "processing", "completed", "failed", "expired"):
            counts[status] = sum(
                1 for item in _REQUESTS.values()
                if item.get("status") == status
            )
        active_total = counts["queued"] + counts["processing"]
        providers = {}
        for provider in PROVIDER_ROLES:
            providers[provider] = {
                "queued": sum(
                    1 for item in _REQUESTS.values()
                    if item.get("recipient") == provider
                    and item.get("status") == "queued"
                ),
                "processing": sum(
                    1 for item in _REQUESTS.values()
                    if item.get("recipient") == provider
                    and item.get("status") == "processing"
                ),
                "pending_limit": _PROVIDER_PENDING_LIMIT,
                "inflight_limit": _PROVIDER_INFLIGHT_LIMIT,
            }
        capacity = {
            "active": active_total,
            "global_limit": _REQUEST_LIMIT,
            "providers": providers,
            "rejected_global": _CAPACITY_REJECTIONS["global"],
            "rejected_provider": _CAPACITY_REJECTIONS["provider"],
            "stalled_recoveries": _STALLED_RECOVERIES,
            "processing_lease_seconds": _PROCESSING_LEASE_SECONDS,
        }
    return {"active_requests": active_total, "counts": counts,
            "requests": public, "max_requests": _REQUEST_LIMIT,
            "capacity": capacity, "ttl_seconds": _REQUEST_TTL_SECONDS}


_RECOVERY_TASKS = (
    "independent_diplomatic_review",
    "independent_meeting_review",
    "proactive_diplomatic_initiative",
    "initiative_chat_turn",
    "inbox_message_chat_turn",
    "conflict_proposal_chat_turn", "meeting_chat_turn",
)
_SAFE_METADATA_TASKS = _RECOVERY_TASKS + ("public_event_reaction",)
_RECOVERY_METADATA_KEYS = (
    "task", "invitation_id", "reviewing_country", "requesting_country",
    "initiating_country", "counterpart", "conversation_id", "initiative_id",
    "inbox_message_id", "message_type", "proposal_id", "meeting_id", "responding_country", "in_reply_to_message_id", "game_date",
    "event_id", "target_role",
)


def _safe_recovery_task_metadata(metadata):
    """Persist only bounded identifiers needed to rebuild approved diplomacy tasks."""
    if not isinstance(metadata, dict):
        return {}
    safe = {}
    for key in _RECOVERY_METADATA_KEYS:
        value = metadata.get(key)
        if not isinstance(value, str) or not value or len(value) > 120:
            continue
        if key == "task" and value not in _SAFE_METADATA_TASKS:
            continue
        safe[key] = value
    return safe


def _persistence_request_record(request):
    """Build a strict allowlist record; prompts, responses and raw errors never persist."""
    return {
        "request_id": request.get("request_id"),
        "sender": request.get("sender"),
        "sender_role": request.get("sender_role"),
        "recipient": request.get("recipient"),
        "recipient_role": request.get("recipient_role"),
        "status": request.get("status"),
        "priority": request.get("priority", 50),
        "created_at": request.get("created_at"),
        "updated_at": request.get("updated_at"),
        "deadline": request.get("deadline"),
        "timeout_seconds": request.get("timeout_seconds", 180),
        "retry_count": request.get("retry_count", 0),
        "attempt_history": [
            {
                "attempt": item.get("attempt"),
                "queued_at": item.get("queued_at"),
                "started_at": item.get("started_at"),
                "finished_at": item.get("finished_at"),
                "outcome": item.get("outcome"),
                "error_code": _dead_letter_error_code(item.get("error_code"))
                    if item.get("error_code") else None,
            } for item in request.get("attempt_history", [])[-3:]
        ],
        "error_code": _dead_letter_error_code(request.get("error"))
            if request.get("error") else None,
        "recovery_action": request.get("recovery_action"),
        "recovery_reason": request.get("recovery_reason"),
        "task_metadata": _safe_recovery_task_metadata(
            request.get("task_metadata", {})),
    }


def _persistence_dead_letter_record(item):
    """Return only allowlisted dead-letter metadata."""
    record = {
        "request_id": item.get("request_id"),
        "recipient": item.get("recipient"),
        "role": item.get("role"),
        "status": item.get("status"),
        "created_at": item.get("created_at"),
        "closed_at": item.get("closed_at"),
        "retry_count": item.get("retry_count", 0),
        "priority": item.get("priority", 50),
        "error_code": _dead_letter_error_code(item.get("error_code")),
        "attempt_history": [],
    }
    for attempt in item.get("attempt_history", [])[-3:]:
        record["attempt_history"].append({
            "attempt": attempt.get("attempt"),
            "queued_at": attempt.get("queued_at"),
            "started_at": attempt.get("started_at"),
            "finished_at": attempt.get("finished_at"),
            "outcome": attempt.get("outcome"),
            "error_code": _dead_letter_error_code(attempt.get("error_code"))
                if attempt.get("error_code") else None,
        })
    return record


def _persist_state_locked():
    """Atomically save bounded, non-sensitive workflow metadata while _LOCK is held."""
    if not _PERSISTENCE_STATUS.get("enabled"):
        return False
    payload = {
        "schema_version": _PERSISTENCE_SCHEMA_VERSION,
        "updated_at": time.time(),
        "requests": [
            _persistence_request_record(item)
            for item in sorted(_REQUESTS.values(),
                               key=lambda value: value.get("created_at", 0))[-_REQUEST_LIMIT:]
        ],
        "dead_letters": [
            _persistence_dead_letter_record(item)
            for item in list(_DEAD_LETTERS)[-_DEAD_LETTER_LIMIT:]
        ],
        "stalled_recoveries": int(_STALLED_RECOVERIES),
        "capacity_rejections": {
            "global": int(_CAPACITY_REJECTIONS.get("global", 0)),
            "provider": int(_CAPACITY_REJECTIONS.get("provider", 0)),
        },
    }
    path = _PERSISTENCE_PATH
    directory = os.path.dirname(os.path.abspath(path))
    temp_path = None
    try:
        with _PERSISTENCE_LOCK:
            if not os.path.isdir(directory):
                os.makedirs(directory)
            handle = tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=directory,
                prefix=".ai-workflow-", suffix=".tmp", delete=False
            )
            temp_path = handle.name
            try:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            finally:
                handle.close()
            os.replace(temp_path, path)
            temp_path = None
            _PERSISTENCE_STATUS["last_save"] = time.time()
            _PERSISTENCE_STATUS["last_error"] = None
        return True
    except (IOError, OSError, ValueError, TypeError):
        _PERSISTENCE_STATUS["last_error"] = "write_failed"
        return False
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def configure_persistence(path=None, load=True):
    """Configure a test/runtime path and optionally restore metadata safely."""
    global _PERSISTENCE_PATH, _STALLED_RECOVERIES
    with _LOCK:
        if path is not None:
            _PERSISTENCE_PATH = os.path.abspath(path)
        if not load:
            return persistence_snapshot()
        try:
            with _PERSISTENCE_LOCK:
                with open(_PERSISTENCE_PATH, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            if not isinstance(payload, dict) or payload.get("schema_version") != _PERSISTENCE_SCHEMA_VERSION:
                raise ValueError("unsupported_schema")
            requests = payload.get("requests", [])
            dead_letters = payload.get("dead_letters", [])
            if not isinstance(requests, list) or not isinstance(dead_letters, list):
                raise ValueError("invalid_state")
            _REQUESTS.clear()
            _MESSAGES.clear()
            _DEAD_LETTERS.clear()
            for record in requests[-_REQUEST_LIMIT:]:
                if not isinstance(record, dict) or not record.get("request_id"):
                    continue
                restored = dict(record)
                restored["attempt_history"] = [
                    dict(item) for item in record.get("attempt_history", [])[-3:]
                    if isinstance(item, dict)
                ]
                restored["correlation_id"] = None
                restored["mailbox_message_id"] = None
                restored["processing_started_at"] = None
                restored["response"] = None
                metadata = record.get("task_metadata", {})
                if not isinstance(metadata, dict):
                    metadata = {}
                restored["task_metadata"] = _safe_recovery_task_metadata(metadata)
                restored["error"] = restored.pop("error_code", None)
                if restored.get("status") in ("queued", "processing"):
                    now = time.time()
                    _finish_current_attempt_locked(restored, "failed", now, "server_restarted")
                    restored["status"] = "failed"
                    restored["updated_at"] = now
                    restored["error"] = "server_restarted"
                    # The task payload is intentionally not persisted.
                    # Never enqueue an empty or stale request after restart.
                    restored["recovery_action"] = "manual_resubmit_required"
                    restored["recovery_reason"] = "task_payload_not_persisted"
                    _archive_terminal_request_locked(restored, now)
                _REQUESTS[restored["request_id"]] = restored
            for record in dead_letters[-_DEAD_LETTER_LIMIT:]:
                if isinstance(record, dict) and record.get("request_id"):
                    _DEAD_LETTERS.append(_persistence_dead_letter_record(record))
            _STALLED_RECOVERIES = max(0, int(payload.get("stalled_recoveries", 0)))
            rejection = payload.get("capacity_rejections", {})
            _CAPACITY_REJECTIONS["global"] = max(0, int(rejection.get("global", 0)))
            _CAPACITY_REJECTIONS["provider"] = max(0, int(rejection.get("provider", 0)))
            _PERSISTENCE_STATUS["last_load"] = time.time()
            _PERSISTENCE_STATUS["loaded_requests"] = len(_REQUESTS)
            _PERSISTENCE_STATUS["loaded_dead_letters"] = len(_DEAD_LETTERS)
            _PERSISTENCE_STATUS["last_error"] = None
            # Rewrite once to record requests interrupted by a previous shutdown.
            _persist_state_locked()
        except IOError:
            _PERSISTENCE_STATUS["last_load"] = time.time()
            _PERSISTENCE_STATUS["last_error"] = None
        except (ValueError, TypeError, KeyError, OSError):
            _PERSISTENCE_STATUS["last_load"] = time.time()
            _PERSISTENCE_STATUS["last_error"] = "load_failed"
        return persistence_snapshot()


def persistence_snapshot():
    """Expose only safe persistence health metadata."""
    with _LOCK:
        return dict(_PERSISTENCE_STATUS, path_configured=bool(_PERSISTENCE_PATH))




# Shared, role-filtered game context. Callers must pass already-public,
# summarized data; the manager never receives raw save files or credentials.
_CONTEXT_MAX_BYTES = 65536
_CONTEXT_MAX_AGE_SECONDS = 300
_CONTEXT_REVISION = 0
_CONTEXT_UPDATED_AT = None
_CONTEXT_DATA = {}

_CONTEXT_FIELDS_BY_ROLE = {
    "quality_monitor": (
        "game_clock", "state_integrity_summary", "subsystem_health",
        "recent_system_events",
    ),
    "abstract_conflict_overview": (
        "game_clock", "public_conflict_summary", "broad_region_status",
        "public_events",
    ),
    "diplomacy": (
        "game_clock", "public_country_summaries", "economy_summary",
        "active_diplomatic_topics", "public_events", "upcoming_calendar_events",
    ),
    "world_reactions": (
        "game_clock", "public_country_summaries", "public_events",
        "economy_summary",
    ),
    "news_chat": (
        "game_clock", "public_country_summaries", "public_events",
        "economy_summary", "active_diplomatic_topics", "upcoming_calendar_events",
    ),
    "player_chat": (
        "game_clock", "public_country_summaries", "economy_summary",
        "active_diplomatic_topics", "public_events", "upcoming_calendar_events",
    ),
}

configure_persistence()

_CONTEXT_ALLOWED_FIELDS = set(
    field for fields in _CONTEXT_FIELDS_BY_ROLE.values() for field in fields
)


def _json_safe_copy(value, depth=0):
    """Copy bounded JSON values and reject non-JSON objects or deep structures."""
    if depth > 6:
        raise ValueError("context_too_deep")
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > 4000:
            raise ValueError("context_string_too_long")
        return value
    if isinstance(value, list):
        if len(value) > 100:
            raise ValueError("context_list_too_long")
        return [_json_safe_copy(item, depth + 1) for item in value]
    if isinstance(value, dict):
        if len(value) > 50:
            raise ValueError("context_object_too_large")
        result = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 80:
                raise ValueError("invalid_context_key")
            result[key] = _json_safe_copy(item, depth + 1)
        return result
    raise ValueError("context_not_json_serializable")


def update_shared_context(snapshot, source="game_engine"):
    """Replace the sanitized public context snapshot and increment its revision.

    Only an allowlist of top-level public summary fields is accepted. Secret
    diplomacy notes, credentials, raw save data and executable instructions
    are intentionally outside this interface.
    """
    global _CONTEXT_REVISION, _CONTEXT_UPDATED_AT, _CONTEXT_DATA
    if not isinstance(snapshot, dict):
        return False, "context_must_be_object"
    unknown = set(snapshot.keys()).difference(_CONTEXT_ALLOWED_FIELDS)
    if unknown:
        return False, "unknown_context_fields:" + ",".join(
            sorted(str(key) for key in unknown)
        )
    try:
        clean = _json_safe_copy(snapshot)
        import json
        encoded = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        return False, str(exc)[:120]
    if len(encoded.encode("utf-8")) > _CONTEXT_MAX_BYTES:
        return False, "context_too_large"
    now = time.time()
    with _LOCK:
        _CONTEXT_REVISION += 1
        _CONTEXT_UPDATED_AT = now
        _CONTEXT_DATA = clean
        revision = _CONTEXT_REVISION
    _record_event("shared_context_updated", detail=str(source)[:80])
    return True, {"revision": revision, "updated_at": now,
                  "field_count": len(clean)}


def provider_context(provider, role=None):
    """Return only fields explicitly approved for the requested provider role."""
    provider = str(provider)
    if provider not in PROVIDER_ROLES:
        return None
    if role is None:
        roles = PROVIDER_ROLES[provider]
        if len(roles) != 1:
            return {"error": "role_required", "available_roles": list(roles)}
        role = roles[0]
    role = str(role)
    if role not in PROVIDER_ROLES[provider]:
        return None
    now = time.time()
    with _LOCK:
        revision = _CONTEXT_REVISION
        updated_at = _CONTEXT_UPDATED_AT
        age = max(0, now - updated_at) if updated_at is not None else None
        fields = _CONTEXT_FIELDS_BY_ROLE.get(role, ())
        data = _json_safe_copy(dict(
            (key, _CONTEXT_DATA[key]) for key in fields
            if key in _CONTEXT_DATA
        ))
    stale = age is None or age > _CONTEXT_MAX_AGE_SECONDS
    return {
        "provider": provider,
        "role": role,
        "revision": revision,
        "updated_at": updated_at,
        "age_seconds": age,
        "stale": stale,
        "context": data,
    }


def shared_context_snapshot():
    """Return context metadata only, without exposing the stored game summaries."""
    now = time.time()
    with _LOCK:
        updated_at = _CONTEXT_UPDATED_AT
        return {
            "revision": _CONTEXT_REVISION,
            "updated_at": updated_at,
            "age_seconds": max(0, now - updated_at) if updated_at else None,
            "stale": updated_at is None or now - updated_at > _CONTEXT_MAX_AGE_SECONDS,
            "available_fields": sorted(_CONTEXT_DATA.keys()),
            "max_bytes": _CONTEXT_MAX_BYTES,
            "max_age_seconds": _CONTEXT_MAX_AGE_SECONDS,
        }
