# -*- coding: utf-8 -*-
"""Staged, game-scoped AI response intake. No provider calls or state mutation."""
from __future__ import unicode_literals

import copy
import threading
import time
import uuid

import ai_manager
import ai_scope_guard

_LOCK = threading.RLock()
_STAGE_LIMIT = 200
_STAGE_TTL_SECONDS = 1800
_STAGED = {}
_STAGE_ORDER = []
_DELIVERY_QUEUES = {
    "game_chat": [],
    "diplomacy_ui": [],
    "world_news": [],
    "quality_dashboard": [],
    "conflict_overview": [],
}
_CONSUMER_BY_ROLE = {
    "player_chat": "game_chat",
    "diplomacy": "diplomacy_ui",
    "world_reactions": "world_news",
    "news_chat": "world_news",
    "quality_monitor": "quality_dashboard",
    "abstract_conflict_overview": "conflict_overview",
}


def create_player_request(recipient, recipient_role, player_message,
                          game_context, timeout_seconds=180):
    """Gate a player's live-chat message before it enters the AI workflow.

    This public player-chat path is deliberately bound to DeepSeek's dedicated
    player_chat role; other provider roles are reached only through internal
    workflow creation by their owning subsystem.
    """
    if str(recipient) != "deepseek" or str(recipient_role) != "player_chat":
        return False, "player_chat_role_required"
    allowed, reason = ai_scope_guard.check_player_message(
        player_message, game_context)
    if not allowed:
        ai_manager.record_event("ai_chat_scope_rejected", detail=reason)
        return False, reason
    # The caller must supply context assembled server-side from the trusted
    # engine adapter. Prompt builder applies a second role-specific allowlist
    # and keeps the player's text separate from fixed system instructions.
    import ai_prompt_builder
    prompt_ok, prompt = ai_prompt_builder.build_prompt(
        "deepseek", "player_chat", player_message, game_context)
    if not prompt_ok:
        ai_manager.record_event("ai_prompt_build_rejected", detail=prompt)
        return False, prompt
    payload = {
        "scope": "game_only",
        "prompt": prompt,
    }
    return ai_manager.create_workflow_request(
        "game_engine", "game_runtime", recipient, recipient_role, payload,
        timeout_seconds=timeout_seconds)


def _prune_staged_locked(now):
    expired = []
    for request_id, item in list(_STAGED.items()):
        if now - item.get("staged_at", 0) > _STAGE_TTL_SECONDS:
            expired.append(request_id)
    for request_id in expired:
        _STAGED.pop(request_id, None)
        try:
            _STAGE_ORDER.remove(request_id)
        except ValueError:
            pass
    while len(_STAGE_ORDER) > _STAGE_LIMIT:
        oldest = _STAGE_ORDER.pop(0)
        _STAGED.pop(oldest, None)


def receive_provider_response(provider, role, request_id, correlation_id,
                              payload):
    """Validate identity, lifecycle and role schema, then stage a safe copy."""
    request = ai_manager.get_workflow_request(request_id)
    if request is None:
        return False, "request_not_found"
    if request.get("request_id") != str(request_id):
        return False, "request_id_mismatch"
    if request.get("correlation_id") != str(correlation_id):
        return False, "correlation_id_mismatch"
    if request.get("recipient") != str(provider):
        return False, "provider_mismatch"
    if request.get("recipient_role") != str(role):
        return False, "role_mismatch"
    if request.get("status") not in ("queued", "processing"):
        return False, "request_not_pending"
    if time.time() > request.get("deadline", 0):
        return False, "request_expired"

    valid, reason = ai_manager.validate_role_payload(provider, role, payload)
    if not valid:
        ai_manager.fail_workflow_request(provider, request_id,
                                          "invalid_response:" + str(reason))
        return False, reason

    # The workflow manager rechecks request identity, deadline, status and role.
    accepted, result = ai_manager.submit_workflow_response(
        provider, role, correlation_id, copy.deepcopy(payload))
    if not accepted:
        return False, result

    now = time.time()
    staged = {
        "stage_id": uuid.uuid4().hex,
        "request_id": str(request_id),
        "provider": str(provider),
        "role": str(role),
        "status": "staged",
        "consumer": _CONSUMER_BY_ROLE.get(str(role)),
        "delivery_status": "queued",
        "staged_at": now,
        "content": copy.deepcopy(payload),
        "informational_only": True,
        "may_mutate_game_state": False,
    }
    with _LOCK:
        _prune_staged_locked(now)
        if request_id in _STAGED:
            return False, "duplicate_staged_response"
        _STAGED[str(request_id)] = staged
        _STAGE_ORDER.append(str(request_id))
        consumer = staged.get("consumer")
        if consumer in _DELIVERY_QUEUES:
            queue = _DELIVERY_QUEUES[consumer]
            queue.append(str(request_id))
            if len(queue) > _STAGE_LIMIT:
                queue.pop(0)
        _prune_staged_locked(now)
    ai_manager.record_event("ai_response_staged", provider=provider,
                            detail=str(role))
    return True, copy.deepcopy(staged)


def get_staged_response(request_id):
    """Return a defensive copy of a staged informational response."""
    now = time.time()
    with _LOCK:
        _prune_staged_locked(now)
        item = _STAGED.get(str(request_id))
        return copy.deepcopy(item) if item is not None else None


def review_staged_response(request_id, decision):
    """Mark a staged response reviewed/rejected; never applies it to game state."""
    if decision not in ("reviewed", "rejected"):
        return False, "invalid_decision"
    now = time.time()
    with _LOCK:
        _prune_staged_locked(now)
        item = _STAGED.get(str(request_id))
        if item is None:
            return False, "staged_response_not_found"
        if item.get("status") != "staged":
            return False, "invalid_status_transition"
        item["status"] = decision
        item["reviewed_at"] = now
    return True, copy.deepcopy(item)


def staged_snapshot():
    now = time.time()
    with _LOCK:
        _prune_staged_locked(now)
        counts = {"staged": 0, "reviewed": 0, "rejected": 0}
        for item in _STAGED.values():
            status = item.get("status")
            if status in counts:
                counts[status] += 1
        return {
            "count": len(_STAGED),
            "max_items": _STAGE_LIMIT,
            "ttl_seconds": _STAGE_TTL_SECONDS,
            "counts": counts,
            "state_mutation_enabled": False,
        }



def poll_consumer(consumer, limit=10):
    """Deliver staged outputs only to the subsystem assigned to their role."""
    consumer = str(consumer)
    if consumer not in _DELIVERY_QUEUES:
        return []
    try:
        count = max(1, min(int(limit), 30))
    except (TypeError, ValueError):
        count = 10
    now = time.time()
    delivered = []
    with _LOCK:
        _prune_staged_locked(now)
        queue = _DELIVERY_QUEUES[consumer]
        while queue and len(delivered) < count:
            request_id = queue.pop(0)
            item = _STAGED.get(request_id)
            if item is None or item.get("consumer") != consumer:
                continue
            if item.get("delivery_status") != "queued":
                continue
            item["delivery_status"] = "delivered"
            item["delivered_at"] = now
            delivered.append(copy.deepcopy(item))
    if delivered:
        ai_manager.record_event("ai_response_delivered", detail=consumer)
    return delivered


def delivery_snapshot():
    """Return queue counts only; never expose response bodies."""
    with _LOCK:
        return {
            consumer: {
                "queued": sum(
                    1 for request_id in queue
                    if request_id in _STAGED
                    and _STAGED[request_id].get("delivery_status") == "queued"
                )
            }
            for consumer, queue in _DELIVERY_QUEUES.items()
        }
