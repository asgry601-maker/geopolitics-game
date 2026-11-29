# -*- coding: utf-8 -*-
"""Offline tests for AI workflow lifecycle guarantees."""
from __future__ import unicode_literals

import time
import unittest

import ai_manager


class WorkflowLifecycleTests(unittest.TestCase):
    def setUp(self):
        with ai_manager._LOCK:
            ai_manager._REQUESTS.clear()
            ai_manager._MESSAGES.clear()

    def create_request(self, timeout=60):
        ok, request = ai_manager.create_workflow_request(
            "game_engine", "game_runtime", "deepseek", "player_chat",
            {"scope": "game_only", "prompt": {"messages": []}},
            timeout_seconds=timeout)
        self.assertTrue(ok)
        return request

    def test_provider_mailbox_delivers_highest_priority_first(self):
        requests = []
        for role in ("news_chat", "diplomacy", "player_chat"):
            ok, request = ai_manager.create_workflow_request(
                "game_engine", "game_runtime", "deepseek", role,
                {"scope": "game_only", "prompt": {"messages": []}})
            self.assertTrue(ok)
            requests.append(request)
        delivered = ai_manager.poll_messages("deepseek", limit=3)
        delivered_roles = [item["recipient_role"] for item in delivered]
        self.assertEqual(delivered_roles, ["player_chat", "diplomacy", "news_chat"])
        priorities = [item["priority"] for item in delivered]
        self.assertEqual(priorities, [100, 85, 60])
        snapshot = ai_manager.workflow_snapshot(limit=3)
        self.assertTrue(all("priority" in item for item in snapshot["requests"]))

    def test_priority_override_is_bounded_and_fifo_is_stable(self):
        for unused in range(2):
            ok, request = ai_manager.create_workflow_request(
                "game_engine", "game_runtime", "deepseek", "news_chat",
                {"scope": "game_only"}, task_metadata={"priority": 500})
            self.assertTrue(ok)
        delivered = ai_manager.poll_messages("deepseek", limit=2)
        self.assertEqual([item["priority"] for item in delivered], [100, 100])
        self.assertLessEqual(delivered[0]["created_at"], delivered[1]["created_at"])

    def test_priority_aging_adds_bounded_wait_bonus(self):
        message = {"priority": 30, "created_at": 100.0}
        self.assertEqual(ai_manager._message_priority_score(message, 100.0), 30.0)
        self.assertEqual(ai_manager._message_priority_score(message, 10000.0), 50.0)
    def test_global_capacity_rejects_without_evicting_active_requests(self):
        old_limit = ai_manager._REQUEST_LIMIT
        ai_manager._REQUEST_LIMIT = 2
        try:
            first = self.create_request()
            second = self.create_request()
            rejected = ai_manager.create_workflow_request(
                "game_engine", "game_runtime", "deepseek", "news_chat",
                {"scope": "game_only"})
            self.assertEqual(rejected, (False, "queue_full"))
            self.assertIn(first["request_id"], ai_manager._REQUESTS)
            self.assertIn(second["request_id"], ai_manager._REQUESTS)
            self.assertEqual(len(ai_manager._MESSAGES), 2)
        finally:
            ai_manager._REQUEST_LIMIT = old_limit

    def test_provider_pending_capacity_is_isolated(self):
        old_limit = ai_manager._PROVIDER_PENDING_LIMIT
        ai_manager._PROVIDER_PENDING_LIMIT = 1
        try:
            self.create_request()
            rejected = ai_manager.create_workflow_request(
                "game_engine", "game_runtime", "deepseek", "news_chat",
                {"scope": "game_only"})
            self.assertEqual(rejected, (False, "provider_capacity_reached"))
            other = ai_manager.create_workflow_request(
                "game_engine", "game_runtime", "openai", "quality_monitor",
                {"scope": "game_only"})
            self.assertTrue(other[0])
            self.assertEqual(len(ai_manager._MESSAGES), 2)
        finally:
            ai_manager._PROVIDER_PENDING_LIMIT = old_limit

    def test_capacity_is_released_after_completion(self):
        old_limit = ai_manager._REQUEST_LIMIT
        ai_manager._REQUEST_LIMIT = 1
        try:
            request = self.create_request()
            accepted = ai_manager.submit_workflow_response(
                "deepseek", "player_chat", request["correlation_id"],
                {"reply": "ok"})
            self.assertTrue(accepted[0])
            next_request = self.create_request()
            self.assertEqual(next_request["status"], "queued")
        finally:
            ai_manager._REQUEST_LIMIT = old_limit

    def test_capacity_snapshot_reports_safe_usage(self):
        self.create_request()
        snapshot = ai_manager.workflow_snapshot(limit=5)
        self.assertEqual(snapshot["capacity"]["active"], 1)
        self.assertEqual(snapshot["capacity"]["global_limit"], ai_manager._REQUEST_LIMIT)
        self.assertEqual(snapshot["capacity"]["providers"]["deepseek"]["queued"], 1)
        self.assertNotIn("content", snapshot["capacity"])

    def test_processing_claim_is_single_transition(self):
        request = self.create_request()
        first = ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])
        second = ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])
        self.assertEqual(first, (True, None))
        self.assertEqual(second, (False, "invalid_status_transition"))

    def test_response_is_bound_to_provider_role_and_single_completion(self):
        request = self.create_request()
        self.assertEqual(
            ai_manager.mark_workflow_processing(
                "deepseek", request["request_id"]),
            (True, None))
        payload = {"reply": "پاسخ آزمایشی"}
        wrong_provider = ai_manager.submit_workflow_response(
            "openai", "player_chat", request["correlation_id"], payload)
        self.assertEqual(wrong_provider, (False, "provider_mismatch"))
        wrong_role = ai_manager.submit_workflow_response(
            "deepseek", "news_chat", request["correlation_id"], payload)
        self.assertEqual(wrong_role, (False, "role_mismatch"))
        accepted = ai_manager.submit_workflow_response(
            "deepseek", "player_chat", request["correlation_id"], payload)
        duplicate = ai_manager.submit_workflow_response(
            "deepseek", "player_chat", request["correlation_id"], payload)
        self.assertTrue(accepted[0])
        self.assertEqual(duplicate, (False, "invalid_status_transition"))
        self.assertEqual(
            ai_manager.get_workflow_request(request["request_id"])["status"],
            "completed")

    def test_retry_preserves_original_timeout_and_requeues_one_message(self):
        request = self.create_request(timeout=60)
        self.assertTrue(ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])[0])
        before = time.time()
        ok, reason = ai_manager.fail_workflow_request(
            "deepseek", request["request_id"], "temporary_network_error",
            retryable=True)
        self.assertTrue(ok, reason)
        retried = ai_manager.get_workflow_request(request["request_id"])
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["retry_count"], 1)
        self.assertGreaterEqual(retried["deadline"], before + 59)
        self.assertLessEqual(retried["deadline"], time.time() + 61)
        matching = [item for item in ai_manager._MESSAGES
                    if item["id"] == request["mailbox_message_id"]]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["status"], "pending")

    def test_expiry_rejects_undelivered_mailbox_item(self):
        request = self.create_request()
        with ai_manager._LOCK:
            ai_manager._REQUESTS[request["request_id"]]["deadline"] = time.time() - 1
        current = ai_manager.get_workflow_request(request["request_id"])
        self.assertEqual(current["status"], "expired")
        message = next(item for item in ai_manager._MESSAGES
                       if item["id"] == request["mailbox_message_id"])
        self.assertEqual(message["status"], "rejected")
        late = ai_manager.submit_workflow_response(
            "deepseek", "player_chat", request["correlation_id"],
            {"reply": "دیرهنگام"})
        self.assertEqual(late, (False, "invalid_status_transition"))


if __name__ == "__main__":
    unittest.main()
