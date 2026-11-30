# -*- coding: utf-8 -*-
"""Staged, game-scoped AI response intake. No provider calls or state mutation."""
from __future__ import unicode_literals

import copy
import json
import threading
import time
import uuid

import ai_manager
import ai_participation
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


def _trusted_public_context(state, engine):
    """Build context only from the server's loaded game state and engine."""
    if not isinstance(state, dict) or engine is None:
        return False, "trusted_game_state_required"
    import ai_context_adapter
    context = ai_context_adapter.build_public_context(state, engine)
    if not isinstance(context, dict) or not context:
        return False, "trusted_context_unavailable"
    return True, context


def create_trusted_player_request(player_message, state, engine,
                                  timeout_seconds=180):
    """Create player chat using context derived only from trusted server state."""
    if not isinstance(state, dict):
        return False, "trusted_game_state_required"
    player_country = state.get("player")
    if not isinstance(player_country, str) or not player_country:
        return False, "player_country_unavailable"
    context_ok, public_context = _trusted_public_context(state, engine)
    if not context_ok:
        return False, public_context
    scope_context = dict(public_context)
    scope_context["game_active"] = True
    scope_context["player_country"] = player_country
    return create_player_request(
        "deepseek", "player_chat", player_message, scope_context,
        timeout_seconds=timeout_seconds)


def create_internal_request(provider, role, state, engine, task_input=None,
                            timeout_seconds=180):
    """Create a non-player workflow with server-derived context and role prompt.

    This function is for trusted game subsystems only. It intentionally has no
    parameter for caller-supplied game_context and cannot create player_chat.
    """
    provider = str(provider)
    role = str(role)
    if role == "player_chat":
        return False, "player_chat_requires_player_gateway"
    assigned = ai_manager.provider_roles().get(provider, ())
    if role not in assigned:
        return False, "provider_role_not_assigned"
    context_ok, public_context = _trusted_public_context(state, engine)
    if not context_ok:
        return False, public_context
    # Independent country reviews must not receive the aggregate diplomacy
    # context (which contains summaries of every country and active topics).
    # Their task payload already contains the requesting country and the
    # reviewer's own bounded context, so keep the shared context empty.
    if isinstance(task_input, str):
        try:
            import json
            isolated_task = json.loads(task_input)
        except (TypeError, ValueError):
            isolated_task = None
        if (isinstance(isolated_task, dict)
                and isolated_task.get("task") in ("independent_diplomatic_review", "independent_agreement_review", "independent_meeting_review", "meeting_chat_turn")):
            public_context = {}
    import ai_prompt_builder
    prompt_ok, prompt = ai_prompt_builder.build_prompt(
        provider, role, task_input, public_context)
    if not prompt_ok:
        ai_manager.record_event("ai_prompt_build_rejected", detail=prompt)
        return False, prompt
    payload = {"scope": "game_only", "prompt": prompt}
    task_metadata = {}
    if isinstance(task_input, str):
        try:
            import json
            decoded_task = json.loads(task_input)
            if isinstance(decoded_task, dict):
                task_metadata = {
                    key: decoded_task.get(key)
                    for key in ("task", "initiating_country", "counterpart",
                                "invitation_id", "reviewing_country",
                                "requesting_country", "conversation_id", "initiative_id",
                                "inbox_message_id", "message_type", "proposal_id", "meeting_id", "game_date",
                                "event_id", "target_role", "responding_country", "in_reply_to_message_id")
                    if key in decoded_task
                }
        except (TypeError, ValueError):
            task_metadata = {}
    return ai_manager.create_workflow_request(
        "game_engine", "game_runtime", provider, role, payload,
        timeout_seconds=timeout_seconds, task_metadata=task_metadata)


def recover_pending_diplomatic_workflows(state, engine, limit=20):
    """Rebuild eligible diplomatic tasks from the latest trusted game save."""
    if not isinstance(state, dict) or engine is None:
        return {"recovered": 0, "skipped": 0, "failed": 0,
                "state_updated": False, "items": []}
    try:
        count = max(1, min(int(limit), 30))
    except (TypeError, ValueError):
        count = 20
    supported = (
        "independent_diplomatic_review",
        "independent_agreement_review",
        "independent_meeting_review",
        "proactive_diplomatic_initiative",
        "initiative_chat_turn",
        "inbox_message_chat_turn",
        "conflict_proposal_chat_turn",
        "meeting_chat_turn",
    )
    snapshot = ai_manager.workflow_snapshot(limit=100)
    result = {"recovered": 0, "skipped": 0, "failed": 0,
              "state_updated": False, "items": []}
    for item in snapshot.get("requests", []):
        metadata = item.get("task_metadata", {})
        task_kind = metadata.get("task")
        if (item.get("recovery_action") != "manual_resubmit_required"
                or item.get("recipient") != "deepseek"
                or item.get("recipient_role") != "diplomacy"
                or task_kind not in supported):
            continue
        if result["recovered"] + result["skipped"] + result["failed"] >= count:
            break
        original_id = item.get("request_id")
        claimed = ai_manager.claim_restart_recovery(original_id)
        if not claimed:
            continue
        try:
            task = None
            conversation_id = None
            if task_kind == "independent_meeting_review":
                meeting_id = metadata.get("meeting_id")
                reviewer = metadata.get("reviewing_country")
                sessions = [record for record in state.get("conversation_sessions", [])
                            if isinstance(record, dict) and record.get("id") == meeting_id]
                if (len(sessions) != 1 or sessions[0].get("meeting_status") != "pending_ai_acceptance"
                        or reviewer not in (sessions[0].get("participants") or [])
                        or reviewer in (sessions[0].get("meeting_party_decisions") or {})):
                    raise ValueError("meeting_review_no_longer_pending")
                task = ai_participation.build_meeting_review_task(state, sessions[0], reviewer)
            elif task_kind == "independent_agreement_review":
                proposal_id = metadata.get("proposal_id")
                proposal = next((
                    record for record in state.get("agreement_proposals", [])
                    if isinstance(record, dict) and record.get("id") == proposal_id
                ), None)
                reviewer = metadata.get("reviewing_country")
                if (proposal is None or proposal.get("status") != "pending"
                        or reviewer not in (proposal.get("parties") or [])
                        or metadata.get("requesting_country") != proposal.get("initiator")
                        or reviewer in proposal.get("accepted_by", [])
                        or reviewer in proposal.get("rejected_by", [])):
                    raise ValueError("agreement_review_no_longer_pending")
                task = ai_participation.build_agreement_review_task(
                    state, proposal_id, reviewer)
            elif task_kind == "independent_diplomatic_review":
                proposal_id = metadata.get("invitation_id")
                proposal = next((
                    record for record in state.get("conflict_participation_proposals", [])
                    if isinstance(record, dict) and record.get("id") == proposal_id
                ), None)
                if (proposal is None or proposal.get("status") != "pending"
                        or proposal.get("recipient") != metadata.get("reviewing_country")
                        or proposal.get("initiator") != metadata.get("requesting_country")
                        or proposal.get("recipient") == state.get("player")):
                    raise ValueError("review_no_longer_pending")
                task = ai_participation.build_independent_review_task(state, proposal)

            elif task_kind == "meeting_chat_turn":
                task = ai_participation.build_meeting_chat_recovery_task(
                    state, metadata.get("meeting_id"),
                    metadata.get("responding_country"),
                    metadata.get("in_reply_to_message_id"))
            elif task_kind == "proactive_diplomatic_initiative":
                country = metadata.get("initiating_country")
                current_day = str(state.get("game_date") or "")
                if (not country or metadata.get("game_date") != current_day
                        or any(isinstance(offer, dict)
                               and offer.get("initiator") == country
                               and offer.get("created_date") == current_day
                               for offer in state.get("ai_diplomatic_initiatives", []))):
                    raise ValueError("initiative_review_no_longer_current")
                task = ai_participation.build_proactive_diplomacy_task(
                    state, country)

            else:
                conversation_id = metadata.get("conversation_id")
                task = ai_participation.build_chat_recovery_task(
                    state, conversation_id, original_id)

            if not isinstance(task, dict) or task.get("task") != task_kind:
                raise ValueError("reconstructed_task_mismatch")

            active = ai_manager.find_active_workflow(
                "deepseek", "diplomacy", metadata)
            if active is not None:
                replacement_id = active.get("request_id")
            else:
                ok, replacement = create_internal_request(
                    "deepseek", "diplomacy", state, engine,
                    task_input=json.dumps(task, ensure_ascii=False,
                                          separators=(",", ":")),
                    timeout_seconds=180)
                if not ok:
                    ai_manager.finish_restart_recovery(
                        original_id, "recovery_failed")
                    result["failed"] += 1
                    continue
                replacement_id = replacement.get("request_id")

            if conversation_id:
                ai_participation.replace_chat_pending_request(
                    state, conversation_id, original_id, replacement_id)
                result["state_updated"] = True
            ai_manager.finish_restart_recovery(
                original_id, "recovered", replacement_id)
            result["recovered"] += 1
            result["items"].append({
                "original_request_id": original_id,
                "replacement_request_id": replacement_id,
                "task": task_kind,
            })
        except (ValueError, TypeError, KeyError):
            ai_manager.finish_restart_recovery(
                original_id, "recovery_not_applicable")
            result["skipped"] += 1
    return result


def recover_pending_diplomatic_reviews(state, engine, limit=20):
    """Backward-compatible name for the expanded diplomacy recovery flow."""
    return recover_pending_diplomatic_workflows(state, engine, limit=limit)



def dispatch_pending_public_events(state, engine, limit=20):
    """Convert queued civilian event metadata into role-specific AI workflows."""
    import json
    import ai_event_dispatcher

    try:
        count = max(1, min(int(limit), 30))
    except (TypeError, ValueError):
        count = 20

    result = {"queued": 0, "rejected": 0, "duplicates": 0, "items": []}
    for role in ("diplomacy", "world_reactions", "news_chat"):
        pending = ai_event_dispatcher.pending_events("deepseek", role, count)
        for item in pending:
            event_data = item.get("event")
            if not isinstance(event_data, dict):
                ai_event_dispatcher.acknowledge_event(
                    "deepseek", role, item.get("dispatch_id"), "rejected")
                result["rejected"] += 1
                continue
            event_id = event_data.get("event_id")
            if not isinstance(event_id, str) or not event_id:
                ai_event_dispatcher.acknowledge_event(
                    "deepseek", role, item.get("dispatch_id"), "rejected")
                result["rejected"] += 1
                continue
            identity = {
                "task": "public_event_reaction",
                "event_id": event_id,
                "target_role": role,
            }
            existing = ai_manager.find_workflow_by_identity(
                "deepseek", role, identity)
            if existing is not None and existing.get("status") in (
                    "queued", "processing", "completed"):
                acknowledged = ai_event_dispatcher.acknowledge_event(
                    "deepseek", role, item.get("dispatch_id"), "processed")
                result.setdefault("duplicates", 0)
                result["duplicates"] += 1
                result["items"].append({
                    "dispatch_id": item.get("dispatch_id"),
                    "role": role,
                    "request_id": existing.get("request_id"),
                    "acknowledged": bool(acknowledged),
                    "duplicate": True,
                })
                continue

            task_input = json.dumps(
                dict(identity, public_event_metadata=event_data),
                ensure_ascii=False, separators=(",", ":"))
            ok, request = create_internal_request(
                "deepseek", role, state, engine, task_input=task_input)
            if not ok:
                ai_event_dispatcher.acknowledge_event(
                    "deepseek", role, item.get("dispatch_id"), "rejected")
                result["rejected"] += 1
                ai_manager.record_event(
                    "ai_event_workflow_rejected", detail=str(request))
                continue
            acknowledged = ai_event_dispatcher.acknowledge_event(
                "deepseek", role, item.get("dispatch_id"), "processed")
            result["queued"] += 1
            result["items"].append({
                "dispatch_id": item.get("dispatch_id"),
                "role": role,
                "request_id": request.get("request_id"),
                "acknowledged": bool(acknowledged),
            })
    return result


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



def has_pending_meeting_review_response(meeting_id, reviewing_country):
    """Return whether an undelivered staged response already exists for this party."""
    now = time.time()
    with _LOCK:
        _prune_staged_locked(now)
        for item in _STAGED.values():
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if (item.get("provider") == "deepseek"
                    and item.get("role") == "diplomacy"
                    and item.get("consumer") == "diplomacy_ui"
                    and item.get("status") == "staged"
                    and item.get("delivery_status") == "queued"
                    and isinstance(content, dict)
                    and content.get("meeting_id") == meeting_id
                    and content.get("reviewing_country") == reviewing_country):
                return True
    return False


def pending_diplomacy_participation_responses(limit=10):
    """Read-only peek at queued DeepSeek diplomacy participation proposals."""
    try:
        count = max(1, min(int(limit), 30))
    except (TypeError, ValueError):
        count = 10
    now = time.time()
    result = []
    with _LOCK:
        _prune_staged_locked(now)
        for request_id in list(_STAGE_ORDER):
            item = _STAGED.get(request_id)
            if not isinstance(item, dict):
                continue
            if (item.get("provider") != "deepseek"
                    or item.get("role") != "diplomacy"
                    or item.get("consumer") != "diplomacy_ui"
                    or item.get("status") != "staged"
                    or item.get("delivery_status") != "queued"):
                continue
            content = item.get("content")
            if (not isinstance(content, dict)
                    or (content.get("support_category")
                        != "direct_conflict_participation"
                        and not content.get("initiating_country")
                        and not content.get("proposal_id")
                        and not content.get("meeting_id"))):
                continue
            result.append(copy.deepcopy(item))
            if len(result) >= count:
                break
    return result


def mark_staged_response_delivered(request_id, consumer):
    """Mark one previously peeked response delivered after durable handling."""
    now = time.time()
    with _LOCK:
        _prune_staged_locked(now)
        item = _STAGED.get(str(request_id))
        if item is None:
            return False, "staged_response_not_found"
        if item.get("consumer") != str(consumer):
            return False, "consumer_mismatch"
        if item.get("delivery_status") != "queued":
            return False, "response_not_queued"
        item["delivery_status"] = "delivered"
        item["delivered_at"] = now
        return True, copy.deepcopy(item)
