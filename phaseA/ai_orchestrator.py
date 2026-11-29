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

_LOCK = threading.RLock()
_STOP = threading.Event()
_THREAD = None
_LAST_ATTEMPT = {}
_SCHEDULED_DAY = {}
_RETRY_SECONDS = 30.0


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
                state, engine, limit=20)
        except Exception:
            ai_manager.record_event("ai_orchestrator_event_dispatch_failed",
                                    provider="deepseek")
            public_events = {"queued": 0, "rejected": 0, "items": [],
                             "error": "dispatch_failed"}

    return {
        "ok": True,
        "game_date": day,
        "daily_workflows": scheduled,
        "public_events": {
            "queued": int(public_events.get("queued", 0)),
            "rejected": int(public_events.get("rejected", 0)),
        },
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
