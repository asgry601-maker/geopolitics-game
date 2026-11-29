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


if __name__ == "__main__":
    unittest.main()
