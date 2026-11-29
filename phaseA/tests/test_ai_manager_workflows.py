# -*- coding: utf-8 -*-
"""Offline tests for AI workflow lifecycle guarantees."""
from __future__ import unicode_literals

import json
import os
import tempfile
import time
import unittest

import ai_manager


class WorkflowLifecycleTests(unittest.TestCase):
    def setUp(self):
        with ai_manager._LOCK:
            ai_manager._REQUESTS.clear()
            ai_manager._MESSAGES.clear()
            ai_manager._STALLED_RECOVERIES = 0
            ai_manager._DEAD_LETTERS.clear()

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

    def test_stalled_processing_request_is_requeued_with_new_correlation(self):
        request = self.create_request(timeout=300)
        self.assertTrue(ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])[0])
        with ai_manager._LOCK:
            ai_manager._REQUESTS[request["request_id"]]["processing_started_at"] = (
                time.time() - ai_manager._PROCESSING_LEASE_SECONDS - 1)
        recovered = ai_manager.get_workflow_request(request["request_id"])
        self.assertEqual(recovered["status"], "queued")
        self.assertEqual(recovered["retry_count"], 1)
        self.assertNotEqual(recovered["correlation_id"], request["correlation_id"])
        message = next(item for item in ai_manager._MESSAGES
                       if item["id"] == request["mailbox_message_id"])
        self.assertEqual(message["status"], "pending")
        self.assertEqual(message["correlation_id"], recovered["correlation_id"])
        late = ai_manager.submit_workflow_response(
            "deepseek", "player_chat", request["correlation_id"],
            {"reply": "late response"})
        self.assertEqual(late, (False, "request_not_found"))

    def test_abandoned_received_message_is_requeued(self):
        request = self.create_request(timeout=300)
        delivered = ai_manager.poll_messages("deepseek", limit=1)
        self.assertEqual(len(delivered), 1)
        with ai_manager._LOCK:
            message = next(item for item in ai_manager._MESSAGES
                           if item["id"] == request["mailbox_message_id"])
            message["received_at"] = (
                time.time() - ai_manager._PROCESSING_LEASE_SECONDS - 1)
        recovered = ai_manager.get_workflow_request(request["request_id"])
        self.assertEqual(recovered["status"], "queued")
        self.assertEqual(recovered["retry_count"], 1)
        message = next(item for item in ai_manager._MESSAGES
                       if item["id"] == request["mailbox_message_id"])
        self.assertEqual(message["status"], "pending")

    def test_stalled_request_after_retry_limit_is_closed(self):
        request = self.create_request(timeout=300)
        self.assertTrue(ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])[0])
        with ai_manager._LOCK:
            stored = ai_manager._REQUESTS[request["request_id"]]
            stored["retry_count"] = 2
            stored["processing_started_at"] = (
                time.time() - ai_manager._PROCESSING_LEASE_SECONDS - 1)
        closed = ai_manager.get_workflow_request(request["request_id"])
        self.assertEqual(closed["status"], "failed")
        self.assertEqual(closed["error"], "worker_stalled")

    def test_retry_rotates_correlation_to_reject_late_attempt(self):
        request = self.create_request(timeout=300)
        self.assertTrue(ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])[0])
        ok, reason = ai_manager.fail_workflow_request(
            "deepseek", request["request_id"], "network_timeout",
            retryable=True)
        self.assertTrue(ok, reason)
        current = ai_manager.get_workflow_request(request["request_id"])
        self.assertNotEqual(current["correlation_id"], request["correlation_id"])
        late = ai_manager.submit_workflow_response(
            "deepseek", "player_chat", request["correlation_id"],
            {"reply": "late response"})
        self.assertEqual(late, (False, "request_not_found"))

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


    def test_retryable_failure_is_archived_only_after_final_attempt(self):
        request = self.create_request(timeout=300)
        first = ai_manager.fail_workflow_request(
            "deepseek", request["request_id"], "network_timeout", retryable=True)
        self.assertEqual(first, (True, None))
        self.assertEqual(ai_manager.dead_letter_snapshot()["count"], 0)
        with ai_manager._LOCK:
            ai_manager._REQUESTS[request["request_id"]]["retry_count"] = 2
        final = ai_manager.fail_workflow_request(
            "deepseek", request["request_id"], "network_timeout", retryable=True)
        self.assertEqual(final, (True, None))
        archive = ai_manager.dead_letter_snapshot()
        self.assertEqual(archive["count"], 1)
        self.assertEqual(archive["records"][0]["error_code"], "network_timeout")
        self.assertEqual(archive["records"][0]["status"], "failed")

    def test_archive_never_stores_arbitrary_error_text_or_payload(self):
        request = self.create_request()
        secret_like = "sk-live-DO-NOT-STORE"
        self.assertEqual(ai_manager.fail_workflow_request(
            "deepseek", request["request_id"], secret_like, retryable=False),
            (True, None))
        record = ai_manager.dead_letter_snapshot()["records"][0]
        self.assertEqual(record["error_code"], "provider_error")
        self.assertNotIn(secret_like, repr(record))
        for forbidden in ("content", "response", "correlation_id", "error"):
            self.assertNotIn(forbidden, record)

    def test_expired_request_is_archived_once(self):
        request = self.create_request()
        with ai_manager._LOCK:
            ai_manager._REQUESTS[request["request_id"]]["deadline"] = time.time() - 1
        ai_manager.get_workflow_request(request["request_id"])
        ai_manager.workflow_snapshot()
        archive = ai_manager.dead_letter_snapshot()
        self.assertEqual(archive["count"], 1)
        self.assertEqual(archive["records"][0]["status"], "expired")

    def test_stalled_terminal_failure_is_archived(self):
        request = self.create_request(timeout=300)
        self.assertTrue(ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])[0])
        with ai_manager._LOCK:
            stored = ai_manager._REQUESTS[request["request_id"]]
            stored["retry_count"] = 2
            stored["processing_started_at"] = (
                time.time() - ai_manager._PROCESSING_LEASE_SECONDS - 1)
        ai_manager.get_workflow_request(request["request_id"])
        record = ai_manager.dead_letter_snapshot()["records"][0]
        self.assertEqual(record["error_code"], "worker_stalled")

    def test_dead_letter_snapshot_is_bounded_and_defensive(self):
        request = self.create_request()
        ai_manager.fail_workflow_request(
            "deepseek", request["request_id"], "provider_error")
        snapshot = ai_manager.dead_letter_snapshot(limit=500)
        self.assertLessEqual(len(snapshot["records"]), 50)
        snapshot["records"][0]["status"] = "tampered"
        self.assertEqual(ai_manager.dead_letter_snapshot()["records"][0]["status"], "failed")

    def test_dead_letter_archive_evicts_oldest_when_full(self):
        from collections import deque
        old_archive = ai_manager._DEAD_LETTERS
        old_limit = ai_manager._DEAD_LETTER_LIMIT
        try:
            ai_manager._DEAD_LETTER_LIMIT = 2
            ai_manager._DEAD_LETTERS = deque(maxlen=2)
            for index in range(3):
                ai_manager._archive_terminal_request_locked({
                    "request_id": "req-%s" % index, "recipient": "deepseek",
                    "recipient_role": "player_chat", "status": "failed",
                    "created_at": index, "updated_at": index + 1,
                    "retry_count": 2, "priority": 100, "error": "worker_stalled"
                }, index + 1)
            ids = [item["request_id"] for item in ai_manager.dead_letter_snapshot()["records"]]
            self.assertEqual(ids, ["req-2", "req-1"])
        finally:
            ai_manager._DEAD_LETTERS = old_archive
            ai_manager._DEAD_LETTER_LIMIT = old_limit


    def test_request_return_values_do_not_share_attempt_history(self):
        request = self.create_request()
        request["attempt_history"][0]["outcome"] = "tampered"
        current = ai_manager.get_workflow_request(request["request_id"])
        self.assertEqual(current["attempt_history"][0]["outcome"], "queued")
        current["attempt_history"][0]["outcome"] = "changed-again"
        fresh = ai_manager.get_workflow_request(request["request_id"])
        self.assertEqual(fresh["attempt_history"][0]["outcome"], "queued")

    def test_attempt_history_tracks_each_retry_until_terminal_failure(self):
        request = self.create_request(timeout=300)
        for attempt in range(3):
            self.assertTrue(ai_manager.mark_workflow_processing(
                "deepseek", request["request_id"])[0])
            retryable = attempt < 2
            self.assertEqual(ai_manager.fail_workflow_request(
                "deepseek", request["request_id"], "network_timeout",
                retryable=retryable), (True, None))
        archive = ai_manager.dead_letter_snapshot()["records"][0]
        history = archive["attempt_history"]
        self.assertEqual([item["attempt"] for item in history], [1, 2, 3])
        self.assertEqual([item["outcome"] for item in history],
                         ["retry_scheduled", "retry_scheduled", "failed"])
        self.assertTrue(all(item["started_at"] for item in history))
        self.assertTrue(all(item["finished_at"] for item in history))
        self.assertEqual([item["error_code"] for item in history],
                         ["network_timeout"] * 3)

    def test_successful_attempt_history_is_in_workflow_snapshot(self):
        request = self.create_request()
        self.assertTrue(ai_manager.mark_workflow_processing(
            "deepseek", request["request_id"])[0])
        self.assertTrue(ai_manager.submit_workflow_response(
            "deepseek", "player_chat", request["correlation_id"],
            {"reply": "ok"})[0])
        snapshot = ai_manager.workflow_snapshot(limit=1)
        history = snapshot["requests"][0]["attempt_history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["outcome"], "succeeded")
        self.assertIsNotNone(history[0]["started_at"])
        self.assertIsNotNone(history[0]["finished_at"])

    def test_attempt_history_is_defensive_and_contains_no_raw_error(self):
        request = self.create_request()
        secret = "secret-provider-payload"
        ai_manager.fail_workflow_request(
            "deepseek", request["request_id"], secret, retryable=False)
        snapshot = ai_manager.dead_letter_snapshot()
        snapshot["records"][0]["attempt_history"][0]["outcome"] = "changed"
        fresh = ai_manager.dead_letter_snapshot()["records"][0]
        self.assertEqual(fresh["attempt_history"][0]["outcome"], "failed")
        self.assertNotIn(secret, repr(fresh["attempt_history"]))
        self.assertEqual(fresh["attempt_history"][0]["error_code"], "provider_error")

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


    def test_workflow_metadata_and_dead_letters_survive_restart_without_payloads(self):
        old_path = ai_manager._PERSISTENCE_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "workflow.json")
                ai_manager.configure_persistence(path, load=False)
                ok, request = ai_manager.create_workflow_request(
                    "game_engine", "game_runtime", "deepseek", "player_chat",
                    {"scope": "game_only", "prompt": "PRIVATE_PROMPT_MARKER"})
                self.assertTrue(ok)
                self.assertTrue(ai_manager.mark_workflow_processing(
                    "deepseek", request["request_id"])[0])
                self.assertTrue(ai_manager.submit_workflow_response(
                    "deepseek", "player_chat", request["correlation_id"],
                    {"reply": "PRIVATE_RESPONSE_MARKER"})[0])
                failed = self.create_request()
                self.assertTrue(ai_manager.fail_workflow_request(
                    "deepseek", failed["request_id"], "network_timeout")[0])
                with open(path, "r", encoding="utf-8") as handle:
                    raw = handle.read()
                self.assertNotIn("PRIVATE_PROMPT_MARKER", raw)
                self.assertNotIn("PRIVATE_RESPONSE_MARKER", raw)
                self.assertNotIn('"response"', raw)
                self.assertNotIn('"content"', raw)

                with ai_manager._LOCK:
                    ai_manager._REQUESTS.clear()
                    ai_manager._DEAD_LETTERS.clear()
                    ai_manager._MESSAGES.clear()
                status = ai_manager.configure_persistence(path, load=True)
                self.assertEqual(status["loaded_requests"], 2)
                restored = ai_manager.get_workflow_request(request["request_id"])
                self.assertEqual(restored["status"], "completed")
                self.assertIsNone(restored["response"])
                archive = ai_manager.dead_letter_snapshot()
                self.assertEqual(archive["count"], 1)
                self.assertEqual(archive["records"][0]["error_code"], "network_timeout")
        finally:
            ai_manager.configure_persistence(old_path, load=False)

    def test_restart_marks_unfinished_requests_as_interrupted(self):
        old_path = ai_manager._PERSISTENCE_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "workflow.json")
                ai_manager.configure_persistence(path, load=False)
                request = self.create_request()
                with ai_manager._LOCK:
                    ai_manager._REQUESTS[request["request_id"]]["status"] = "processing"
                    ai_manager._persist_state_locked()
                    ai_manager._REQUESTS.clear()
                    ai_manager._DEAD_LETTERS.clear()
                    ai_manager._MESSAGES.clear()
                ai_manager.configure_persistence(path, load=True)
                restored = ai_manager.get_workflow_request(request["request_id"])
                self.assertEqual(restored["status"], "failed")
                self.assertEqual(restored["error"], "server_restarted")
                self.assertEqual(ai_manager.dead_letter_snapshot()["records"][0]["error_code"],
                                 "server_restarted")
        finally:
            ai_manager.configure_persistence(old_path, load=False)

    def test_restart_recovery_requires_resubmission_without_saved_payload(self):
        old_path = ai_manager._PERSISTENCE_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "workflow.json")
                ai_manager.configure_persistence(path, load=False)
                request = self.create_request(timeout=300)
                with ai_manager._LOCK:
                    stored = ai_manager._REQUESTS[request["request_id"]]
                    stored["status"] = "queued"
                    ai_manager._persist_state_locked()
                    ai_manager._REQUESTS.clear()
                    ai_manager._DEAD_LETTERS.clear()
                    ai_manager._MESSAGES.clear()
                ai_manager.configure_persistence(path, load=True)
                restored = ai_manager.get_workflow_request(request["request_id"])
                self.assertEqual(restored["status"], "failed")
                self.assertEqual(restored["error"], "server_restarted")
                self.assertEqual(restored["recovery_action"], "manual_resubmit_required")
                self.assertEqual(restored["recovery_reason"], "task_payload_not_persisted")
                public = ai_manager.workflow_snapshot(limit=1)["requests"][0]
                self.assertEqual(public["recovery_action"], "manual_resubmit_required")
                self.assertEqual(ai_manager.mailbox_snapshot()["counts"]["pending"], 0)
        finally:
            ai_manager.configure_persistence(old_path, load=False)

    def test_recovery_metadata_roundtrips_only_allowlisted_identifiers(self):
        old_path = ai_manager._PERSISTENCE_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "workflow.json")
                ai_manager.configure_persistence(path, load=False)
                ok, request = ai_manager.create_workflow_request(
                    "game_engine", "game_runtime", "deepseek", "diplomacy",
                    {"scope": "game_only", "prompt": {"messages": []}},
                    timeout_seconds=300,
                    task_metadata={
                        "task": "initiative_chat_turn",
                        "conversation_id": "conv-123",
                        "initiative_id": "offer-456",
                        "game_date": "2026-11-29",
                        "player_message": "PRIVATE MESSAGE MUST NOT PERSIST",
                        "custom_secret": "NOT ALLOWED",
                    })
                self.assertTrue(ok)
                with ai_manager._LOCK:
                    ai_manager._REQUESTS[request["request_id"]]["status"] = "queued"
                    ai_manager._persist_state_locked()
                    ai_manager._REQUESTS.clear()
                    ai_manager._MESSAGES.clear()
                    ai_manager._DEAD_LETTERS.clear()
                with open(path, "r", encoding="utf-8") as handle:
                    persisted = handle.read()
                self.assertNotIn("PRIVATE MESSAGE MUST NOT PERSIST", persisted)
                self.assertNotIn("NOT ALLOWED", persisted)
                ai_manager.configure_persistence(path, load=True)
                restored = ai_manager.get_workflow_request(request["request_id"])
                self.assertEqual(restored["task_metadata"], {
                    "task": "initiative_chat_turn",
                    "conversation_id": "conv-123",
                    "initiative_id": "offer-456",
                    "game_date": "2026-11-29",
                })
        finally:
            ai_manager.configure_persistence(old_path, load=False)


    def test_active_recovery_match_uses_stable_diplomatic_identity(self):
        ok, request = ai_manager.create_workflow_request(
            "game_engine", "game_runtime", "deepseek", "diplomacy",
            {"scope": "game_only", "prompt": {"messages": []}},
            task_metadata={
                "task": "independent_diplomatic_review",
                "invitation_id": "invite-123",
                "reviewing_country": "France",
                "requesting_country": "Iran",
                "game_date": "2026-11-29",
            })
        self.assertTrue(ok)
        active = ai_manager.find_active_workflow(
            "deepseek", "diplomacy", {
                "task": "independent_diplomatic_review",
                "invitation_id": "invite-123",
                "reviewing_country": "France",
                "requesting_country": "Iran",
                "game_date": "2026-11-30",
            })
        self.assertEqual(active["request_id"], request["request_id"])


    def test_corrupt_persistence_file_fails_safely(self):
        old_path = ai_manager._PERSISTENCE_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "broken.json")
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("{not-json")
                status = ai_manager.configure_persistence(path, load=True)
                self.assertEqual(status["last_error"], "load_failed")
                self.assertTrue(status["enabled"])
        finally:
            ai_manager.configure_persistence(old_path, load=False)



    def test_meeting_review_identity_is_allowlisted_and_matchable(self):
        metadata = {
            "task": "independent_meeting_review",
            "meeting_id": "CONV-000123",
            "reviewing_country": "France",
            "requesting_country": "Iran",
            "secret": "must-not-persist",
        }
        safe = ai_manager._safe_recovery_task_metadata(metadata)
        self.assertEqual(safe, {
            "task": "independent_meeting_review",
            "meeting_id": "CONV-000123",
            "reviewing_country": "France",
            "requesting_country": "Iran",
        })
        ok, request = ai_manager.create_workflow_request(
            "game_engine", "game_runtime", "deepseek", "diplomacy",
            {"scope": "game_only", "prompt": {"messages": []}},
            task_metadata=metadata)
        self.assertTrue(ok)
        active = ai_manager.find_active_workflow(
            "deepseek", "diplomacy", metadata)
        self.assertEqual(active["request_id"], request["request_id"])

if __name__ == "__main__":
    unittest.main()
