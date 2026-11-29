# -*- coding: utf-8 -*-
"""Central scheduler for safe, informational AI workflows.

The orchestrator schedules at most one OpenAI quality review and one Gemini
abstract status overview per in-game day. It also forwards queued public,
civilian events to DeepSeek. Provider workers remain independent and are
started separately by ai_provider_adapters. No output can mutate game state.
Python 3.8 compatible; standard library only.
"""
from __future__ import unicode_literals

import threading
import time

import ai_manager
import ai_provider_adapters
import ai_response_gateway
import ai_participation

_LOCK = threading.RLock()
_STOP = threading.Event()
_THREAD = None
_LAST_ATTEMPT = {}
_SCHEDULED_DAY = {}
_RETRY_SECONDS = 30.0
_PROACTIVE_DAY = None
_PROACTIVE_CURSOR = 0
_PROACTIVE_PER_DAY = 3
_PROACTIVE_PENDING = []
_PROACTIVE_RETRY_AFTER = {}
_PROACTIVE_RETRY_SECONDS = 30.0


def _game_day(state):
    if not isinstance(state, dict):
        return None
    value = state.get("game_date")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:20]


def _schedule_daily_role(provider, role, state, engine, day, now):
    config = ai_provider_adapters.provider_configuration(provider)
    if not config or not config.get("configured"):
        return None

    key = (provider, role)
    with _LOCK:
        if _SCHEDULED_DAY.get(key) == day:
            return None
        last_attempt = _LAST_ATTEMPT.get(key, 0.0)
        if now - last_attempt < _RETRY_SECONDS:
            return None
        _LAST_ATTEMPT[key] = now

    ok, result = ai_response_gateway.create_internal_request(
        provider, role, state, engine,
        task_input="Scheduled informational review for in-game date " + day,
        timeout_seconds=180,
    )
    if ok:
        with _LOCK:
            _SCHEDULED_DAY[key] = day
        return {
            "provider": provider,
            "role": role,
            "request_id": result.get("request_id"),
            "status": "queued",
        }

    ai_manager.record_event(
        "ai_orchestrator_schedule_rejected",
        provider=provider,
        detail=role + ":" + str(result)[:100],
    )
    return {
        "provider": provider,
        "role": role,
        "status": "not_queued",
        "reason": str(result)[:100],
    }


def _schedule_proactive_diplomacy(state, engine, day):
    """Queue and retry a rotating batch of independent country initiatives.

    Temporary failures remain in the same day's pending batch and are retried
    after a short delay. Countries leave the batch only when queued, already
    active, or an offer for that country/date already exists in the save.
    """
    global _PROACTIVE_DAY, _PROACTIVE_CURSOR, _PROACTIVE_PENDING
    config = ai_provider_adapters.provider_configuration("deepseek")
    if not config or not config.get("configured"):
        return {"queued": 0, "countries": [], "pending": 0}
    world = state.get("world")
    player = state.get("player")
    if not isinstance(world, dict) or player not in world:
        return {"queued": 0, "countries": [], "pending": 0}
    countries = sorted(name for name in world
                       if isinstance(name, str) and name != player)
    if not countries:
        return {"queued": 0, "countries": [], "pending": 0}

    now = time.time()
    with _LOCK:
        if _PROACTIVE_DAY != day:
            # Derive the daily rotation from the game date rather than
            # process memory. After a server restart on the same in-game day,
            # the exact same batch is reconstructed and unfinished countries
            # remain eligible for retry.
            start_index = sum(ord(char) for char in day) % len(countries)
            selected = countries[start_index:start_index + _PROACTIVE_PER_DAY]
            if len(selected) < _PROACTIVE_PER_DAY:
                selected += countries[:_PROACTIVE_PER_DAY - len(selected)]
            _PROACTIVE_PENDING = list(dict.fromkeys(selected))
            _PROACTIVE_CURSOR = (
                start_index + len(_PROACTIVE_PENDING)) % len(countries)
            _PROACTIVE_DAY = day
            _PROACTIVE_RETRY_AFTER.clear()
        pending = list(_PROACTIVE_PENDING)

    import json
    queued = []
    completed = []
    for country in pending:
        with _LOCK:
            if _PROACTIVE_RETRY_AFTER.get(country, 0.0) > now:
                continue
        try:
            already_offered = any(
                isinstance(offer, dict)
                and offer.get("initiator") == country
                and offer.get("created_date") == day
                for offer in state.get("ai_diplomatic_initiatives", [])
            )
            if already_offered:
                completed.append(country)
                continue
            task = ai_participation.build_proactive_diplomacy_task(
                state, country)
            active = ai_manager.find_active_workflow(
                "deepseek", "diplomacy", task)
            if active is not None:
                completed.append(country)
                continue
            ok, result = ai_response_gateway.create_internal_request(
                "deepseek", "diplomacy", state, engine,
                task_input=json.dumps(task, ensure_ascii=False,
                                      separators=(",", ":")),
                timeout_seconds=180)
            if ok:
                queued.append(country)
                completed.append(country)
            else:
                ai_manager.record_event(
                    "ai_proactive_diplomacy_rejected",
                    provider="deepseek",
                    detail=country + ":" + str(result)[:80])
                with _LOCK:
                    _PROACTIVE_RETRY_AFTER[country] = (
                        now + _PROACTIVE_RETRY_SECONDS)
        except Exception:
            ai_manager.record_event(
                "ai_proactive_diplomacy_error",
                provider="deepseek", detail=country[:80])
            with _LOCK:
                _PROACTIVE_RETRY_AFTER[country] = (
                    now + _PROACTIVE_RETRY_SECONDS)

    if completed:
        with _LOCK:
            _PROACTIVE_PENDING = [
                country for country in _PROACTIVE_PENDING
                if country not in completed
            ]
            for country in completed:
                _PROACTIVE_RETRY_AFTER.pop(country, None)
    with _LOCK:
        remaining = len(_PROACTIVE_PENDING)
    return {"queued": len(queued), "countries": queued, "pending": remaining}



def _schedule_pending_meeting_reviews(state, engine):
    """Queue one isolated AI review for each undecided AI meeting participant."""
    if not state.get("live_ai_active"):
        return {"queued": 0, "meetings": [], "reason": "live_ai_inactive"}
    config = ai_provider_adapters.provider_configuration("deepseek")
    if not config or not config.get("configured"):
        return {"queued": 0, "meetings": [], "reason": "provider_unconfigured"}
    player = state.get("player")
    queued = []
    for session in state.get("conversation_sessions", []):
        if not isinstance(session, dict) or session.get("meeting_status") != "pending_ai_acceptance":
            continue
        meeting_id = session.get("id")
        participants = session.get("participants") or []
        decisions = session.get("meeting_party_decisions") or {}
        for country in participants:
            if country == player or country in decisions:
                continue
            try:
                task = ai_participation.build_meeting_review_task(state, session, country)
                if ai_response_gateway.has_pending_meeting_review_response(
                        meeting_id, country):
                    continue
                active = ai_manager.find_workflow_by_identity("deepseek", "diplomacy", task)
                if active is not None:
                    continue
                import json
                ok, result = ai_response_gateway.create_internal_request(
                    "deepseek", "diplomacy", state, engine,
                    task_input=json.dumps(task, ensure_ascii=False, separators=(",", ":")),
                    timeout_seconds=180)
                if ok:
                    queued.append({"meeting_id": meeting_id, "country": country,
                                   "request_id": result.get("request_id")})
                else:
                    ai_manager.record_event(
                        "ai_meeting_review_rejected", provider="deepseek",
                        detail=str(meeting_id)[:50] + ":" + str(country)[:50])
            except (ValueError, TypeError, KeyError):
                ai_manager.record_event(
                    "ai_meeting_review_skipped", provider="deepseek",
                    detail=str(meeting_id)[:50] + ":" + str(country)[:50])
    return {"queued": len(queued), "meetings": queued}



def _schedule_due_meeting_chat_turns(state, engine):
    """Queue one independent reply for each AI participant after a player message."""
    if not state.get("live_ai_active"):
        return {"queued": 0, "reason": "live_ai_inactive", "items": []}
    config = ai_provider_adapters.provider_configuration("deepseek")
    if not config or not config.get("configured"):
        return {"queued": 0, "reason": "provider_unconfigured", "items": []}
    import json
    player = state.get("player")
    queued = []
    for session in state.get("conversation_sessions", []):
        if not isinstance(session, dict) or session.get("meeting_status") != "due" or not session.get("chat_enabled"):
            continue
        messages = session.get("messages") or []
        if not messages or not isinstance(messages[-1], dict) or messages[-1].get("sender_country") != player:
            continue
        message_id = messages[-1].get("id")
        for country in session.get("participants") or []:
            if country == player:
                continue
            task = ai_participation.build_meeting_chat_task(state, session, country)
            if ai_manager.find_active_workflow("deepseek", "diplomacy", task):
                continue
            ok, result = ai_response_gateway.create_internal_request(
                "deepseek", "diplomacy", state, engine,
                task_input=json.dumps(task, ensure_ascii=False, separators=(",", ":")),
                timeout_seconds=180)
            if ok:
                queued.append({"meeting_id": session.get("id"), "country": country,
                               "message_id": message_id, "request_id": result.get("request_id")})
    return {"queued": len(queued), "items": queued}



def run_once(state_loader, engine):
    """Run one scheduling pass; safe to call repeatedly and from tests."""
    try:
        state = state_loader()
    except Exception:
        ai_manager.record_event("ai_orchestrator_state_load_failed")
        return {"ok": False, "reason": "state_load_failed",
                "daily_workflows": [], "public_events": {}}

    day = _game_day(state)
    if day is None or engine is None:
        return {"ok": False, "reason": "active_game_state_required",
                "daily_workflows": [], "public_events": {}}

    now = time.time()
    scheduled = []
    for provider, role in (
            ("openai", "quality_monitor"),
            ("gemini", "abstract_conflict_overview")):
        item = _schedule_daily_role(
            provider, role, state, engine, day, now)
        if item is not None:
            scheduled.append(item)

    public_events = {"queued": 0, "rejected": 0, "items": []}
    deepseek_config = ai_provider_adapters.provider_configuration("deepseek")
    if deepseek_config and deepseek_config.get("configured"):
        try:
            public_events = ai_response_gateway.dispatch_pending_public_events(
                state, engine, limit=1)
        except Exception:
            ai_manager.record_event("ai_orchestrator_event_dispatch_failed",
                                    provider="deepseek")
            public_events = {"queued": 0, "rejected": 0, "items": [],
                             "error": "dispatch_failed"}

    meeting_reviews = _schedule_pending_meeting_reviews(state, engine)
    meeting_chat = _schedule_due_meeting_chat_turns(state, engine)

    proactive = {"queued": 0, "countries": []}
    try:
        proactive = _schedule_proactive_diplomacy(state, engine, day)
    except Exception:
        ai_manager.record_event("ai_proactive_diplomacy_scheduler_failed",
                                provider="deepseek")

    return {
        "ok": True,
        "game_date": day,
        "daily_workflows": scheduled,
        "public_events": {
            "queued": int(public_events.get("queued", 0)),
            "rejected": int(public_events.get("rejected", 0)),
        },
        "proactive_diplomacy": proactive,
        "meeting_reviews": meeting_reviews,
        "meeting_chat": meeting_chat,
    }


def _worker(state_loader, engine, poll_interval):
    while not _STOP.is_set():
        try:
            run_once(state_loader, engine)
        except Exception:
            ai_manager.record_event("ai_orchestrator_worker_error")
        _STOP.wait(poll_interval)


def start(state_loader, engine, poll_interval=2.0):
    """Start one idempotent coordinator thread; does not start provider calls itself."""
    global _THREAD
    if not callable(state_loader) or engine is None:
        return False
    try:
        interval = max(1.0, min(float(poll_interval), 30.0))
    except (TypeError, ValueError):
        interval = 2.0
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return False
        _STOP.clear()
        _THREAD = threading.Thread(
            target=_worker,
            args=(state_loader, engine, interval),
            name="ai-orchestrator",
        )
        _THREAD.daemon = True
        _THREAD.start()
        return True


def stop(timeout=2.0):
    """Stop only the coordinator thread; provider workers have their own lifecycle."""
    _STOP.set()
    thread = _THREAD
    if thread is not None and thread.is_alive():
        thread.join(max(0.0, float(timeout)))
    return thread is None or not thread.is_alive()


def status():
    thread = _THREAD
    return {
        "running": bool(thread is not None and thread.is_alive()),
        "poll_interval_seconds": "1..30",
        "scheduled_daily_roles": len(_SCHEDULED_DAY),
    }
