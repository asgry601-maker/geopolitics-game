# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import os
import sys
import unittest

ENGINE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "engine"))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import geopolitics


def make_state():
    return {
        "game_date": "2026-11-30",
        "player": "ایران",
        "live_ai_active": True,
        "world": {"ایران": {}, "آلمان": {}, "فرانسه": {}},
        "conversation_sessions": [{
            "id": "CONV-000001",
            "participants": ["ایران", "آلمان"],
            "topic": "همکاری اقتصادی",
            "visibility_mode": "confidential",
            "meeting_status": "due",
            "chat_enabled": True,
            "messages": [],
        }],
    }


class MeetingChatTests(unittest.TestCase):
    def test_participant_can_append_message_to_active_meeting(self):
        state = make_state()
        result = geopolitics.append_conversation_message(
            state, "CONV-000001", "ایران", "پیشنهاد می‌کنیم گفت‌وگو را آغاز کنیم.")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"]["sender_country"], "ایران")
        self.assertEqual(result["message"]["sequence"], 1)
        thread = geopolitics.get_conversation_messages(
            state, "CONV-000001", "آلمان")
        self.assertEqual(len(thread["messages"]), 1)
        self.assertEqual(thread["visibility_mode"], "confidential")

    def test_non_participant_cannot_read_or_write_thread(self):
        state = make_state()
        with self.assertRaises(ValueError):
            geopolitics.append_conversation_message(
                state, "CONV-000001", "فرانسه", "سلام")
        with self.assertRaises(ValueError):
            geopolitics.get_conversation_messages(
                state, "CONV-000001", "فرانسه")

    def test_chat_stays_locked_before_meeting_is_due(self):
        state = make_state()
        session = state["conversation_sessions"][0]
        session["meeting_status"] = "confirmed"
        session["chat_enabled"] = False
        with self.assertRaises(ValueError):
            geopolitics.append_conversation_message(
                state, "CONV-000001", "ایران", "سلام")

    def test_chat_stays_locked_when_live_ai_is_disabled(self):
        state = make_state()
        state["live_ai_active"] = False
        with self.assertRaises(ValueError):
            geopolitics.append_conversation_message(
                state, "CONV-000001", "ایران", "سلام")

    def test_empty_or_oversized_message_is_rejected(self):
        state = make_state()
        with self.assertRaises(ValueError):
            geopolitics.append_conversation_message(
                state, "CONV-000001", "ایران", "   ")
        with self.assertRaises(ValueError):
            geopolitics.append_conversation_message(
                state, "CONV-000001", "ایران", "x" * 2001)

    def test_duplicate_session_id_fails_closed(self):
        state = make_state()
        state["conversation_sessions"].append(dict(
            state["conversation_sessions"][0]))
        with self.assertRaises(ValueError):
            geopolitics.append_conversation_message(
                state, "CONV-000001", "ایران", "سلام")


if __name__ == "__main__":
    unittest.main()
