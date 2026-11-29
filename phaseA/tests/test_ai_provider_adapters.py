# -*- coding: utf-8 -*-
"""Offline tests for provider request mapping and response extraction."""
from __future__ import unicode_literals

import json
import os
import unittest

import ai_provider_adapters


class ProviderAdapterTests(unittest.TestCase):
    def setUp(self):
        import provider_resilience
        provider_resilience.reset()
        self.old_env = dict(os.environ)
        os.environ["OPENAI_API_KEY"] = "test-openai-key"
        os.environ["GEMINI_API_KEY"] = "test-gemini-key"
        os.environ["DEEPSEEK_API_KEY"] = "test-deepseek-key"
        os.environ["OPENAI_MODEL"] = "test-openai-model"
        os.environ["GEMINI_MODEL"] = "test-gemini-model"
        os.environ["DEEPSEEK_MODEL"] = "test-deepseek-model"

    def tearDown(self):
        for key in ("OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY",
                    "OPENAI_MODEL", "GEMINI_MODEL", "DEEPSEEK_MODEL"):
            os.environ.pop(key, None)
        os.environ.update(self.old_env)

    def payload(self):
        return {
            "scope": "game_only",
            "prompt": {
                "messages": [
                    {"role": "system", "content": "fixed system instruction"},
                    {"role": "user", "content": "{\"game_context\":{}}"},
                ]
            },
        }

    def test_provider_request_mappings(self):
        for provider in ("openai", "gemini", "deepseek"):
            url, headers, body = ai_provider_adapters.build_provider_http_request(
                provider, self.payload())
            parsed = json.loads(body.decode("utf-8"))
            self.assertIn("https://", url)
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertNotIn("test-openai-key", url)
            self.assertNotIn("test-gemini-key", url)
            self.assertNotIn("test-deepseek-key", url)
            if provider == "openai":
                self.assertEqual(headers["Authorization"], "Bearer test-openai-key")
                self.assertEqual(parsed["instructions"], "fixed system instruction")
                self.assertEqual(parsed["input"], "{\"game_context\":{}}")
            elif provider == "gemini":
                self.assertEqual(headers["x-goog-api-key"], "test-gemini-key")
                self.assertEqual(parsed["systemInstruction"]["parts"][0]["text"],
                                 "fixed system instruction")
            else:
                self.assertEqual(headers["Authorization"], "Bearer test-deepseek-key")
                self.assertEqual(parsed["messages"][0]["role"], "system")
                self.assertEqual(parsed["response_format"]["type"], "json_object")

    def test_extract_openai_responses_text(self):
        data = {"output": [{
            "type": "message",
            "content": [{"type": "output_text", "text": "{\"reply\":\"ok\"}"}],
        }]}
        self.assertEqual(
            ai_provider_adapters.extract_provider_payload("openai", data),
            {"reply": "ok"})

    def test_extract_gemini_text(self):
        data = {"candidates": [{
            "content": {"parts": [{"text": "{\"headline\":\"خبر\","
                                   "\"summary\":\"خلاصه\","
                                   "\"category\":\"economy\"}"}]}
        }]}
        self.assertEqual(
            ai_provider_adapters.extract_provider_payload("gemini", data)["category"],
            "economy")

    def test_extract_deepseek_text(self):
        data = {"choices": [{
            "message": {"content": "{\"reply\":\"ok\"}"}
        }]}
        self.assertEqual(
            ai_provider_adapters.extract_provider_payload("deepseek", data),
            {"reply": "ok"})

    def test_provider_configuration_never_exposes_api_key(self):
        config = ai_provider_adapters.provider_configuration("openai")
        self.assertTrue(config["configured"])
        self.assertNotIn("api_key", config)
        self.assertNotIn("test-openai-key", json.dumps(config))

    def test_local_config_file_enables_only_its_selected_provider(self):
        import tempfile
        original_file = ai_provider_adapters.__file__
        with tempfile.TemporaryDirectory() as directory:
            ai_provider_adapters.__file__ = os.path.join(directory, "ai_provider_adapters.py")
            config_path = os.path.join(directory, "api_key.local")
            try:
                with open(config_path, "w", encoding="utf-8") as handle:
                    json.dump({"provider": "deepseek", "key": "local-test-key",
                               "model": "local-test-model"}, handle)
                for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY",
                             "OPENAI_MODEL", "GEMINI_MODEL", "DEEPSEEK_MODEL"):
                    os.environ.pop(name, None)
                deepseek = ai_provider_adapters.provider_configuration("deepseek")
                self.assertTrue(deepseek["configured"])
                self.assertEqual(deepseek["model"], "local-test-model")
                self.assertEqual(deepseek["credential_source"], "local_file")
                self.assertNotIn("local-test-key", json.dumps(deepseek))
                self.assertFalse(ai_provider_adapters.provider_configuration(
                    "openai")["configured"])
                self.assertFalse(ai_provider_adapters.provider_configuration(
                    "gemini")["configured"])
                url, headers, body = ai_provider_adapters.build_provider_http_request(
                    "deepseek", self.payload())
                self.assertEqual(headers["Authorization"], "Bearer local-test-key")
                self.assertIn(b"local-test-model", body)
            finally:
                ai_provider_adapters.__file__ = original_file


    def test_invalid_prompt_scope_is_rejected(self):
        invalid = {"scope": "other", "prompt": self.payload()["prompt"]}
        with self.assertRaises(ai_provider_adapters.ProviderCallError):
            ai_provider_adapters.build_provider_http_request("deepseek", invalid)

    def test_provider_output_must_be_json_object(self):
        with self.assertRaises(ai_provider_adapters.ProviderCallError):
            ai_provider_adapters.extract_provider_payload(
                "deepseek", {"choices": [{"message": {"content": "plain text"}}]})

    def test_process_pending_validates_and_stages_workflow(self):
        import ai_manager
        import ai_response_gateway

        # Drain unrelated pending messages left by other test cases.
        ai_manager.poll_messages("deepseek", 30)
        request_payload = {
            "scope": "game_only",
            "prompt": {
                "prompt_version": "1.0.0",
                "role": "news_chat",
                "messages": [
                    {"role": "system", "content": "system"},
                    {"role": "user", "content": "{}"},
                ],
            },
        }
        ok, workflow = ai_manager.create_workflow_request(
            "game_engine", "game_runtime", "deepseek", "news_chat",
            request_payload)
        self.assertTrue(ok)

        def fake_transport(url, headers, encoded, timeout):
            return {"choices": [{
                "message": {"content": json.dumps({
                    "headline": "اقتصاد بازی",
                    "summary": "رویداد آزمایشی",
                    "category": "economy",
                }, ensure_ascii=False)}
            }]}

        result = ai_provider_adapters.process_pending(
            "deepseek", limit=1, transport=fake_transport)
        self.assertEqual(result["processed"], 1)
        current = ai_manager.get_workflow_request(workflow["request_id"])
        self.assertEqual(current["status"], "completed")
        staged = ai_response_gateway.get_staged_response(workflow["request_id"])
        self.assertIsNotNone(staged)
        self.assertFalse(staged["may_mutate_game_state"])


    def test_retry_exhaustion_acknowledges_message_as_rejected(self):
        import ai_manager

        ai_manager.poll_messages("deepseek", 30)
        request_payload = self.payload()
        ok, workflow = ai_manager.create_workflow_request(
            "game_engine", "game_runtime", "deepseek", "player_chat",
            request_payload)
        self.assertTrue(ok)

        def failing_transport(url, headers, encoded, timeout):
            raise ai_provider_adapters.ProviderCallError(
                "network_timeout", True)

        for attempt in range(3):
            result = ai_provider_adapters.process_pending(
                "deepseek", limit=1, transport=failing_transport)
            self.assertEqual(result["failed"], 1)
            if attempt < 2:
                self.assertEqual(result["items"][0]["status"], "retry_queued")
            else:
                self.assertEqual(result["items"][0]["status"], "failed")

        current = ai_manager.get_workflow_request(workflow["request_id"])
        self.assertEqual(current["status"], "failed")
        message = next(item for item in ai_manager._MESSAGES
                       if item.get("id") == current["mailbox_message_id"])
        self.assertEqual(message["status"], "rejected")


    def test_call_provider_uses_injected_transport(self):
        def fake_transport(url, headers, encoded, timeout):
            body = json.loads(encoded.decode("utf-8"))
            self.assertIn("model", body)
            return {"choices": [{"message": {"content": "{\"reply\":\"ok\"}"}}]}

        payload, latency = ai_provider_adapters.call_provider(
            "deepseek", self.payload(), transport=fake_transport)
        self.assertEqual(payload, {"reply": "ok"})
        self.assertGreaterEqual(latency, 0)


    def test_explicit_provider_connection_check_returns_safe_metadata(self):
        def fake_transport(url, headers, encoded, timeout):
            body = json.loads(encoded.decode("utf-8"))
            self.assertIn("model", body)
            self.assertIn("provider_connection_test",
                          body["messages"][1]["content"])
            return {"choices": [{"message": {
                "content": "{\"ok\":true,\"message\":\"connected\"}"
            }}]}

        result = ai_provider_adapters.test_provider_connection(
            "deepseek", transport=fake_transport)
        self.assertTrue(result["ok"])
        self.assertEqual(result["provider"], "deepseek")
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertNotIn("message", result)


    def test_provider_circuit_opens_after_repeated_failures_and_recovers(self):
        import provider_resilience
        provider_resilience.reset()
        for unused in range(2):
            self.assertEqual(provider_resilience.allow_request("deepseek"), (True, None))
            provider_resilience.record_failure("deepseek", "network_timeout")
        self.assertEqual(provider_resilience.snapshot()["deepseek"]["state"], "closed")
        provider_resilience.record_failure("deepseek", "network_timeout", now=100.0)
        self.assertEqual(provider_resilience.snapshot()["deepseek"]["state"], "open")
        self.assertEqual(provider_resilience.allow_request("deepseek", now=110.0),
                         (False, "circuit_open"))
        self.assertEqual(provider_resilience.allow_request("deepseek", now=131.0),
                         (True, None))
        self.assertEqual(provider_resilience.allow_request("deepseek", now=132.0),
                         (False, "circuit_probe_in_progress"))
        provider_resilience.record_success("deepseek")
        self.assertEqual(provider_resilience.snapshot()["deepseek"]["state"], "closed")
        self.assertEqual(provider_resilience.snapshot()["deepseek"]["failures"], 0)

    def test_provider_circuits_are_isolated(self):
        import provider_resilience
        provider_resilience.reset()
        for unused in range(3):
            provider_resilience.record_failure("gemini", "network_error")
        self.assertEqual(provider_resilience.snapshot()["gemini"]["state"], "open")
        self.assertEqual(provider_resilience.allow_request("deepseek"), (True, None))
        self.assertEqual(provider_resilience.allow_request("openai"), (True, None))

    def test_process_pending_defers_without_consuming_messages_when_circuit_open(self):
        import ai_manager
        import provider_resilience
        provider_resilience.reset("deepseek")
        for unused in range(3):
            provider_resilience.record_failure("deepseek", "network_error")
        before = ai_manager.mailbox_snapshot()["counts"]["pending"]
        result = ai_provider_adapters.process_pending("deepseek", limit=1)
        after = ai_manager.mailbox_snapshot()["counts"]["pending"]
        self.assertEqual(result["circuit"], "circuit_open")
        self.assertEqual(before, after)


    def test_public_circuit_status_reports_safe_cooldown_metadata(self):
        import provider_resilience
        provider_resilience.reset("deepseek")
        for unused in range(3):
            provider_resilience.record_failure("deepseek", "network_timeout", now=100.0)
        status = provider_resilience.public_status(now=110.0)
        deepseek = status["deepseek"]
        self.assertEqual(deepseek["state"], "open")
        self.assertEqual(deepseek["consecutive_failures"], 3)
        self.assertEqual(deepseek["cooldown_remaining_seconds"], 20)
        self.assertEqual(deepseek["failure_threshold"], 3)
        self.assertEqual(deepseek["last_error"], "network_timeout")
        self.assertNotIn("key", json.dumps(status).lower())
        self.assertEqual(status["openai"]["state"], "closed")

if __name__ == "__main__":
    unittest.main()
