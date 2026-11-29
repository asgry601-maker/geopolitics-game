# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import copy
import unittest

import ai_manager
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

    def test_inactive_game_is_rejected(self):
        ok, reason = ai_scope_guard.check_player_message(
            "وضعیت اقتصاد چطوره؟", {"game_active": False})
        self.assertFalse(ok)
        self.assertEqual(reason, "active_game_context_required")


class GatewayTests(unittest.TestCase):
    def test_request_scope_and_response_staging(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "news_chat", "deepseek", "news_chat",
            "وضعیت اقتصاد کشورم چطوره؟",
            {"game_active": True, "player_country": "Iran"})
        self.assertTrue(ok)
        rid = request["request_id"]
        self.assertTrue(ai_manager.mark_workflow_processing("deepseek", rid)[0])
        payload = {
            "headline": "گزارش اقتصادی",
            "summary": "شاخص‌های اقتصادی کشور در بازی بررسی شد.",
            "category": "economy",
        }
        accepted, staged = ai_response_gateway.receive_provider_response(
            "deepseek", "news_chat", rid, request["correlation_id"], payload)
        self.assertTrue(accepted)
        self.assertEqual(staged["status"], "staged")
        self.assertFalse(staged["may_mutate_game_state"])
        self.assertEqual(ai_manager.get_workflow_request(rid)["status"], "completed")

    def test_off_topic_request_never_enters_workflow(self):
        ok, reason = ai_response_gateway.create_player_request(
            "deepseek", "news_chat", "deepseek", "news_chat",
            "Give me a recipe for pizza",
            {"game_active": True})
        self.assertFalse(ok)
        self.assertEqual(reason, "outside_game_scope")

    def test_mismatched_correlation_is_rejected(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "news_chat", "deepseek", "news_chat",
            "وضعیت کشورم در بازی؟", {"game_active": True})
        self.assertTrue(ok)
        self.assertFalse(ai_response_gateway.receive_provider_response(
            "deepseek", "news_chat", request["request_id"], "wrong-id",
            {"headline": "خبر", "summary": "خلاصه", "category": "general"})[0])

    def test_response_copy_isolated(self):
        ok, request = ai_response_gateway.create_player_request(
            "deepseek", "news_chat", "deepseek", "news_chat",
            "خبرهای بازی چیست؟", {"game_active": True})
        self.assertTrue(ok)
        ai_manager.mark_workflow_processing("deepseek", request["request_id"])
        payload = {"headline": "خبر", "summary": "خلاصه", "category": "general"}
        accepted, staged = ai_response_gateway.receive_provider_response(
            "deepseek", "news_chat", request["request_id"],
            request["correlation_id"], payload)
        self.assertTrue(accepted)
        staged["content"]["headline"] = "tampered"
        self.assertEqual(
            ai_response_gateway.get_staged_response(request["request_id"])
            ["content"]["headline"], "خبر")


if __name__ == "__main__":
    unittest.main()
