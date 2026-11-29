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

    def test_agreement_proposal_status_is_mirrored_to_linked_session(self):
        session = {
            "id": "CONV-000010",
            "participants": ["Iran", "France"],
            "meeting_status": "pending_ai_acceptance",
        }
        state = {
            "player": "Iran",
            "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}},
            "conversation_sessions": [session],
            "agreement_sequence": 0,
            "agreement_proposals": [],
            "agreement_history": [],
        }
        created = geopolitics.submit_agreement_proposal(
            state, "pact", ["Iran", "France"], conversation_id=session["id"])
        self.assertEqual(session["agreement_proposal_id"], created["proposal"]["id"])
        self.assertEqual(session["agreement_status"], "pending")
        self.assertEqual(session["meeting_status"], "pending_ai_acceptance")

    def test_rejected_agreement_updates_link_without_rejecting_meeting(self):
        session = {
            "id": "CONV-000011",
            "participants": ["Iran", "France"],
            "meeting_status": "confirmed",
        }
        proposal = {
            "id": "AGR-000011", "kind": "pact", "pact_type": "trade",
            "parties": ["France", "Iran"], "initiator": "France",
            "status": "pending", "accepted_by": ["France"], "rejected_by": [],
            "conversation_id": session["id"], "terms": {},
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}},
            "conversation_sessions": [session],
            "agreement_proposals": [proposal], "agreement_history": [],
            "agreement_sequence": 11, "pact_records": [], "alliance_records": [],
            "pacts": [], "allies": [],
        }
        geopolitics.decide_agreement_proposal(state, proposal["id"], "reject")
        self.assertEqual(session["agreement_status"], "rejected")
        self.assertEqual(session["meeting_status"], "confirmed")
        self.assertEqual(proposal["status"], "rejected")

    def test_accepted_agreement_updates_linked_session(self):
        session = {
            "id": "CONV-000012",
            "participants": ["Iran", "France"],
            "meeting_status": "confirmed",
        }
        proposal = {
            "id": "AGR-000012", "kind": "pact", "pact_type": "trade",
            "parties": ["France", "Iran"], "initiator": "France",
            "status": "pending", "accepted_by": ["France"], "rejected_by": [],
            "conversation_id": session["id"], "terms": {},
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}},
            "conversation_sessions": [session],
            "agreement_proposals": [proposal], "agreement_history": [],
            "agreement_sequence": 12, "pact_records": [], "alliance_records": [],
            "pacts": [], "allies": [],
        }
        geopolitics.decide_agreement_proposal(state, proposal["id"], "accept")
        self.assertEqual(session["agreement_status"], "accepted")
        self.assertEqual(session["meeting_status"], "confirmed")
        self.assertEqual(proposal["status"], "accepted")
