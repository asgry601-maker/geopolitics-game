# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import os
import sys
import unittest

ENGINE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "engine"))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import geopolitics


class CalendarMeetingLifecycleTests(unittest.TestCase):
    def test_pending_session_remains_pending_without_calendar_event(self):
        state = {
            "game_date": "2026-11-29",
            "live_ai_active": True,
            "conversation_sessions": [{
                "id": "CONV-000001", "meeting_status": "pending_ai_acceptance",
                "chat_enabled": False, "live_ai_status": "locked_until_phase_f",
            }],
            "calendar_events": [],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(state["conversation_sessions"][0]["meeting_status"],
                         "pending_ai_acceptance")
        self.assertEqual(state["calendar_events"], [])

    def test_stale_event_is_cancelled_for_rejected_session(self):
        session = {
            "id": "CONV-000002", "meeting_status": "rejected",
            "chat_enabled": True, "live_ai_status": "ready",
        }
        event = {
            "id": "CAL-000001", "linked_session_id": session["id"],
            "due_date": "2026-11-30", "status": "scheduled", "days_remaining": 1,
        }
        state = {
            "game_date": "2026-11-29", "live_ai_active": True,
            "conversation_sessions": [session], "calendar_events": [event],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(event["status"], "cancelled")
        self.assertIsNone(event["days_remaining"])
        self.assertEqual(session["meeting_status"], "rejected")
        self.assertFalse(session["chat_enabled"])
        self.assertEqual(session["live_ai_status"], "locked_until_phase_f")

    def test_confirmed_meeting_becomes_due_on_calendar_date(self):
        session = {
            "id": "CONV-000003", "meeting_status": "confirmed",
            "chat_enabled": False, "live_ai_status": "locked_until_phase_f",
        }
        event = {
            "id": "CAL-000002", "linked_session_id": session["id"],
            "due_date": "2026-11-30", "status": "scheduled", "days_remaining": 1,
        }
        state = {
            "game_date": "2026-11-30", "live_ai_active": True,
            "conversation_sessions": [session], "calendar_events": [event],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(event["status"], "due")
        self.assertEqual(session["meeting_status"], "due")
        self.assertTrue(session["chat_enabled"])
        self.assertEqual(session["live_ai_status"], "ready")
