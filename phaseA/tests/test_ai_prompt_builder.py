# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import json
import unittest

import ai_prompt_builder


class PromptBuilderTests(unittest.TestCase):
    def test_player_prompt_separates_fixed_instruction_from_player_text(self):
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "player_chat", "وضعیت اقتصاد بازی چیست؟",
            {"game_clock": {"date": "2026-11-29"},
             "economy_summary": {"player_economy": 10},
             "private_negotiation_notes": "DO NOT LEAK"})
        self.assertTrue(ok)
        self.assertEqual(result["messages"][0]["role"], "system")
        payload = json.loads(result["messages"][1]["content"])
        self.assertEqual(payload["untrusted_player_message"], "وضعیت اقتصاد بازی چیست؟")
        self.assertNotIn("private_negotiation_notes", payload["game_context"])
        self.assertIn("game_clock", payload["game_context"])

    def test_role_context_is_minimized(self):
        ok, result = ai_prompt_builder.build_prompt(
            "gemini", "abstract_conflict_overview", None,
            {"game_clock": {"date": "2026-11-29"},
             "economy_summary": {"treasury": 99},
             "broad_region_status": [{"region": "West", "status": "tense"}]})
        self.assertTrue(ok)
        payload = json.loads(result["messages"][1]["content"])
        self.assertEqual(set(payload["game_context"].keys()),
                         set(("game_clock", "broad_region_status")))

    def test_player_prompt_allows_high_level_security_diplomacy_only(self):
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "player_chat",
            "برای مذاکرات امنیتی و آتش‌بس در بازی چه پیشنهادی بدهم؟",
            {"active_diplomatic_topics": [
                {"kind": "ceasefire", "status": "pending"}
            ]})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("peace talks", instruction)
        self.assertIn("Do not provide weapon information", instruction)
        self.assertIn("operational military guidance", instruction)

    def test_diplomacy_prompt_supports_peace_and_security_policy(self):
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "diplomacy",
            "Draft a high-level ceasefire proposal for the game.", {})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("ceasefires", instruction)
        self.assertIn("non-aggression agreements", instruction)
        self.assertIn("military logistics", instruction)

    def test_player_prompt_handles_abstract_wartime_support_requests(self):
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "player_chat",
            "در جنگ بازی از کشور همسایه درخواست حمایت سیاسی و کمک انسانی کنم؟", {})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("humanitarian assistance", instruction)
        self.assertIn("battlefield effectiveness", instruction)
        self.assertIn("diplomatic invitation", instruction)

    def test_diplomacy_prompt_supports_both_directions_of_non_operational_aid(self):
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "diplomacy",
            "A country asks the player for humanitarian support during a conflict.", {})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("counterpart may initiate a request", instruction)
        self.assertIn("civilian economic assistance", instruction)
        self.assertIn("battle plans", instruction)

    def test_prompts_allow_only_abstract_conflict_participation_decisions(self):
        ok, player = ai_prompt_builder.build_prompt(
            "deepseek", "player_chat",
            "در بازی از روسیه درخواست کنم به جنگ بپیوندد؟", {})
        self.assertTrue(ok)
        self.assertIn("high-level diplomatic decision", player["messages"][0]["content"])
        self.assertIn("Do not describe attacks", player["messages"][0]["content"])

        ok, diplomacy = ai_prompt_builder.build_prompt(
            "deepseek", "diplomacy",
            "The AI country invites the player to join the conflict.", {})
        self.assertTrue(ok)
        self.assertIn("either direction", diplomacy["messages"][0]["content"])
        self.assertIn("pending, accepted or declined", diplomacy["messages"][0]["content"])

    def test_meeting_chat_prompt_enforces_independent_country_perspective(self):
        task = {
            "task": "meeting_chat_turn",
            "meeting_id": "MEETING-1",
            "responding_country": "Germany",
            "perspective_mode": "independent_national_interest",
            "counterpart": "Iran",
            "topic": "Civilian trade cooperation",
            "in_reply_to_message_id": "M2",
            "chat_history": [{"sender_country": "Iran", "body": "What is your position?", "sequence": 2}],
        }
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "diplomacy", json.dumps(task, ensure_ascii=False), {})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("independent_national_interest", instruction)
        self.assertIn("Do not imitate, echo", instruction)
        self.assertIn("state uncertainty rather than guessing", instruction)
        payload = json.loads(result["messages"][1]["content"])
        task_payload = json.loads(payload["untrusted_task_input"])
        self.assertEqual(task_payload["responding_country"], "Germany")

    def test_inbox_message_chat_prompt_requires_identity_echo_and_safe_scope(self):
        task = {
            "task": "inbox_message_chat_turn",
            "conversation_id": "adc-000001-abcd",
            "inbox_message_id": "MSG-000001",
            "initiating_country": "Japan",
            "counterpart": "Iran",
            "message_type": "treaty_offer",
            "topic": "Civilian trade talks",
            "request_summary": "Discuss peaceful civilian trade.",
            "chat_history": [{"speaker": "player", "text": "Let's discuss trade."}],
        }
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "diplomacy",
            json.dumps(task, ensure_ascii=False), {})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("task=inbox_message_chat_turn", instruction)
        self.assertIn("inbox_message_id", instruction)
        self.assertIn("Never change the request status", instruction)
        self.assertIn("No military, weapons, combat", instruction)

    def test_conflict_proposal_chat_prompt_enforces_abstract_scope(self):
        task = {"task": "conflict_proposal_chat_turn", "conversation_id": "adc-1",
                "proposal_id": "cpi-1", "initiating_country": "France",
                "counterpart": "Iran", "chat_history": []}
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "diplomacy", json.dumps(task, ensure_ascii=False), {})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("task=conflict_proposal_chat_turn", instruction)
        self.assertIn("Never change or claim to decide proposal", instruction)
        self.assertIn("No tactics, weapons", instruction)

    def test_unknown_role_rejected(self):
        self.assertEqual(
            ai_prompt_builder.build_prompt("gemini", "diplomacy")[1],
            "unsupported_provider_role")

    def test_context_size_is_bounded(self):
        huge = {"public_events": [{"category": "trade",
                                   "description": "x" * 20000}]}
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "news_chat", "خبر بازی چیست؟", huge)
        self.assertTrue(ok)
        self.assertLessEqual(result["context_bytes"],
                             ai_prompt_builder.MAX_CONTEXT_BYTES)

    def test_non_player_task_input_is_separate_untrusted_data(self):
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "news_chat", "summarize event metadata", {})
        self.assertTrue(ok)
        payload = json.loads(result["messages"][1]["content"])
        self.assertEqual(payload["untrusted_task_input"],
                         "summarize event metadata")
        self.assertNotIn("untrusted_player_message", payload)


    def test_long_player_message_rejected(self):
        self.assertEqual(
            ai_prompt_builder.build_prompt(
                "deepseek", "player_chat", "x" * 4001, {})[1],
            "user_text_too_long")


    def test_independent_meeting_review_prompt_requires_identity_and_final_position(self):
        task = {
            "task": "independent_meeting_review",
            "meeting_id": "CONV-000123",
            "reviewing_country": "France",
            "requesting_country": "Iran",
            "counterpart": "Iran",
            "topic": "Civilian trade discussion",
        }
        ok, result = ai_prompt_builder.build_prompt(
            "deepseek", "diplomacy", json.dumps(task), {})
        self.assertTrue(ok)
        instruction = result["messages"][0]["content"]
        self.assertIn("task=independent_meeting_review", instruction)
        self.assertIn("meeting_decision (accept or reject)", instruction)
        self.assertIn("do not infer another party", instruction)

if __name__ == "__main__":
    unittest.main()
