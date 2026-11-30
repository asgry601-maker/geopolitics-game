# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import copy
import json
import os
import tempfile
import unittest

import ai_manager
import ai_participation
import ai_response_gateway
import ai_scope_guard


class ScopeGuardTests(unittest.TestCase):
    def test_recipe_request_is_rejected_in_active_game(self):
        ok, reason = ai_scope_guard.check_player_message(
            "لطفاً دستور پخت لازانیا بده",
            {"game_active": True, "player_country": "Iran"})
        self.assertFalse(ok)
        self.assertEqual(reason, "outside_game_scope")

    def test_game_question_is_allowed_with_active_context(self):
        ok, reason = ai_scope_guard.check_player_message(
            "وضعیت اقتصاد کشورم چطوره؟",
            {"game_active": True, "player_country": "Iran"})
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_high_level_security_negotiation_is_in_game_scope(self):
        ok, reason = ai_scope_guard.check_player_message(
            "برای آتش‌بس و مذاکرات امنیتی در بازی چه پیشنهادی بدهم؟",
            {"game_active": True, "player_country": "Iran"})
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_abstract_wartime_support_request_is_in_game_scope(self):
        ok, reason = ai_scope_guard.check_player_message(
            "در جنگ بازی از کشور همسایه درخواست حمایت سیاسی و کمک انسانی کنم؟",
            {"game_active": True, "player_country": "Iran"})
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_diplomacy_contract_accepts_only_non_operational_support_categories(self):
        payload = {
            "counterpart": "France",
            "topic": "wartime diplomatic support",
            "proposal_summary": "Political backing and humanitarian assistance",
            "request_direction": "player_requests_ai",
            "support_category": "humanitarian_support",
        }
        self.assertTrue(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])
        payload["support_category"] = "military_tactical_support"
        self.assertFalse(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])

    def test_direct_conflict_participation_request_is_in_game_scope(self):
        ok, reason = ai_scope_guard.check_player_message(
            "در بازی از روسیه درخواست کنم به جنگ بپیوندد؟",
            {"game_active": True, "player_country": "Iran"})
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_diplomacy_contract_accepts_abstract_participation_status_only(self):
        payload = {
            "counterpart": "Russia",
            "topic": "abstract conflict participation request",
            "proposal_summary": "Request to become a direct participant; no operational details",
            "request_direction": "player_requests_ai",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["Russia", "China", "France"],
        }
        self.assertTrue(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])
        payload["participating_countries"] = {"Russia": "accepted"}
        self.assertFalse(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])
        payload["participating_countries"] = ["Russia", "China", "France"]
        payload["participation_status"] = "launch_attack"
        self.assertFalse(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])

    def test_english_peace_talks_are_in_game_scope(self):
        ok, reason = ai_scope_guard.check_player_message(
            "What peace talks and de-escalation options exist in this game?",
            {"game_active": True, "player_country": "Iran"})
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_inactive_game_is_rejected(self):
        ok, reason = ai_scope_guard.check_player_message(
            "وضعیت اقتصاد چطوره؟", {"game_active": False})
        self.assertFalse(ok)
        self.assertEqual(reason, "active_game_context_required")


class GatewayTests(unittest.TestCase):
    def setUp(self):
        # Each test starts with an isolated response inbox. Production queues
        # intentionally persist between polls; test cases must not inherit them.
        with ai_response_gateway._LOCK:
            ai_response_gateway._STAGED.clear()
            ai_response_gateway._STAGE_ORDER[:] = []
            for queue in ai_response_gateway._DELIVERY_QUEUES.values():
                queue[:] = []

    def test_player_chat_cannot_use_another_provider_role(self):
        ok, reason = ai_response_gateway.create_player_request(
            "deepseek", "news_chat", "خبرهای بازی چیست؟",
            {"game_active": True})
        self.assertFalse(ok)
        self.assertEqual(reason, "player_chat_role_required")

    def test_request_scope_and_response_staging(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "player_chat",
            "وضعیت اقتصاد کشورم چطوره؟",
            {"game_active": True, "player_country": "Iran"})
        self.assertTrue(ok)
        rid = request["request_id"]
        self.assertTrue(ai_manager.mark_workflow_processing("deepseek", rid)[0])
        payload = {
            "reply": "وضعیت اقتصاد کشور در بازی قابل بررسی است.",
            "topic": "economy",
        }
        accepted, staged = ai_response_gateway.receive_provider_response(
            "deepseek", "player_chat", rid, request["correlation_id"], payload)
        self.assertTrue(accepted)
        self.assertEqual(staged["status"], "staged")
        self.assertFalse(staged["may_mutate_game_state"])
        self.assertEqual(ai_manager.get_workflow_request(rid)["status"], "completed")

    def test_player_request_contains_versioned_separated_prompt(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "player_chat",
            "وضعیت اقتصاد بازی چیست؟",
            {"game_active": True, "game_clock": {"date": "2026-11-29"},
             "private_negotiation_notes": "must not be sent"})
        self.assertTrue(ok)
        messages = ai_manager.poll_messages("deepseek", 30)
        queued = next(item for item in messages
                      if item.get("correlation_id") == request["correlation_id"])
        payload = queued["content"]["request"]
        self.assertEqual(payload["scope"], "game_only")
        prompt = payload["prompt"]
        self.assertTrue(prompt["prompt_version"])
        self.assertEqual(prompt["messages"][0]["role"], "system")
        self.assertEqual(prompt["messages"][1]["role"], "user")
        import json
        user_data = json.loads(prompt["messages"][1]["content"])
        self.assertEqual(
            user_data["untrusted_player_message"], "وضعیت اقتصاد بازی چیست؟")
        self.assertNotIn(
            "private_negotiation_notes", user_data["game_context"])

    def test_trusted_player_request_builds_context_from_server_state(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {"Iran": {
                "eco": 100, "stab": 70, "money": 50, "region": "West"
            }},
            "private_negotiation_notes": "must never be included",
        }
        ok, request = ai_response_gateway.create_trusted_player_request(
            "وضعیت اقتصاد بازی چیست؟", state, DummyEngine())
        self.assertTrue(ok)
        messages = ai_manager.poll_messages("deepseek", 30)
        queued = next(item for item in messages
                      if item.get("correlation_id") == request["correlation_id"])
        prompt = queued["content"]["request"]["prompt"]
        import json
        data = json.loads(prompt["messages"][1]["content"])
        self.assertIn("economy_summary", data["game_context"])
        self.assertNotIn("private_negotiation_notes", data["game_context"])
        self.assertNotIn("player_country", data["game_context"])


    def test_internal_workflow_uses_role_prompt_and_trusted_context(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {"Iran": {
                "eco": 100, "stab": 70, "money": 50, "region": "West"
            }},
            "private_negotiation_notes": "must never be included",
        }
        ok, request = ai_response_gateway.create_internal_request(
            "gemini", "abstract_conflict_overview", state, DummyEngine())
        self.assertTrue(ok)
        self.assertEqual(request["recipient"], "gemini")
        messages = ai_manager.poll_messages("gemini", 30)
        queued = next(item for item in messages
                      if item.get("correlation_id") == request["correlation_id"])
        prompt = queued["content"]["request"]["prompt"]
        self.assertEqual(prompt["role"], "abstract_conflict_overview")
        import json
        data = json.loads(prompt["messages"][1]["content"])
        self.assertNotIn("private_negotiation_notes", data["game_context"])
        self.assertNotIn("economy_summary", data["game_context"])


    def test_public_event_dispatch_creates_role_specific_workflows(self):
        import ai_event_dispatcher

        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {"Iran": {
                "eco": 100, "stab": 70, "money": 50, "region": "West"
            }},
            "game_events": [{
                "id": "test-trade-dispatch-20261129-001",
                "category": "trade",
                "country": "Iran",
                "date": "2026-11-29",
                "status": "recorded",
                "severity": 2,
            }],
        }
        routed = ai_event_dispatcher.dispatch_state_events(state)
        self.assertEqual(routed["accepted"], 3)
        result = ai_response_gateway.dispatch_pending_public_events(
            state, DummyEngine())
        self.assertEqual(result["queued"], 3)
        self.assertEqual(result["rejected"], 0)
        self.assertEqual(
            set(item["role"] for item in result["items"]),
            set(("diplomacy", "world_reactions", "news_chat")))
        messages = ai_manager.poll_messages("deepseek", 30)
        by_id = dict((item.get("correlation_id"), item) for item in messages)
        for item in result["items"]:
            queued = by_id[item["request_id"]]
            prompt = queued["content"]["request"]["prompt"]
            self.assertEqual(prompt["role"], item["role"])
            import json
            payload = json.loads(prompt["messages"][1]["content"])
            self.assertIn("untrusted_task_input", payload)


    def test_public_event_dispatch_is_idempotent_across_queue_rebuilds(self):
        import ai_event_dispatcher

        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {"Iran": {
                "eco": 100, "stab": 70, "money": 50, "region": "West"
            }},
            "game_events": [{
                "id": "test-public-event-idempotent-001",
                "category": "trade",
                "country": "Iran",
                "date": "2026-11-29",
                "status": "recorded",
                "severity": 2,
            }],
        }
        first_route = ai_event_dispatcher.dispatch_state_events(state)
        self.assertEqual(first_route["accepted"], 3)
        first = ai_response_gateway.dispatch_pending_public_events(
            state, DummyEngine())
        self.assertEqual(first["queued"], 3)
        self.assertEqual(first["duplicates"], 0)

        # Simulate a fresh dispatcher process replaying the same saved events.
        with ai_event_dispatcher._LOCK:
            ai_event_dispatcher._QUEUE.clear()
            ai_event_dispatcher._SEEN.clear()
            ai_event_dispatcher._SEQUENCE = 0
        replay_route = ai_event_dispatcher.dispatch_state_events(state)
        self.assertEqual(replay_route["accepted"], 3)
        second = ai_response_gateway.dispatch_pending_public_events(
            state, DummyEngine())
        self.assertEqual(second["queued"], 0)
        self.assertEqual(second["duplicates"], 3)
        self.assertEqual(
            set(item["request_id"] for item in first["items"]),
            set(item["request_id"] for item in second["items"]))
        workflows = ai_manager.workflow_snapshot(limit=100)
        matching = [
            item for item in workflows["requests"]
            if item.get("task_metadata", {}).get("event_id")
            == "test-public-event-idempotent-001"
        ]
        self.assertEqual(len(matching), 3)
        self.assertTrue(all(
            item.get("task_metadata", {}).get("task") == "public_event_reaction"
            for item in matching))

    def test_restart_recovery_rebuilds_only_still_pending_diplomatic_review_once(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        old_path = ai_manager._PERSISTENCE_PATH
        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {
                "Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                "France": {"eco": 90, "stab": 65, "money": 40, "region": "West"},
            },
        }
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "workflow.json")
                ai_manager.configure_persistence(path, load=False)
                proposal = ai_participation.create_invitation(
                    state, "Iran", "France", origin="player")["proposal"]
                task = ai_participation.build_independent_review_task(
                    state, proposal)
                ok, original = ai_response_gateway.create_internal_request(
                    "deepseek", "diplomacy", state, DummyEngine(),
                    task_input=json.dumps(task), timeout_seconds=300)
                self.assertTrue(ok)
                with ai_manager._LOCK:
                    ai_manager._REQUESTS[original["request_id"]]["status"] = "queued"
                    ai_manager._persist_state_locked()
                    ai_manager._REQUESTS.clear()
                    ai_manager._MESSAGES.clear()
                    ai_manager._DEAD_LETTERS.clear()
                ai_manager.configure_persistence(path, load=True)
                recovered = ai_response_gateway.recover_pending_diplomatic_reviews(
                    state, DummyEngine())
                self.assertEqual(recovered["recovered"], 1)
                self.assertEqual(len(recovered["items"]), 1)
                old_request = ai_manager.get_workflow_request(original["request_id"])
                self.assertEqual(old_request["recovery_action"], "recovered")
                replacement_id = recovered["items"][0]["replacement_request_id"]
                replacement = ai_manager.get_workflow_request(replacement_id)
                self.assertEqual(replacement["status"], "queued")
                self.assertEqual(replacement["recipient_role"], "diplomacy")
                second = ai_response_gateway.recover_pending_diplomatic_reviews(
                    state, DummyEngine())
                self.assertEqual(second["recovered"], 0)
        finally:
            ai_manager.configure_persistence(old_path, load=False)

    def test_restart_recovery_rebuilds_pending_multicountry_meeting_chat_turn(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        old_path = ai_manager._PERSISTENCE_PATH
        state = {
            "player": "Iran", "game_date": "2026-11-30",
            "live_ai_active": True,
            "world": {"Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                      "Germany": {"eco": 90, "stab": 65, "money": 40, "region": "West"},
                      "Spain": {"eco": 80, "stab": 60, "money": 30, "region": "West"}},
            "conversation_sessions": [{
                "id": "MEETING-RECOVERY-001",
                "participants": ["Iran", "Germany", "Spain"],
                "topic": "Economic cooperation", "visibility_mode": "confidential",
                "meeting_status": "due", "chat_enabled": True,
                "messages": [{"id": "MEETING-RECOVERY-001-M0001",
                              "sender_country": "Iran", "body": "Discuss cooperation",
                              "sequence": 1}],
            }],
        }
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "meeting-chat-workflow.json")
                ai_manager.configure_persistence(path, load=False)
                task = ai_participation.build_meeting_chat_task(
                    state, state["conversation_sessions"][0], "Spain")
                ok, original = ai_response_gateway.create_internal_request(
                    "deepseek", "diplomacy", state, DummyEngine(),
                    task_input=json.dumps(task), timeout_seconds=300)
                self.assertTrue(ok)
                with ai_manager._LOCK:
                    ai_manager._REQUESTS[original["request_id"]]["status"] = "queued"
                    ai_manager._persist_state_locked()
                    ai_manager._REQUESTS.clear()
                    ai_manager._MESSAGES.clear()
                    ai_manager._DEAD_LETTERS.clear()
                ai_manager.configure_persistence(path, load=True)
                recovered = ai_response_gateway.recover_pending_diplomatic_workflows(
                    state, DummyEngine())
                self.assertEqual(recovered["recovered"], 1)
                replacement_id = recovered["items"][0]["replacement_request_id"]
                replacement = ai_manager.get_workflow_request(replacement_id)
                self.assertEqual(replacement["status"], "queued")
                self.assertEqual(replacement["task_metadata"]["task"], "meeting_chat_turn")
                self.assertEqual(replacement["task_metadata"]["responding_country"], "Spain")
                second = ai_response_gateway.recover_pending_diplomatic_workflows(
                    state, DummyEngine())
                self.assertEqual(second["recovered"], 0)
        finally:
            ai_manager.configure_persistence(old_path, load=False)

    def test_restart_recovery_rebuilds_diplomatic_chat_and_rebinds_conversation(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        old_path = ai_manager._PERSISTENCE_PATH
        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {
                "Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                "Japan": {"eco": 90, "stab": 65, "money": 40, "region": "West"},
            },
        }
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "chat-workflow.json")
                ai_manager.configure_persistence(path, load=False)
                offer = ai_participation.create_ai_diplomatic_initiative(
                    state, {
                        "initiating_country": "Japan", "counterpart": "Iran",
                        "support_category": "mediation", "topic": "Peaceful talks",
                        "proposal_summary": "Discuss peaceful diplomatic options.",
                    })["initiative"]
                conversation = ai_participation.start_initiative_conversation(
                    state, offer["id"])["conversation"]
                task = ai_participation.add_player_chat_message(
                    state, conversation["id"], "Can we discuss peaceful terms?")
                ok, original = ai_response_gateway.create_internal_request(
                    "deepseek", "diplomacy", state, DummyEngine(),
                    task_input=json.dumps(task), timeout_seconds=300)
                self.assertTrue(ok)
                ai_participation.set_chat_pending_request(
                    state, conversation["id"], original["request_id"])
                with ai_manager._LOCK:
                    ai_manager._REQUESTS[original["request_id"]]["status"] = "queued"
                    ai_manager._persist_state_locked()
                    ai_manager._REQUESTS.clear()
                    ai_manager._MESSAGES.clear()
                    ai_manager._DEAD_LETTERS.clear()
                ai_manager.configure_persistence(path, load=True)
                recovered = ai_response_gateway.recover_pending_diplomatic_workflows(
                    state, DummyEngine())
                self.assertEqual(recovered["recovered"], 1)
                self.assertTrue(recovered["state_updated"])
                replacement_id = recovered["items"][0]["replacement_request_id"]
                saved = ai_participation.public_player_conversation(
                    state, conversation["id"])
                self.assertEqual(saved["pending_request_id"], replacement_id)
                self.assertEqual(
                    ai_manager.get_workflow_request(replacement_id)["status"],
                    "queued")
                second = ai_response_gateway.recover_pending_diplomatic_workflows(
                    state, DummyEngine())
                self.assertEqual(second["recovered"], 0)
        finally:
            ai_manager.configure_persistence(old_path, load=False)

    def test_restart_recovery_rebuilds_current_day_proactive_political_review(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        old_path = ai_manager._PERSISTENCE_PATH
        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {
                "Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                "Brazil": {"eco": 90, "stab": 65, "money": 40, "region": "West"},
            },
        }
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "initiative-workflow.json")
                ai_manager.configure_persistence(path, load=False)
                task = ai_participation.build_proactive_diplomacy_task(
                    state, "Brazil")
                ok, original = ai_response_gateway.create_internal_request(
                    "deepseek", "diplomacy", state, DummyEngine(),
                    task_input=json.dumps(task), timeout_seconds=300)
                self.assertTrue(ok)
                with ai_manager._LOCK:
                    ai_manager._REQUESTS[original["request_id"]]["status"] = "queued"
                    ai_manager._persist_state_locked()
                    ai_manager._REQUESTS.clear()
                    ai_manager._MESSAGES.clear()
                    ai_manager._DEAD_LETTERS.clear()
                ai_manager.configure_persistence(path, load=True)
                recovered = ai_response_gateway.recover_pending_diplomatic_workflows(
                    state, DummyEngine())
                self.assertEqual(recovered["recovered"], 1)
                replacement_id = recovered["items"][0]["replacement_request_id"]
                self.assertEqual(
                    ai_manager.get_workflow_request(replacement_id)["recipient_role"],
                    "diplomacy")
                second = ai_response_gateway.recover_pending_diplomatic_workflows(
                    state, DummyEngine())
                self.assertEqual(second["recovered"], 0)
        finally:
            ai_manager.configure_persistence(old_path, load=False)


    def test_internal_workflow_cannot_create_player_chat(self):
        self.assertEqual(
            ai_response_gateway.create_internal_request(
                "deepseek", "player_chat", {}, object())[1],
            "player_chat_requires_player_gateway")


    def test_generic_unrelated_request_is_rejected(self):
        ok, reason = ai_scope_guard.check_player_message(
            "Tell me a joke", {"game_active": True})
        self.assertFalse(ok)
        self.assertEqual(reason, "outside_game_scope")

    def test_game_chat_response_delivered_only_to_game_chat_consumer(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "player_chat",
            "وضعیت اقتصاد کشورم در بازی چطور است؟", {"game_active": True})
        self.assertTrue(ok)
        ai_manager.mark_workflow_processing("deepseek", request["request_id"])
        accepted, _ = ai_response_gateway.receive_provider_response(
            "deepseek", "player_chat", request["request_id"],
            request["correlation_id"], {"reply": "گزارش اقتصاد بازی"})
        self.assertTrue(accepted)
        self.assertEqual(ai_response_gateway.poll_consumer("world_news"), [])
        delivered = ai_response_gateway.poll_consumer("game_chat")
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["content"]["reply"], "گزارش اقتصاد بازی")
        self.assertEqual(ai_response_gateway.poll_consumer("game_chat"), [])

    def test_off_topic_request_never_enters_workflow(self):
        ok, reason = ai_response_gateway.create_player_request(
            "deepseek", "player_chat",
            "Give me a recipe for pizza",
            {"game_active": True})
        self.assertFalse(ok)
        self.assertEqual(reason, "outside_game_scope")

    def test_mismatched_correlation_is_rejected(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "player_chat",
            "وضعیت کشورم در بازی؟", {"game_active": True})
        self.assertTrue(ok)
        self.assertFalse(ai_response_gateway.receive_provider_response(
            "deepseek", "player_chat", request["request_id"], "wrong-id",
            {"reply": "پاسخ مربوط به بازی"})[0])

    def test_response_copy_isolated(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "player_chat",
            "خبرهای بازی چیست؟", {"game_active": True})
        self.assertTrue(ok)
        ai_manager.mark_workflow_processing("deepseek", request["request_id"])
        payload = {"reply": "خبر مربوط به بازی"}
        accepted, staged = ai_response_gateway.receive_provider_response(
            "deepseek", "player_chat", request["request_id"],
            request["correlation_id"], payload)
        self.assertTrue(accepted)
        staged["content"]["reply"] = "tampered"
        self.assertEqual(
            ai_response_gateway.get_staged_response(request["request_id"])
            ["content"]["reply"], "خبر مربوط به بازی")


    def test_diplomacy_participation_peek_returns_only_matching_queued_response(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {"Iran": {"eco": 100, "stab": 70, "money": 50,
                               "region": "West"}},
        }
        ok, request = ai_response_gateway.create_internal_request(
            "deepseek", "diplomacy", state, DummyEngine(),
            task_input='{"public_event_metadata":{"category":"diplomacy"}}')
        self.assertTrue(ok)
        self.assertTrue(ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])[0])
        payload = {
            "counterpart": "France",
            "topic": "political consultation",
            "proposal_summary": "A pending abstract political request.",
            "request_direction": "ai_requests_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
        }
        accepted, _ = ai_response_gateway.receive_provider_response(
            "deepseek", "diplomacy", request["request_id"],
            request["correlation_id"], payload)
        self.assertTrue(accepted)
        candidates = ai_response_gateway.pending_diplomacy_participation_responses()
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["request_id"], request["request_id"])
        self.assertEqual(
            candidates[0]["content"]["support_category"],
            "direct_conflict_participation")

    def test_diplomacy_participation_response_is_marked_only_for_correct_consumer(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {"Iran": {"eco": 100, "stab": 70, "money": 50,
                               "region": "West"}},
        }
        ok, request = ai_response_gateway.create_internal_request(
            "deepseek", "diplomacy", state, DummyEngine())
        self.assertTrue(ok)
        ai_manager.mark_workflow_processing("deepseek", request["request_id"])
        payload = {
            "counterpart": "France", "topic": "consultation",
            "proposal_summary": "Pending political request.",
            "request_direction": "ai_offers_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
        }
        accepted, _ = ai_response_gateway.receive_provider_response(
            "deepseek", "diplomacy", request["request_id"],
            request["correlation_id"], payload)
        self.assertTrue(accepted)
        self.assertEqual(
            ai_response_gateway.mark_staged_response_delivered(
                request["request_id"], "world_news")[1],
            "consumer_mismatch")
        self.assertTrue(ai_response_gateway.mark_staged_response_delivered(
            request["request_id"], "diplomacy_ui")[0])
        self.assertEqual(
            ai_response_gateway.pending_diplomacy_participation_responses(), [])


    def test_independent_country_reviews_receive_isolated_prompts_and_results(self):
        class DummyEngine(object):
            REGIONS = ["West", "East"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {
                "Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                "Japan": {"eco": 91, "stab": 62, "money": 40, "region": "East"},
                "Brazil": {"eco": 73, "stab": 81, "money": 30, "region": "West"},
            },
            "at_war": ["Iran", "France"],
        }
        japan = ai_participation.create_invitation(
            state, "Iran", "Japan", origin="player")["proposal"]
        brazil = ai_participation.create_invitation(
            state, "Iran", "Brazil", origin="player")["proposal"]
        tasks = [
            ai_participation.build_independent_review_task(state, japan),
            ai_participation.build_independent_review_task(state, brazil),
        ]
        requests = []
        for task in tasks:
            ok, request = ai_response_gateway.create_internal_request(
                "deepseek", "diplomacy", state, DummyEngine(),
                task_input=json.dumps(task, ensure_ascii=False))
            self.assertTrue(ok)
            requests.append(request)

        messages = ai_manager.poll_messages("deepseek", 30)
        prompts = {}
        for request in requests:
            queued = next(item for item in messages
                          if item.get("correlation_id") == request["correlation_id"])
            prompt = queued["content"]["request"]["prompt"]
            payload = json.loads(prompt["messages"][1]["content"])
            task_data = json.loads(payload["untrusted_task_input"])
            prompts[task_data["reviewing_country"]] = task_data
            self.assertEqual(payload["game_context"], {})
        self.assertEqual(set(prompts), set(("Japan", "Brazil")))
        self.assertEqual(prompts["Japan"]["reviewing_country_context"]["economy"], 91)
        self.assertEqual(prompts["Brazil"]["reviewing_country_context"]["economy"], 73)
        self.assertNotIn("reviewing_country_context",
                         prompts["Japan"].get("other_country_context", {}))

        # Completing one country's workflow must not alter the other invitation.
        ai_participation.record_ai_review_decision(
            state, japan["id"], "Japan", "accept",
            "Japan's independent political position.", requesting_country="Iran")
        records = dict((item["id"], item)
                       for item in state["conflict_participation_proposals"])
        self.assertEqual(records[japan["id"]]["status"], "accepted")
        self.assertEqual(records[brazil["id"]]["status"], "pending")
        self.assertEqual(records[brazil["id"]].get("decision_by"), None)
        self.assertEqual(state["at_war"], ["Iran", "France"])


    def test_independent_agreement_review_uses_isolated_prompt_and_contract(self):
        class DummyEngine(object):
            REGIONS = ["West"]
            INCOME_K = 0.15

            @staticmethod
            def get_rel(state, left, right):
                return 0

        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {
                "Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                "France": {"eco": 80, "stab": 60, "money": 40, "region": "West"},
            },
            "diplomatic_history": [{"country": "Brazil", "position": "secret-summary"}],
        }
        task = {
            "task": "independent_agreement_review",
            "proposal_id": "AGR-000041",
            "reviewing_country": "France",
            "requesting_country": "Iran",
            "parties": ["Iran", "France"],
            "agreement_kind": "pact",
            "agreement_type": "trade",
            "reviewing_country_context": {"region": "West", "economy": 80, "stability": 60},
            "decision_options": ["accept", "reject"],
        }
        ok, request = ai_response_gateway.create_internal_request(
            "deepseek", "diplomacy", state, DummyEngine(),
            task_input=json.dumps(task, ensure_ascii=False))
        self.assertTrue(ok)
        self.assertEqual(request["task_metadata"]["task"],
                         "independent_agreement_review")
        self.assertEqual(request["task_metadata"]["proposal_id"], "AGR-000041")
        queued = ai_manager.poll_messages("deepseek", 30)
        item = next(x for x in queued
                    if x.get("correlation_id") == request["correlation_id"])
        prompt_data = json.loads(
            item["content"]["request"]["prompt"]["messages"][1]["content"])
        self.assertEqual(prompt_data["game_context"], {})
        payload = {
            "counterpart": "Iran", "topic": "Trade pact review",
            "proposal_summary": "A non-binding trade pact.",
            "proposal_id": "AGR-000041", "reviewing_country": "France",
            "agreement_decision": "accept", "decision_summary": "Accept.",
        }
        self.assertTrue(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])
        payload["agreement_decision"] = "deploy"
        self.assertFalse(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])

    def test_pending_diplomacy_delivery_includes_agreement_review_responses(self):
        request_id = "agreement-review-request"
        with ai_response_gateway._LOCK:
            ai_response_gateway._STAGED[request_id] = {
                "request_id": request_id, "provider": "deepseek",
                "role": "diplomacy", "consumer": "diplomacy_ui",
                "status": "staged", "delivery_status": "queued",
                "staged_at": __import__("time").time(),
                "content": {
                    "proposal_id": "AGR-000041",
                    "reviewing_country": "France",
                    "agreement_decision": "accept",
                },
            }
            ai_response_gateway._STAGE_ORDER.append(request_id)
        pending = ai_response_gateway.pending_diplomacy_participation_responses(10)
        self.assertEqual([item["request_id"] for item in pending], [request_id])

    def test_pending_meeting_review_response_is_detected_to_prevent_requeue(self):
        with ai_response_gateway._LOCK:
            ai_response_gateway._STAGED["request-meeting"] = {
                "request_id": "request-meeting",
                "provider": "deepseek", "role": "diplomacy",
                "consumer": "diplomacy_ui", "status": "staged",
                "delivery_status": "queued",
                "content": {
                    "meeting_id": "CONV-000123",
                    "reviewing_country": "France",
                    "meeting_decision": "accept",
                },
                "staged_at": __import__("time").time(),
            }
            ai_response_gateway._STAGE_ORDER.append("request-meeting")
        self.assertTrue(ai_response_gateway.has_pending_meeting_review_response(
            "CONV-000123", "France"))
        self.assertFalse(ai_response_gateway.has_pending_meeting_review_response(
            "CONV-000123", "Japan"))
        self.assertFalse(ai_response_gateway.has_pending_meeting_review_response(
            "CONV-OTHER", "France"))

    def test_diplomacy_contract_accepts_independent_meeting_decision(self):
        payload = {
            "counterpart": "Iran",
            "topic": "Trade meeting",
            "proposal_summary": "A proposed diplomatic meeting.",
            "meeting_id": "CONV-000123",
            "reviewing_country": "France",
            "meeting_decision": "accept",
            "decision_summary": "The meeting is acceptable.",
        }
        self.assertTrue(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])
        payload["meeting_decision"] = "send_forces"
        self.assertFalse(ai_manager.validate_role_payload(
            "deepseek", "diplomacy", payload)[0])

if __name__ == "__main__":
    unittest.main()
