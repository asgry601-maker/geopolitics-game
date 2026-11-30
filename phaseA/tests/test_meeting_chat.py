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
        "world": {"ایران": {}, "آلمان": {}, "فرانسه": {}, "اسپانیا": {}},
        "conversation_sessions": [{
            "id": "CONV-000001",
            "participants": ["ایران", "آلمان", "اسپانیا"],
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

    def test_chat_read_allowlists_message_fields_and_validates_sender(self):
        state = make_state()
        state["conversation_sessions"][0]["messages"] = [
            {
                "id": "safe-1", "sender_country": "ایران",
                "body": "پیام قابل نمایش", "date": "2026-11-05",
                "sequence": 1, "prompt": "private system prompt",
                "provider_payload": {"secret": "must not leak"},
            },
            {
                "id": "forged-1", "sender_country": "فرانسه",
                "body": "فرستنده خارج از نشست",
            },
            "malformed-message",
        ]
        thread = geopolitics.get_conversation_messages(
            state, "CONV-000001", "آلمان")
        self.assertEqual(len(thread["messages"]), 1)
        self.assertEqual(thread["messages"][0]["body"], "پیام قابل نمایش")
        self.assertEqual(
            set(thread["messages"][0]),
            {"id", "sender_country", "body", "date", "sequence"})
        self.assertNotIn("private system prompt", repr(thread))
        self.assertNotIn("must not leak", repr(thread))

    def test_dashboard_session_snapshot_hides_threads_context_and_nonparticipant_sessions(self):
        state = make_state()
        session = state["conversation_sessions"][0]
        session["context"] = {"private_negotiation_notes": "secret context"}
        session["messages"] = [{
            "id": "secret-message", "sender_country": "ایران",
            "body": "متن محرمانه نشست",
        }]
        state["conversation_sessions"].append({
            "id": "OTHER-SESSION", "participants": ["آلمان"],
            "topic": "جلسه دیگر", "messages": [{"body": "نباید دیده شود"}],
        })
        snapshot = geopolitics.public_conversation_session_snapshot(state, "ایران")
        self.assertEqual(len(snapshot), 1)
        self.assertEqual(snapshot[0]["id"], "CONV-000001")
        self.assertEqual(snapshot[0]["visibility_mode"], "confidential")
        self.assertNotIn("messages", snapshot[0])
        self.assertNotIn("context", snapshot[0])
        self.assertNotIn("private_negotiation_notes", str(snapshot[0]))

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


    def test_append_uses_existing_message_sequence_when_counter_is_missing(self):
        state = make_state()
        session = state["conversation_sessions"][0]
        session["messages"] = [{
            "id": "CONV-000001-M0007",
            "sender_country": "ایران",
            "body": "پیام قبلی",
            "date": "2026-11-29",
            "sequence": 7,
        }]
        session.pop("message_sequence", None)
        result = geopolitics.append_conversation_message(
            state, "CONV-000001", "ایران", "پیام بعدی")
        self.assertEqual(result["message"]["sequence"], 8)
        self.assertEqual(result["message"]["id"], "CONV-000001-M0008")

    def test_multiple_ai_replies_can_follow_same_player_message(self):
        state = make_state()
        first = geopolitics.append_conversation_message(
            state, "CONV-000001", "ایران", "پیشنهاد مشترک")["message"]
        geopolitics.append_conversation_message(
            state, "CONV-000001", "آلمان", "پاسخ آلمان")
        self.assertTrue(geopolitics.is_current_player_chat_message(
            state["conversation_sessions"][0], first["id"], "ایران"))
        geopolitics.append_conversation_message(
            state, "CONV-000001", "اسپانیا", "پاسخ اسپانیا")
        self.assertTrue(geopolitics.is_current_player_chat_message(
            state["conversation_sessions"][0], first["id"], "ایران"))

    def test_new_player_message_supersedes_older_ai_reply_turn(self):
        state = make_state()
        first = geopolitics.append_conversation_message(
            state, "CONV-000001", "ایران", "پیام اول")["message"]
        geopolitics.append_conversation_message(
            state, "CONV-000001", "آلمان", "پاسخ")
        geopolitics.append_conversation_message(
            state, "CONV-000001", "ایران", "پیام دوم")
        self.assertFalse(geopolitics.is_current_player_chat_message(
            state["conversation_sessions"][0], first["id"], "ایران"))

    def test_ai_message_cannot_be_used_as_player_turn_anchor(self):
        state = make_state()
        ai_message = geopolitics.append_conversation_message(
            state, "CONV-000001", "آلمان", "پاسخ")["message"]
        self.assertFalse(geopolitics.is_current_player_chat_message(
            state["conversation_sessions"][0], ai_message["id"], "ایران"))

    def test_duplicate_session_id_fails_closed(self):
        state = make_state()
        state["conversation_sessions"].append(dict(
            state["conversation_sessions"][0]))
        with self.assertRaises(ValueError):
            geopolitics.append_conversation_message(
                state, "CONV-000001", "ایران", "سلام")


if __name__ == "__main__":
    unittest.main()
