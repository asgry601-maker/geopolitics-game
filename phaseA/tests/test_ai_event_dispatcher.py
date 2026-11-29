# -*- coding: utf-8 -*-
import os
import sys
import unittest

PHASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PHASE_DIR not in sys.path:
    sys.path.insert(0, PHASE_DIR)

import ai_event_dispatcher as dispatcher


class EventDispatcherTests(unittest.TestCase):
    def setUp(self):
        with dispatcher._LOCK:
            dispatcher._QUEUE.clear()
            dispatcher._SEEN.clear()
            dispatcher._SEQUENCE = 0
        self.state = {"game_events": [
            {"id": "EV-1", "category": "diplomacy", "country": "Japan",
             "date": "2026-11-29", "status": "recorded", "severity": 3,
             "title": "private title", "description": "private details"},
            {"id": "EV-2", "category": "military", "country": "X",
             "date": "2026-11-29", "severity": 5},
            {"id": "EV-3", "category": "trade", "country": "France",
             "date": "2026-11-29", "severity": 2},
        ]}

    def test_routes_only_allowlisted_civilian_categories(self):
        result = dispatcher.dispatch_state_events(self.state)
        self.assertEqual(result["accepted"], 6)
        self.assertEqual(len(dispatcher.pending_events("deepseek", "diplomacy")), 2)
        self.assertEqual(len(dispatcher.pending_events("deepseek", "news_chat")), 2)
        self.assertEqual(len(dispatcher.pending_events("deepseek", "world_reactions")), 2)

    def test_duplicate_state_refresh_does_not_duplicate_events(self):
        dispatcher.dispatch_state_events(self.state)
        result = dispatcher.dispatch_state_events(self.state)
        self.assertEqual(result["accepted"], 0)
        self.assertEqual(result["duplicates"], 6)

    def test_private_event_prose_is_never_queued(self):
        dispatcher.dispatch_state_events(self.state)
        queued = dispatcher.pending_events("deepseek", "news_chat")
        encoded = repr(queued)
        self.assertNotIn("private title", encoded)
        self.assertNotIn("private details", encoded)
        self.assertNotIn("military", encoded)

    def test_private_and_session_linked_events_never_enter_ai_queues(self):
        self.state["conversation_sessions"] = [
            {"id": "SESSION-PRIVATE", "visibility_mode": "confidential"},
            {"id": "SESSION-PUBLIC", "visibility_mode": "public"},
        ]
        self.state["game_events"].extend([
            {"id": "EV-PRIVATE", "category": "diplomacy",
             "visibility_mode": "private", "country": "Japan"},
            {"id": "EV-NESTED-PRIVATE", "category": "trade",
             "details": {"visibility_mode": "محرمانه"}, "country": "France"},
            {"id": "EV-SESSION-PRIVATE", "category": "political",
             "linked_session_id": "SESSION-PRIVATE", "country": "Germany"},
            {"id": "EV-SESSION-MISSING", "category": "trade",
             "linked_session_id": "SESSION-MISSING", "country": "Italy"},
            {"id": "EV-SESSION-PUBLIC", "category": "trade",
             "linked_session_id": "SESSION-PUBLIC", "country": "Spain"},
        ])

        result = dispatcher.dispatch_state_events(self.state)
        self.assertEqual(result["accepted"], 9)
        queued = []
        for role in ("diplomacy", "world_reactions", "news_chat"):
            queued.extend(dispatcher.pending_events("deepseek", role))
        event_ids = set(item["event"]["event_id"] for item in queued)
        self.assertIn("EV-SESSION-PUBLIC", event_ids)
        self.assertNotIn("EV-PRIVATE", event_ids)
        self.assertNotIn("EV-NESTED-PRIVATE", event_ids)
        self.assertNotIn("EV-SESSION-PRIVATE", event_ids)
        self.assertNotIn("EV-SESSION-MISSING", event_ids)

    def test_role_isolation_and_acknowledgement(self):
        dispatcher.dispatch_state_events(self.state)
        item = dispatcher.pending_events("deepseek", "diplomacy")[0]
        self.assertFalse(dispatcher.acknowledge_event(
            "deepseek", "news_chat", item["dispatch_id"]))
        self.assertTrue(dispatcher.acknowledge_event(
            "deepseek", "diplomacy", item["dispatch_id"]))
        self.assertEqual(len(dispatcher.pending_events("deepseek", "diplomacy")), 1)

    def test_unknown_provider_role_and_invalid_state_are_safe(self):
        self.assertEqual(dispatcher.dispatch_state_events(None)["accepted"], 0)
        self.assertEqual(dispatcher.pending_events("openai", "diplomacy"), [])
        self.assertFalse(dispatcher.acknowledge_event(
            "deepseek", "diplomacy", "missing", "invalid"))


if __name__ == "__main__":
    unittest.main()
