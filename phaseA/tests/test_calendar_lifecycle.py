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

    def test_orphaned_linked_calendar_event_is_cancelled(self):
        event = {
            "id": "CAL-000099", "linked_session_id": "CONV-MISSING",
            "due_date": "2026-11-30", "status": "scheduled", "days_remaining": 1,
        }
        state = {
            "game_date": "2026-11-29", "live_ai_active": True,
            "conversation_sessions": [], "calendar_events": [event],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(event["status"], "cancelled")
        self.assertIsNone(event["days_remaining"])
        self.assertEqual(event["cancel_reason"], "linked_session_missing")

    def test_duplicate_calendar_events_for_one_session_are_cancelled(self):
        session = {
            "id": "CONV-DUP-001", "meeting_status": "confirmed",
            "chat_enabled": True, "live_ai_status": "ready",
        }
        events = [
            {"id": "CAL-DUP-001", "linked_session_id": session["id"],
             "due_date": "2026-12-01", "status": "scheduled", "days_remaining": 1},
            {"id": "CAL-DUP-002", "linked_session_id": session["id"],
             "due_date": "2026-12-02", "status": "scheduled", "days_remaining": 2},
        ]
        state = {
            "game_date": "2026-11-30", "live_ai_active": True,
            "conversation_sessions": [session], "calendar_events": events,
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual([event["status"] for event in events], ["cancelled", "cancelled"])
        self.assertEqual(
            [event["cancel_reason"] for event in events],
            ["duplicate_linked_session_events", "duplicate_linked_session_events"])
        self.assertFalse(session["chat_enabled"])
        self.assertEqual(session["live_ai_status"], "locked_until_phase_f")

    def test_duplicate_session_ids_fail_closed_for_linked_event(self):
        first = {"id": "CONV-DUP-002", "meeting_status": "confirmed", "chat_enabled": True}
        second = {"id": "CONV-DUP-002", "meeting_status": "confirmed", "chat_enabled": True}
        event = {"id": "CAL-DUP-003", "linked_session_id": "CONV-DUP-002",
                 "due_date": "2026-12-01", "status": "scheduled", "days_remaining": 1}
        state = {
            "game_date": "2026-11-30", "live_ai_active": True,
            "conversation_sessions": [first, second], "calendar_events": [event],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(event["status"], "cancelled")
        self.assertEqual(event["cancel_reason"], "duplicate_linked_session_id")
        self.assertFalse(first["chat_enabled"])
        self.assertFalse(second["chat_enabled"])

    def test_invalid_calendar_date_does_not_activate_linked_chat(self):
        session = {
            "id": "CONV-000098", "meeting_status": "confirmed",
            "chat_enabled": True, "live_ai_status": "ready",
        }
        event = {
            "id": "CAL-000098", "linked_session_id": session["id"],
            "due_date": "2026-11-31", "status": "scheduled", "days_remaining": 1,
        }
        state = {
            "game_date": "2026-11-29", "live_ai_active": True,
            "conversation_sessions": [session], "calendar_events": [event],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(event["status"], "invalid")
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

    def test_agreement_status_is_mirrored_to_existing_calendar_event(self):
        session = {
            "id": "CONV-000030", "participants": ["Iran", "France"],
            "meeting_status": "confirmed", "calendar_event_id": "CAL-000030",
        }
        event = {
            "id": "CAL-000030", "linked_session_id": session["id"],
            "due_date": "2026-12-01", "status": "scheduled",
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}},
            "conversation_sessions": [session], "calendar_events": [event],
            "agreement_sequence": 30, "agreement_proposals": [],
            "agreement_history": [], "pact_records": [], "alliance_records": [],
            "pacts": [], "allies": [],
        }
        created = geopolitics.submit_agreement_proposal(
            state, "pact", ["Iran", "France"], conversation_id=session["id"])
        proposal = created["proposal"]
        self.assertEqual(event["agreement_proposal_id"], proposal["id"])
        self.assertEqual(event["agreement_status"], "pending")
        geopolitics.record_ai_agreement_decision(
            state, proposal["id"], "France", "accept")
        self.assertEqual(event["agreement_status"], "accepted")
        self.assertEqual(session["agreement_status"], "accepted")
        self.assertEqual(event["status"], "scheduled")

    def test_calendar_event_created_after_proposal_inherits_agreement_link(self):
        session = {
            "id": "CONV-000031", "participants": ["Iran", "France"],
            "meeting_status": "confirmed", "meeting_date": "2026-12-01",
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}},
            "conversation_sessions": [session], "calendar_events": [],
            "calendar_sequence": 0, "agreement_sequence": 31,
            "agreement_proposals": [], "agreement_history": [],
        }
        created = geopolitics.submit_agreement_proposal(
            state, "pact", ["Iran", "France"], conversation_id=session["id"])
        event = geopolitics.register_calendar_item(
            state, "Negotiation", "2026-12-01", category="meeting",
            linked_session_id=session["id"], participants=session["participants"])
        self.assertEqual(event["agreement_proposal_id"], created["proposal"]["id"])
        self.assertEqual(event["agreement_status"], "pending")

    def test_reschedule_cancels_old_event_and_requires_new_acceptance(self):
        session = {
            "id": "CONV-000040", "participants": ["Iran", "France"],
            "meeting_status": "confirmed", "meeting_date": "2026-12-01",
            "meeting_accepted_by": ["Iran", "France"], "calendar_event_id": "CAL-000040",
            "chat_enabled": True, "live_ai_status": "ready",
        }
        event = {"id": "CAL-000040", "linked_session_id": session["id"],
                 "due_date": "2026-12-01", "status": "scheduled", "days_remaining": 2}
        state = {"player": "Iran", "game_date": "2026-11-29",
                 "conversation_sessions": [session], "calendar_events": [event]}
        result = geopolitics.reschedule_conversation_meeting(
            state, session["id"], "2026-12-05", actor_country="Iran")
        self.assertEqual(result["session"]["meeting_date"], "2026-12-05")
        self.assertEqual(session["meeting_status"], "pending_ai_acceptance")
        self.assertEqual(session["meeting_accepted_by"], ["Iran"])
        self.assertEqual(event["status"], "cancelled")
        self.assertIsNone(event["days_remaining"])
        self.assertFalse(session["chat_enabled"])

    def test_cancel_meeting_cancels_event_but_preserves_agreement(self):
        session = {"id": "CONV-000041", "meeting_status": "due",
                   "calendar_event_id": "CAL-000041", "agreement_status": "pending",
                   "agreement_proposal_id": "AGR-000041", "chat_enabled": True}
        event = {"id": "CAL-000041", "linked_session_id": session["id"],
                 "due_date": "2026-11-29", "status": "due", "days_remaining": 0}
        state = {"player": "Iran", "game_date": "2026-11-29",
                 "conversation_sessions": [session], "calendar_events": [event]}
        geopolitics.cancel_conversation_meeting(
            state, session["id"], actor_country="Iran")
        self.assertEqual(session["meeting_status"], "cancelled")
        self.assertEqual(event["status"], "cancelled")
        self.assertEqual(session["agreement_status"], "pending")
        self.assertEqual(session["agreement_proposal_id"], "AGR-000041")
        self.assertFalse(session["chat_enabled"])

    def test_meeting_party_cannot_change_or_repeat_final_decision(self):
        session = {
            "id": "CONV-MEETING-DECISION-LOCK",
            "participants": ["Iran", "France", "Japan"],
            "meeting_status": "pending_ai_acceptance",
            "meeting_date": "2026-12-05",
            "meeting_proposed_by": "Iran",
            "meeting_accepted_by": ["Iran"],
            "meeting_party_decisions": {
                "Iran": {"decision": "accept", "date": "2026-11-29", "source": "player"}
            },
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29", "live_ai_active": True,
            "conversation_sessions": [session], "calendar_events": [],
            "calendar_sequence": 0,
        }
        first = geopolitics.decide_conversation_meeting(
            state, session["id"], "accept", actor_country="France")
        self.assertFalse(first.get("duplicate", False))
        replay = geopolitics.decide_conversation_meeting(
            state, session["id"], "accept", actor_country="France")
        self.assertTrue(replay.get("duplicate", False))
        with self.assertRaises(ValueError):
            geopolitics.decide_conversation_meeting(
                state, session["id"], "reject", actor_country="France")
        self.assertEqual(session["meeting_accepted_by"].count("France"), 1)
        self.assertEqual(session["meeting_party_decisions"]["France"]["decision"], "accept")

    def test_meeting_records_each_party_acceptance_and_response_date(self):
        session = {
            "id": "CONV-000043", "participants": ["Iran", "France", "Japan"],
            "meeting_status": "pending_ai_acceptance", "meeting_date": "2026-12-05",
            "meeting_accepted_by": ["Iran"],
            "meeting_party_decisions": {
                "Iran": {"decision": "accept", "date": "2026-11-29", "source": "player"}
            },
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29", "live_ai_active": True,
            "conversation_sessions": [session], "calendar_events": [],
        }
        first = geopolitics.decide_conversation_meeting(
            state, session["id"], "accept", actor_country="France")
        self.assertFalse(first.get("confirmed", False))
        self.assertEqual(session["meeting_party_decisions"]["France"]["decision"], "accept")
        self.assertEqual(session["meeting_party_decisions"]["France"]["date"], "2026-11-29")
        state["game_date"] = "2026-11-30"
        geopolitics.decide_conversation_meeting(
            state, session["id"], "reject", actor_country="Japan")
        self.assertEqual(session["meeting_status"], "rejected")
        self.assertEqual(session["meeting_party_decisions"]["Japan"]["decision"], "reject")
        self.assertEqual(session["meeting_party_decisions"]["Japan"]["date"], "2026-11-30")

    def test_reschedule_rejects_past_or_current_date(self):
        session = {"id": "CONV-000042", "meeting_status": "confirmed"}
        state = {"player": "Iran", "game_date": "2026-11-29",
                 "conversation_sessions": [session], "calendar_events": []}
        with self.assertRaises(ValueError):
            geopolitics.reschedule_conversation_meeting(
                state, session["id"], "2026-11-29", actor_country="Iran")


    def _multilateral_agreement_state(self):
        proposal = {
            "id": "AGR-000020", "kind": "pact", "pact_type": "trade",
            "parties": ["Iran", "France", "Japan"], "initiator": "Iran",
            "status": "pending", "accepted_by": ["Iran"], "rejected_by": [],
            "conversation_id": None, "terms": {},
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}, "Japan": {}, "Brazil": {}},
            "agreement_proposals": [proposal], "agreement_history": [],
            "agreement_sequence": 20, "pact_records": [], "alliance_records": [],
            "pacts": [], "allies": [],
        }
        return state, proposal

    def test_multilateral_agreement_waits_for_every_party(self):
        state, proposal = self._multilateral_agreement_state()
        geopolitics.record_ai_agreement_decision(state, proposal["id"], "France", "accept")
        self.assertEqual(proposal["status"], "pending")
        self.assertEqual(state["pact_records"], [])
        geopolitics.record_ai_agreement_decision(state, proposal["id"], "Japan", "accept")
        self.assertEqual(proposal["status"], "accepted")
        self.assertEqual(len(state["pact_records"]), 1)
        self.assertEqual(set(state["pact_records"][0]["members"]), set(["Iran", "France", "Japan"]))

    def test_multilateral_rejection_prevents_activation(self):
        state, proposal = self._multilateral_agreement_state()
        geopolitics.record_ai_agreement_decision(state, proposal["id"], "France", "accept")
        geopolitics.record_ai_agreement_decision(state, proposal["id"], "Japan", "reject")
        self.assertEqual(proposal["status"], "rejected")
        self.assertEqual(state["pact_records"], [])
        self.assertEqual(proposal["rejected_by"], ["Japan"])

    def test_multilateral_duplicate_response_is_idempotent(self):
        state, proposal = self._multilateral_agreement_state()
        geopolitics.record_ai_agreement_decision(state, proposal["id"], "France", "accept", "yes")
        replay = geopolitics.record_ai_agreement_decision(state, proposal["id"], "France", "accept", "yes")
        self.assertTrue(replay["duplicate"])
        self.assertEqual(proposal["accepted_by"].count("France"), 1)

    def test_multilateral_rejects_non_party_and_wrong_requester(self):
        state, proposal = self._multilateral_agreement_state()
        with self.assertRaises(ValueError):
            geopolitics.record_ai_agreement_decision(state, proposal["id"], "Brazil", "accept")
        with self.assertRaises(ValueError):
            geopolitics.record_ai_agreement_decision(state, proposal["id"], "France", "accept", requesting_country="Brazil")
        self.assertEqual(proposal["accepted_by"], ["Iran"])
        self.assertEqual(proposal["status"], "pending")

    def test_multilateral_ai_replay_remains_idempotent_after_another_party_responds(self):
        state, proposal = self._multilateral_agreement_state()
        first = geopolitics.record_ai_agreement_decision(
            state, proposal["id"], "France", "accept", "France agrees.")
        self.assertFalse(first.get("duplicate", False))
        geopolitics.record_ai_agreement_decision(
            state, proposal["id"], "Japan", "accept", "Japan agrees.")
        replay = geopolitics.record_ai_agreement_decision(
            state, proposal["id"], "France", "accept", "France agrees.")
        self.assertTrue(replay["duplicate"])
        self.assertEqual(proposal["status"], "accepted")
        self.assertEqual(len(state["pact_records"]), 1)

    def test_agreement_sync_skips_cancelled_and_ambiguous_calendar_events(self):
        session = {
            "id": "CONV-000050", "participants": ["Iran", "France"],
            "meeting_status": "confirmed", "calendar_event_id": "CAL-000050",
        }
        cancelled = {
            "id": "CAL-000050", "linked_session_id": session["id"],
            "status": "cancelled", "agreement_status": "stale",
        }
        active_duplicate = {
            "id": "CAL-000051", "linked_session_id": session["id"],
            "status": "scheduled", "agreement_status": "stale",
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}},
            "conversation_sessions": [session],
            "calendar_events": [cancelled, active_duplicate],
            "agreement_sequence": 50, "agreement_proposals": [],
            "agreement_history": [],
        }
        created = geopolitics.submit_agreement_proposal(
            state, "pact", ["Iran", "France"], conversation_id=session["id"])
        proposal = created["proposal"]
        self.assertEqual(session["agreement_status"], "pending")
        self.assertEqual(cancelled["agreement_status"], "stale")
        self.assertEqual(active_duplicate["agreement_status"], "stale")

    def test_rescheduled_meeting_keeps_agreement_and_links_only_new_event(self):
        session = {
            "id": "CONV-000052", "participants": ["Iran", "France"],
            "meeting_status": "confirmed", "meeting_date": "2026-12-01",
            "meeting_accepted_by": ["Iran", "France"],
            "calendar_event_id": "CAL-000052",
            "agreement_proposal_id": "AGR-000052",
            "agreement_status": "pending",
        }
        old_event = {
            "id": "CAL-000052", "linked_session_id": session["id"],
            "due_date": "2026-12-01", "status": "scheduled",
        }
        proposal = {
            "id": "AGR-000052", "kind": "pact", "pact_type": "trade",
            "parties": ["Iran", "France"], "initiator": "Iran",
            "status": "pending", "accepted_by": ["Iran"], "rejected_by": [],
            "conversation_id": session["id"], "updated_date": "2026-11-29",
            "terms": {},
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "conversation_sessions": [session], "calendar_events": [old_event],
            "agreement_proposals": [proposal], "agreement_history": [],
        }
        geopolitics.reschedule_conversation_meeting(
            state, session["id"], "2026-12-05", actor_country="Iran")
        self.assertEqual(session["agreement_proposal_id"], proposal["id"])
        self.assertEqual(session["agreement_status"], "pending")
        self.assertEqual(old_event["status"], "cancelled")
        self.assertNotIn("agreement_proposal_id", old_event)

        geopolitics._refresh_calendar(state)
        self.assertEqual(session["meeting_status"], "pending_ai_acceptance")
        self.assertFalse(session["chat_enabled"])

        session["meeting_status"] = "confirmed"
        session["meeting_accepted_by"] = ["Iran", "France"]
        new_event = geopolitics.register_calendar_item(
            state, "نشست جدید", "2026-12-05", category="meeting",
            linked_session_id=session["id"], participants=session["participants"])
        session["calendar_event_id"] = new_event["id"]
        geopolitics._sync_agreement_calendar_link(state, proposal)
        self.assertEqual(new_event["agreement_proposal_id"], proposal["id"])
        self.assertEqual(new_event["agreement_status"], "pending")
        self.assertNotIn("agreement_proposal_id", old_event)
        self.assertEqual(session["meeting_status"], "confirmed")
        self.assertFalse(session.get("chat_enabled", False))

    def test_calendar_refresh_mirrors_agreement_without_activating_meeting(self):
        session = {
            "id": "CONV-000053", "participants": ["Iran", "France"],
            "meeting_status": "confirmed", "calendar_event_id": "CAL-000053",
            "chat_enabled": False, "live_ai_status": "locked_until_phase_f",
        }
        event = {
            "id": "CAL-000053", "linked_session_id": session["id"],
            "due_date": "2026-12-10", "status": "scheduled",
        }
        proposal = {
            "id": "AGR-000053", "conversation_id": session["id"],
            "status": "accepted", "updated_date": "2026-11-30",
        }
        state = {
            "game_date": "2026-11-30", "live_ai_active": False,
            "conversation_sessions": [session], "calendar_events": [event],
            "agreement_proposals": [proposal],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(session["agreement_status"], "accepted")
        self.assertEqual(event["agreement_status"], "accepted")
        self.assertEqual(session["meeting_status"], "confirmed")
        self.assertFalse(session["chat_enabled"])
        self.assertEqual(session["live_ai_status"], "locked_until_phase_f")

    def test_agreement_decision_does_not_mutate_ambiguous_duplicate_sessions(self):
        session = {
            "id": "CONV-AMBIGUOUS-DECISION",
            "participants": ["Iran", "France"],
            "meeting_status": "confirmed",
        }
        duplicate = dict(session)
        proposal = {
            "id": "AGR-AMBIGUOUS-DECISION", "kind": "pact",
            "pact_type": "trade", "parties": ["Iran", "France"],
            "initiator": "Iran", "status": "pending",
            "accepted_by": ["Iran"], "rejected_by": [],
            "conversation_id": session["id"], "terms": {},
        }
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "conversation_sessions": [session, duplicate],
            "agreement_proposals": [proposal], "agreement_history": [],
            "agreement_sequence": 1, "pact_records": [], "alliance_records": [],
            "pacts": [], "allies": [],
        }
        self.assertIsNone(geopolitics.get_conversation_session(
            state, "CONV-AMBIGUOUS-DECISION"))
        geopolitics.record_ai_agreement_decision(
            state, proposal["id"], "France", "accept")
        self.assertEqual(proposal["status"], "accepted")
        self.assertNotIn("agreement_status", session)
        self.assertNotIn("agreement_status", duplicate)

    def test_calendar_refresh_ignores_invalid_events_when_counting_active_links(self):
        session = {
            "id": "CONV-INVALID-PLUS-ACTIVE",
            "participants": ["Iran", "France"],
            "meeting_status": "confirmed",
            "calendar_event_id": "CAL-ACTIVE",
            "chat_enabled": False,
        }
        invalid = {
            "id": "CAL-INVALID", "linked_session_id": session["id"],
            "due_date": "2026-11-31", "status": "invalid",
        }
        active = {
            "id": "CAL-ACTIVE", "linked_session_id": session["id"],
            "due_date": "2026-12-05", "status": "scheduled",
        }
        state = {
            "game_date": "2026-11-29", "live_ai_active": False,
            "conversation_sessions": [session],
            "calendar_events": [invalid, active],
            "agreement_proposals": [],
        }
        geopolitics._refresh_calendar(state)
        self.assertEqual(invalid["status"], "invalid")
        self.assertEqual(active["status"], "scheduled")
        self.assertEqual(active["days_remaining"], 6)
        self.assertEqual(session["meeting_status"], "confirmed")

    def test_agreement_proposal_rejects_ambiguous_duplicate_session_ids(self):
        session = {
            "id": "CONV-DUPLICATE", "participants": ["Iran", "France"],
            "meeting_status": "confirmed",
        }
        duplicate = dict(session)
        state = {
            "player": "Iran", "game_date": "2026-11-29",
            "world": {"Iran": {}, "France": {}},
            "conversation_sessions": [session, duplicate],
            "calendar_events": [], "agreement_sequence": 0,
            "agreement_proposals": [], "agreement_history": [],
        }
        with self.assertRaises(ValueError):
            geopolitics.submit_agreement_proposal(
                state, "pact", ["Iran", "France"],
                conversation_id="CONV-DUPLICATE")
        self.assertEqual(state["agreement_proposals"], [])
        self.assertNotIn("agreement_proposal_id", session)

    def test_register_calendar_item_fails_closed_on_duplicate_active_events(self):
        session = {
            "id": "CONV-DUP-EVENT", "participants": ["Iran", "France"],
            "meeting_status": "confirmed", "chat_enabled": True,
        }
        first = {
            "id": "CAL-DUP-1", "linked_session_id": session["id"],
            "due_date": "2026-12-01", "status": "scheduled",
        }
        second = {
            "id": "CAL-DUP-2", "linked_session_id": session["id"],
            "due_date": "2026-12-01", "status": "scheduled",
        }
        state = {
            "game_date": "2026-11-29", "conversation_sessions": [session],
            "calendar_events": [first, second], "calendar_sequence": 2,
            "agreement_proposals": [],
        }
        with self.assertRaises(ValueError):
            geopolitics.register_calendar_item(
                state, "نشست", "2026-12-01", category="meeting",
                linked_session_id=session["id"])
        self.assertEqual(first["status"], "cancelled")
        self.assertEqual(second["status"], "cancelled")
        self.assertFalse(session["chat_enabled"])
        self.assertEqual(session["live_ai_status"], "locked_until_phase_f")

