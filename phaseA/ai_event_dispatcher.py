# -*- coding: utf-8 -*-
"""Safe, bounded routing of public civilian game events to AI role inboxes.

This module queues metadata only. It does not call providers, execute actions,
or mutate game state. Military/operational categories are intentionally absent.
"""
import threading
import time
from collections import deque

_LOCK = threading.RLock()
_LIMIT = 300
_SEEN_LIMIT = 2000
_TTL_SECONDS = 24 * 60 * 60
_QUEUE = deque(maxlen=_LIMIT)
_SEEN = {}
_SEQUENCE = 0

# Only public, non-operational event categories are routed.
_ROUTE_BY_CATEGORY = {
    "diplomacy": ("diplomacy", "world_reactions", "news_chat"),
    "trade": ("diplomacy", "world_reactions", "news_chat"),
    "economic": ("world_reactions", "news_chat"),
    "political": ("world_reactions", "news_chat"),
    "social": ("world_reactions", "news_chat"),
    "technology": ("news_chat",),
}


def _clean_text(value, maximum=80):
    if not isinstance(value, str):
        return ""
    return value.strip()[:maximum]


def _expire_locked(now):
    cutoff = now - _TTL_SECONDS
    while _QUEUE and _QUEUE[0].get("created_at", 0) < cutoff:
        _QUEUE.popleft()
    expired = [key for key, stamp in _SEEN.items() if stamp < cutoff]
    for key in expired:
        _SEEN.pop(key, None)


def dispatch_state_events(state):
    """Queue newly observed safe events once per role; return routing counts."""
    global _SEQUENCE
    if not isinstance(state, dict):
        return {"accepted": 0, "duplicates": 0, "ignored": 0}
    events = state.get("game_events")
    if not isinstance(events, list):
        return {"accepted": 0, "duplicates": 0, "ignored": 0}
    # Reuse the same fail-closed visibility rules as the public AI context.
    # This prevents private/secret events (including session-linked events)
    # from entering role queues even when their category is normally routable.
    import ai_context_adapter
    accepted = duplicates = ignored = 0
    now = time.time()
    with _LOCK:
        _expire_locked(now)
        for event in events[-100:]:
            if not isinstance(event, dict):
                ignored += 1
                continue
            if not ai_context_adapter._is_public_linked_record(state, event):
                ignored += 1
                continue
            category = event.get("category")
            roles = _ROUTE_BY_CATEGORY.get(category)
            event_id = _clean_text(event.get("id"), 40)
            if not roles or not event_id:
                ignored += 1
                continue
            metadata = {
                "event_id": event_id,
                "category": category,
                "country": _clean_text(event.get("country"), 80),
                "date": _clean_text(event.get("date"), 20),
                "status": _clean_text(event.get("status"), 24),
                "severity": max(1, min(5, int(event.get("severity", 1)
                                              if isinstance(event.get("severity", 1), int)
                                              else 1))),
            }
            for role in roles:
                key = event_id + "|" + role
                if key in _SEEN:
                    duplicates += 1
                    continue
                if len(_QUEUE) >= _LIMIT:
                    dropped = _QUEUE.popleft()
                    _SEEN.pop(dropped.get("dedupe_key"), None)
                _SEEN[key] = now
                while len(_SEEN) > _SEEN_LIMIT:
                    oldest_key = next(iter(_SEEN))
                    _SEEN.pop(oldest_key, None)
                _SEQUENCE += 1
                _QUEUE.append({
                    "dedupe_key": key,
                    "dispatch_id": "EVT-%08d" % _SEQUENCE,
                    "provider": "deepseek",
                    "role": role,
                    "event": dict(metadata),
                    "status": "pending",
                    "created_at": now,
                })
                accepted += 1
        return {"accepted": accepted, "duplicates": duplicates,
                "ignored": ignored}


def pending_events(provider, role, limit=20):
    """Return defensive copies of pending events for an assigned provider role."""
    if provider != "deepseek" or role not in (
            "diplomacy", "world_reactions", "news_chat"):
        return []
    try:
        count = max(1, min(int(limit), 50))
    except (TypeError, ValueError):
        count = 20
    now = time.time()
    with _LOCK:
        _expire_locked(now)
        return [dict(item, event=dict(item["event"])) for item in _QUEUE
                if item.get("provider") == provider and item.get("role") == role
                and item.get("status") == "pending"][:count]


def acknowledge_event(provider, role, dispatch_id, status="processed"):
    """Acknowledge only a matching role's own queued event."""
    if provider != "deepseek" or role not in (
            "diplomacy", "world_reactions", "news_chat"):
        return False
    if status not in ("processed", "rejected"):
        return False
    with _LOCK:
        for item in _QUEUE:
            if (item.get("dispatch_id") == str(dispatch_id)
                    and item.get("provider") == provider
                    and item.get("role") == role
                    and item.get("status") == "pending"):
                item["status"] = status
                return True
    return False


def dispatcher_snapshot():
    """Expose counters only; never include event payloads."""
    with _LOCK:
        return {
            "queued": sum(1 for item in _QUEUE if item.get("status") == "pending"),
            "processed": sum(1 for item in _QUEUE if item.get("status") == "processed"),
            "rejected": sum(1 for item in _QUEUE if item.get("status") == "rejected"),
            "capacity": _LIMIT,
            "ttl_seconds": _TTL_SECONDS,
        }
