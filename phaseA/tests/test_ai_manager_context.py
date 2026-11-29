# -*- coding: utf-8 -*-
"""Focused tests for AI Manager shared-context isolation (Python 3.8+)."""
import unittest

import ai_manager


class SharedContextTests(unittest.TestCase):
    def setUp(self):
        ok, result = ai_manager.update_shared_context({
            "game_clock": {"day": 12, "date": "2026-11-29"},
            "state_integrity_summary": {"status": "healthy"},
            "subsystem_health": [{"name": "calendar", "status": "ok"}],
            "recent_system_events": ["calendar_tick"],
            "public_conflict_summary": {"overall_status": "tense"},
            "broad_region_status": [
                {"region": "Region A", "status": "tense", "intensity": 1}
            ],
            "public_country_summaries": [{"country": "Example", "mood": "calm"}],
            "economy_summary": {"trend": "stable"},
            "active_diplomatic_topics": ["trade discussion"],
            "public_events": ["summit announced"],
        }, source="unit_test")
        self.assertTrue(ok, result)

    def test_context_is_filtered_by_provider_role(self):
        openai_context = ai_manager.provider_context("openai")
        self.assertIn("state_integrity_summary", openai_context["context"])
        self.assertNotIn("economy_summary", openai_context["context"])

        gemini_context = ai_manager.provider_context("gemini")
        self.assertIn("broad_region_status", gemini_context["context"])
        self.assertNotIn("active_diplomatic_topics", gemini_context["context"])

        deepseek_context = ai_manager.provider_context("deepseek", "diplomacy")
        self.assertIn("active_diplomatic_topics", deepseek_context["context"])
        self.assertNotIn("state_integrity_summary", deepseek_context["context"])

    def test_multi_role_provider_must_name_role(self):
        result = ai_manager.provider_context("deepseek")
        self.assertEqual(result.get("error"), "role_required")

    def test_unknown_provider_and_role_are_rejected(self):
        self.assertIsNone(ai_manager.provider_context("unknown"))
        self.assertIsNone(ai_manager.provider_context("deepseek", "quality_monitor"))

    def test_unknown_top_level_context_field_is_rejected(self):
        ok, reason = ai_manager.update_shared_context({
            "game_clock": {},
            "private_secret_notes": "must never enter shared context",
        })
        self.assertFalse(ok)
        self.assertIn("unknown_context_fields", reason)

    def test_context_metadata_does_not_expose_values(self):
        metadata = ai_manager.shared_context_snapshot()
        self.assertIn("revision", metadata)
        self.assertIn("available_fields", metadata)
        self.assertNotIn("context", metadata)
        self.assertNotIn("economy_summary", metadata)

    def test_role_filtered_context_is_json_serializable(self):
        import json
        json.dumps(ai_manager.provider_context("gemini"), ensure_ascii=False)


    def test_provider_configuration_sync_updates_health_without_secrets(self):
        before = ai_manager.provider_status("deepseek")
        try:
            self.assertTrue(ai_manager.set_provider_configured("deepseek", True))
            configured = ai_manager.provider_status("deepseek")
            self.assertTrue(configured["configured"])
            self.assertIn(configured["status"], ("configured_not_tested", "online"))
            snapshot = ai_manager.health_snapshot()
            self.assertTrue(snapshot["network_adapters_enabled"])
            self.assertTrue(ai_manager.set_provider_configured("deepseek", False))
            self.assertFalse(ai_manager.provider_status("deepseek")["configured"])
        finally:
            with ai_manager._LOCK:
                ai_manager._PROVIDER_STATE["deepseek"].update(before)


if __name__ == "__main__":
    unittest.main()
