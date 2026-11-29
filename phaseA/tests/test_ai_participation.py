# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import copy
import unittest

import ai_participation


class AbstractParticipationLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "player": "Iran",
            "world": {"Iran": {}, "France": {}, "Japan": {}, "Brazil": {}},
            "game_date": "2026-11-29",
            "at_war": ["Iran", "France"],
        }

    def test_player_can_create_pending_diplomatic_invitation(self):
        before_wars = copy.deepcopy(self.state["at_war"])
        result = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")
        self.assertTrue(result["ok"])
        self.assertEqual(result["proposal"]["status"], "pending")
        self.assertEqual(self.state["at_war"], before_wars)

    def test_duplicate_pending_invitation_is_rejected(self):
        ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")
        with self.assertRaises(ValueError):
            ai_participation.create_invitation(
                self.state, "Iran", "Japan", origin="player")

    def test_only_recipient_can_accept_or_decline(self):
        proposal = ai_participation.create_invitation(
            self.state, "France", "Iran", origin="ai")["proposal"]
        with self.assertRaises(ValueError):
            ai_participation.decide_invitation(
                self.state, proposal["id"], "Japan", "accept")
        result = ai_participation.decide_invitation(
            self.state, proposal["id"], "Iran", "accept")
        self.assertEqual(result["proposal"]["status"], "accepted")
        self.assertEqual(self.state["at_war"], ["Iran", "France"])

    def test_decision_is_final_and_invalid_values_are_rejected(self):
        proposal = ai_participation.create_invitation(
            self.state, "France", "Iran", origin="ai")["proposal"]
        with self.assertRaises(ValueError):
            ai_participation.decide_invitation(
                self.state, proposal["id"], "Iran", "launch")
        ai_participation.decide_invitation(
            self.state, proposal["id"], "Iran", "decline")
        with self.assertRaises(ValueError):
            ai_participation.decide_invitation(
                self.state, proposal["id"], "Iran", "accept")

    def test_ai_cannot_impersonate_player(self):
        with self.assertRaises(ValueError):
            ai_participation.create_invitation(
                self.state, "Iran", "Japan", origin="ai")

    def test_public_snapshot_is_metadata_only_and_read_only(self):
        proposal = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        before = copy.deepcopy(self.state)
        snapshot = ai_participation.public_snapshot(self.state)
        self.assertEqual(snapshot[0]["id"], proposal["id"])
        self.assertNotIn("display_scope", snapshot[0])
        self.assertEqual(self.state, before)

    def test_multiple_countries_can_have_separate_invitations(self):
        first = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        second = ai_participation.create_invitation(
            self.state, "Iran", "Brazil", origin="player")["proposal"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(ai_participation.public_snapshot(self.state)), 2)

    def test_ai_diplomacy_proposal_becomes_pending_player_invitation(self):
        before_wars = copy.deepcopy(self.state["at_war"])
        payload = {
            "counterpart": "France",
            "topic": "diplomatic consultation",
            "proposal_summary": "A political request for participation.",
            "request_direction": "ai_requests_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["France"],
        }
        result = ai_participation.create_ai_invitation_from_diplomacy(
            self.state, payload)
        self.assertEqual(result["proposal"]["initiator"], "France")
        self.assertEqual(result["proposal"]["recipient"], "Iran")
        self.assertEqual(result["proposal"]["status"], "pending")
        self.assertEqual(self.state["at_war"], before_wars)

    def test_ai_diplomacy_conversion_rejects_wrong_direction_or_category(self):
        payload = {
            "counterpart": "France",
            "request_direction": "player_requests_ai",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
        }
        with self.assertRaises(ValueError):
            ai_participation.create_ai_invitation_from_diplomacy(
                self.state, payload)
        payload["request_direction"] = "ai_requests_player"
        payload["support_category"] = "political_support"
        with self.assertRaises(ValueError):
            ai_participation.create_ai_invitation_from_diplomacy(
                self.state, payload)

    def test_multilateral_ai_proposal_requires_separate_country_invites(self):
        payload = {
            "counterpart": "France",
            "request_direction": "ai_offers_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["France", "Japan"],
        }
        with self.assertRaises(ValueError):
            ai_participation.create_ai_invitation_from_diplomacy(
                self.state, payload)

    def test_ai_diplomacy_cannot_create_duplicate_pending_invite(self):
        payload = {
            "counterpart": "France",
            "request_direction": "ai_requests_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
        }
        ai_participation.create_ai_invitation_from_diplomacy(
            self.state, payload)
        with self.assertRaises(ValueError):
            ai_participation.create_ai_invitation_from_diplomacy(
                self.state, payload)


if __name__ == "__main__":
    unittest.main()
