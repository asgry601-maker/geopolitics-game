# -*- coding: utf-8 -*-
"""Offline tests for the central AI workflow scheduler."""
from __future__ import unicode_literals

import copy
import os
import unittest
from unittest import mock

import ai_orchestrator


class DummyEngine(object):
    REGIONS = ["West", "East"]
    INCOME_K = 0.15

    @staticmethod
    def get_rel(state, left, right):
        return 0


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.old_env = dict(os.environ)
        os.environ["OPENAI_API_KEY"] = "test-openai-key"
        os.environ["OPENAI_MODEL"] = "gpt-6.2-astra"
        os.environ["GEMINI_API_KEY"] = "test-gemini-key"
        os.environ["GEMINI_MODEL"] = "gemini-3.8-flash"
        os.environ["DEEPSEEK_API_KEY"] = "test-deepseek-key"
        os.environ["DEEPSEEK_MODEL"] = "deepseek-flash"

    def tearDown(self):
        for key in ("OPENAI_API_KEY", "OPENAI_MODEL", "GEMINI_API_KEY",
                    "GEMINI_MODEL", "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"):
            os.environ.pop(key, None)
        os.environ.update(self.old_env)

    def test_daily_roles_are_scheduled_once_and_state_is_unchanged(self):
        state = {
            "player": "Iran",
            "game_date": "2099-12-31",
            "world": {
                "Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                "France": {"eco": 120, "stab": 80, "money": 60, "region": "West"},
            },
            "at_war": [],
            "game_events": [],
        }
        before = copy.deepcopy(state)

        first = ai_orchestrator.run_once(lambda: state, DummyEngine())
        self.assertTrue(first["ok"])
        self.assertEqual(
            set((item["provider"], item["role"])
                for item in first["daily_workflows"]),
            set((("openai", "quality_monitor"),
                 ("gemini", "abstract_conflict_overview"))))

        second = ai_orchestrator.run_once(lambda: state, DummyEngine())
        self.assertTrue(second["ok"])
        self.assertEqual(second["daily_workflows"], [])
        self.assertEqual(state, before)

    def test_missing_game_state_does_not_schedule(self):
        result = ai_orchestrator.run_once(lambda: None, DummyEngine())
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "active_game_state_required")

    def test_proactive_batch_is_reconstructed_after_process_restart(self):
        state = {
            "player": "Iran",
            "game_date": "2099-12-29",
            "world": {
                "Iran": {}, "France": {}, "Japan": {}, "Brazil": {},
                "Canada": {}, "Egypt": {},
            },
            "ai_diplomatic_initiatives": [],
        }
        ai_orchestrator._PROACTIVE_DAY = None
        ai_orchestrator._PROACTIVE_CURSOR = 0
        ai_orchestrator._PROACTIVE_PENDING = []
        ai_orchestrator._PROACTIVE_RETRY_AFTER = {}
        batches = []

        def create_request(provider, role, game_state, engine,
                           task_input=None, timeout_seconds=180):
            import json
            batches.append(json.loads(task_input)["initiating_country"])
            return False, "temporary_queue_error"

        with mock.patch.object(
                ai_orchestrator.ai_response_gateway,
                "create_internal_request", side_effect=create_request):
            ai_orchestrator._schedule_proactive_diplomacy(
                state, DummyEngine(), state["game_date"])
            first_batch = list(batches)

            # Simulate a fresh process: all scheduler globals are reset.
            ai_orchestrator._PROACTIVE_DAY = None
            ai_orchestrator._PROACTIVE_CURSOR = 0
            ai_orchestrator._PROACTIVE_PENDING = []
            ai_orchestrator._PROACTIVE_RETRY_AFTER = {}
            batches[:] = []
            ai_orchestrator._schedule_proactive_diplomacy(
                state, DummyEngine(), state["game_date"])
            restarted_batch = list(batches)

        self.assertEqual(len(first_batch), 3)
        self.assertEqual(restarted_batch, first_batch)


    def test_proactive_diplomacy_retries_transient_failure_same_day(self):
        state = {
            "player": "Iran",
            "game_date": "2099-12-30",
            "world": {
                "Iran": {}, "France": {}, "Japan": {}, "Brazil": {},
            },
            "ai_diplomatic_initiatives": [],
        }
        ai_orchestrator._PROACTIVE_DAY = None
        ai_orchestrator._PROACTIVE_CURSOR = 0
        ai_orchestrator._PROACTIVE_PENDING = []
        ai_orchestrator._PROACTIVE_RETRY_AFTER = {}
        calls = []

        def create_request(provider, role, game_state, engine,
                           task_input=None, timeout_seconds=180):
            calls.append(task_input)
            if len(calls) == 1:
                return False, "temporary_queue_error"
            return True, {"request_id": "test-request"}

        with mock.patch.object(
                ai_orchestrator.ai_response_gateway,
                "create_internal_request", side_effect=create_request):
            first = ai_orchestrator._schedule_proactive_diplomacy(
                state, DummyEngine(), state["game_date"])
            self.assertEqual(first["queued"], 2)
            self.assertEqual(first["pending"], 1)

            # Simulate the retry delay expiring without waiting in real time.
            ai_orchestrator._PROACTIVE_RETRY_AFTER = {}
            second = ai_orchestrator._schedule_proactive_diplomacy(
                state, DummyEngine(), state["game_date"])
            self.assertEqual(second["queued"], 1)
            self.assertEqual(second["pending"], 0)

        self.assertEqual(len(calls), 4)


    def test_pending_meeting_queues_one_independent_review_per_ai_party(self):
        state = {
            "player": "Iran",
            "game_date": "2099-12-31",
            "live_ai_active": True,
            "world": {
                "Iran": {}, "France": {"region": "West", "eco": 90, "stab": 70},
                "Japan": {"region": "East", "eco": 120, "stab": 80},
            },
            "conversation_sessions": [{
                "id": "CONV-TEST-1",
                "participants": ["Iran", "France", "Japan"],
                "meeting_status": "pending_ai_acceptance",
                "meeting_party_decisions": {"Iran": {"decision": "accept"}},
                "topic": "Trade talks", "meeting_date": "2100-01-10",
                "negotiation_type": "trade", "visibility_mode": "confidential",
            }],
        }
        queued = []
        def create_request(provider, role, game_state, engine,
                           task_input=None, timeout_seconds=180):
            import json
            queued.append(json.loads(task_input))
            return True, {"request_id": "meeting-" + queued[-1]["reviewing_country"]}
        with mock.patch.object(
                ai_orchestrator.ai_provider_adapters, "provider_configuration",
                return_value={"configured": True}), mock.patch.object(
                ai_orchestrator.ai_response_gateway, "create_internal_request",
                side_effect=create_request):
            result = ai_orchestrator._schedule_pending_meeting_reviews(
                state, DummyEngine())
        self.assertEqual(result["queued"], 2)
        self.assertEqual(
            {item["reviewing_country"] for item in queued}, {"France", "Japan"})
        self.assertTrue(all(item["task"] == "independent_meeting_review"
                            for item in queued))

    def test_pending_meeting_reviews_wait_until_live_ai_is_enabled(self):
        state = {
            "player": "Iran", "live_ai_active": False,
            "conversation_sessions": [{
                "id": "CONV-TEST-2", "participants": ["Iran", "France"],
                "meeting_status": "pending_ai_acceptance",
                "meeting_party_decisions": {"Iran": {"decision": "accept"}},
            }],
        }
        with mock.patch.object(
                ai_orchestrator.ai_provider_adapters, "provider_configuration",
                return_value={"configured": True}), mock.patch.object(
                ai_orchestrator.ai_response_gateway, "create_internal_request") as create:
            result = ai_orchestrator._schedule_pending_meeting_reviews(
                state, DummyEngine())
        self.assertEqual(result["queued"], 0)
        self.assertEqual(result["reason"], "live_ai_inactive")
        create.assert_not_called()


    def test_due_meeting_chat_does_not_queue_duplicate_active_turns(self):
        state = {
            "player": "Iran", "game_date": "2099-12-31",
            "live_ai_active": True,
            "world": {"Iran": {}, "France": {}, "Japan": {}},
            "conversation_sessions": [{
                "id": "CONV-CHAT-IDEMPOTENT",
                "participants": ["Iran", "France", "Japan"],
                "meeting_status": "due", "chat_enabled": True,
                "visibility_mode": "confidential",
                "messages": [{
                    "id": "PLAYER-MSG-1", "sender_country": "Iran",
                    "body": "Discuss a peaceful economic agreement.", "sequence": 1,
                }],
            }],
        }
        queued = []
        active = set()

        def create_request(provider, role, game_state, engine,
                           task_input=None, timeout_seconds=180):
            import json
            task = json.loads(task_input)
            queued.append(task["responding_country"])
            active.add(task["responding_country"])
            return True, {"request_id": "idempotent-" + task["responding_country"]}

        def find_active(provider, role, task):
            return task["responding_country"] in active

        with mock.patch.object(
                ai_orchestrator.ai_provider_adapters, "provider_configuration",
                return_value={"configured": True}), mock.patch.object(
                ai_orchestrator.ai_manager, "find_active_workflow",
                side_effect=find_active), mock.patch.object(
                ai_orchestrator.ai_response_gateway, "create_internal_request",
                side_effect=create_request):
            first = ai_orchestrator._schedule_due_meeting_chat_turns(
                state, DummyEngine())
            second = ai_orchestrator._schedule_due_meeting_chat_turns(
                state, DummyEngine())

        self.assertEqual(first["queued"], 2)
        self.assertEqual(second["queued"], 0)
        self.assertEqual(set(queued), {"France", "Japan"})
        self.assertEqual(len(queued), 2)


    def test_due_meeting_chat_queues_one_reply_per_ai_participant(self):
        state = {
            "player": "Iran", "game_date": "2099-12-31",
            "live_ai_active": True,
            "world": {"Iran": {}, "France": {}, "Japan": {}},
            "conversation_sessions": [{
                "id": "CONV-CHAT-2",
                "participants": ["Iran", "France", "Japan"],
                "meeting_status": "due", "chat_enabled": True,
                "visibility_mode": "confidential", "topic": "Trade talks",
                "messages": [{
                    "id": "CONV-CHAT-2-M0001", "sender_country": "Iran",
                    "body": "Can we discuss civilian trade?", "sequence": 1,
                }],
            }],
        }
        queued = []
        def create_request(provider, role, game_state, engine,
                           task_input=None, timeout_seconds=180):
            import json
            queued.append(json.loads(task_input))
            return True, {"request_id": "chat-" + queued[-1]["responding_country"]}
        with mock.patch.object(
                ai_orchestrator.ai_provider_adapters, "provider_configuration",
                return_value={"configured": True}), mock.patch.object(
                ai_orchestrator.ai_manager, "find_workflow_by_identity",
                return_value=None), mock.patch.object(
                ai_orchestrator.ai_response_gateway, "create_internal_request",
                side_effect=create_request):
            result = ai_orchestrator._schedule_due_meeting_chat_turns(
                state, DummyEngine())
        self.assertEqual(result["queued"], 2)
        self.assertEqual(
            {item["responding_country"] for item in queued}, {"France", "Japan"})
        self.assertTrue(all(item["task"] == "meeting_chat_turn" for item in queued))
        self.assertTrue(all(item["visibility_mode"] == "confidential" for item in queued))


if __name__ == "__main__":
    unittest.main()
