# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import copy
import json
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
        stored = next(item for item in self.state["conflict_participation_proposals"]
                      if item["id"] == proposal["id"])
        self.assertEqual(stored["status"], "accepted")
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
        self.assertEqual(snapshot[0]["decision_by"], "")
        self.assertEqual(snapshot[0]["decision_summary"], "")
        self.assertEqual(self.state, before)

    def test_public_snapshot_exposes_safe_ai_decision_metadata(self):
        proposal = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        ai_participation.record_ai_review_decision(
            self.state, proposal["id"], "Japan", "accept",
            "Japan supports a diplomatic discussion.",
            requesting_country="Iran")
        snapshot = ai_participation.public_snapshot(self.state)[0]
        self.assertEqual(snapshot["status"], "accepted")
        self.assertEqual(snapshot["decision_by"], "Japan")
        self.assertEqual(snapshot["decision_source"], "ai_recommendation")
        self.assertEqual(snapshot["decision_summary"],
                         "Japan supports a diplomatic discussion.")
        self.assertEqual(snapshot["decision_date"], "2026-11-29")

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

    def test_multilateral_ai_proposal_creates_independent_pending_invites(self):
        before_wars = copy.deepcopy(self.state["at_war"])
        payload = {
            "counterpart": "France",
            "request_direction": "ai_offers_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["France", "Japan", "Brazil", "Japan"],
        }
        result = ai_participation.create_ai_invitations_from_diplomacy(
            self.state, payload)
        self.assertEqual(
            [item["initiator"] for item in result["proposals"]],
            ["France", "Japan", "Brazil"])
        self.assertEqual(
            [item["status"] for item in result["proposals"]],
            ["pending", "pending", "pending"])
        self.assertEqual(len(set(item["id"] for item in result["proposals"])), 3)
        self.assertEqual(self.state["at_war"], before_wars)

        # Each country has an independent decision; one acceptance does not
        # decide or mutate the status of the other invitations.
        ai_participation.decide_invitation(
            self.state, result["proposals"][0]["id"], "Iran", "accept")
        self.assertEqual(result["proposals"][1]["status"], "pending")
        stored_second = next(
            item for item in self.state["conflict_participation_proposals"]
            if item["id"] == result["proposals"][1]["id"])
        self.assertEqual(stored_second["status"], "pending")
        self.assertEqual(self.state["at_war"], before_wars)

    def test_multilateral_payload_validates_all_countries_before_mutation(self):
        payload = {
            "counterpart": "France",
            "request_direction": "ai_requests_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["France", "Unknownland"],
        }
        with self.assertRaises(ValueError):
            ai_participation.create_ai_invitations_from_diplomacy(
                self.state, payload)
        self.assertEqual(
            self.state.get("conflict_participation_proposals", []), [])

    def test_multilateral_duplicates_skip_only_existing_country(self):
        ai_participation.create_invitation(
            self.state, "Japan", "Iran", origin="ai")
        payload = {
            "counterpart": "France",
            "request_direction": "ai_requests_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["France", "Japan", "Brazil"],
        }
        result = ai_participation.create_ai_invitations_from_diplomacy(
            self.state, payload)
        self.assertEqual(
            [item["initiator"] for item in result["proposals"]],
            ["France", "Brazil"])
        self.assertEqual(result["skipped_countries"], ["Japan"])

    def test_multilateral_payload_requires_counterpart_in_participant_list(self):
        payload = {
            "counterpart": "France",
            "request_direction": "ai_requests_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["Japan"],
        }
        with self.assertRaises(ValueError):
            ai_participation.create_ai_invitations_from_diplomacy(
                self.state, payload)


    def test_player_country_is_dynamic_not_hard_coded_to_iran(self):
        self.state["player"] = "Germany"
        self.state["world"]["Germany"] = {}
        result = ai_participation.create_invitation(
            self.state, "Germany", "Japan", origin="player")
        self.assertEqual(result["proposal"]["initiator"], "Germany")

        incoming = ai_participation.create_invitation(
            self.state, "France", "Germany", origin="ai")
        self.assertEqual(incoming["proposal"]["recipient"], "Germany")
        accepted = ai_participation.decide_invitation(
            self.state, incoming["proposal"]["id"], "Germany", "accept")
        self.assertEqual(accepted["proposal"]["status"], "accepted")

    def test_ai_multilateral_invites_target_current_player_country(self):
        self.state["player"] = "Brazil"
        payload = {
            "counterpart": "France",
            "request_direction": "ai_requests_player",
            "support_category": "direct_conflict_participation",
            "participation_status": "pending",
            "participating_countries": ["France", "Japan"],
        }
        result = ai_participation.create_ai_invitations_from_diplomacy(
            self.state, payload)
        self.assertEqual(
            [item["recipient"] for item in result["proposals"]],
            ["Brazil", "Brazil"])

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


    def test_independent_review_task_is_bound_to_one_ai_country(self):
        first = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        second = ai_participation.create_invitation(
            self.state, "Iran", "Brazil", origin="player")["proposal"]
        first_task = ai_participation.build_independent_review_task(
            self.state, first)
        second_task = ai_participation.build_independent_review_task(
            self.state, second)
        self.assertEqual(first_task["reviewing_country"], "Japan")
        self.assertEqual(second_task["reviewing_country"], "Brazil")
        self.assertEqual(first_task["invitation_id"], first["id"])
        self.assertEqual(second_task["invitation_id"], second["id"])
        self.assertNotEqual(first_task["reviewing_country"],
                            second_task["reviewing_country"])
        self.assertEqual(first_task["decision_options"],
                         ["accept", "decline", "pending"])

    def test_review_task_rejects_player_as_ai_reviewer(self):
        proposal = ai_participation.create_invitation(
            self.state, "France", "Iran", origin="ai")["proposal"]
        with self.assertRaises(ValueError):
            ai_participation.build_independent_review_task(
                self.state, proposal)

    def test_review_task_requires_pending_invitation(self):
        proposal = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        ai_participation.decide_invitation(
            self.state, proposal["id"], "Japan", "decline")
        with self.assertRaises(ValueError):
            ai_participation.build_independent_review_task(
                self.state, proposal)


    def test_ai_reviews_are_applied_independently_to_matching_country(self):
        japan = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        brazil = ai_participation.create_invitation(
            self.state, "Iran", "Brazil", origin="player")["proposal"]
        ai_participation.record_ai_review_decision(
            self.state, japan["id"], "Japan", "accept",
            "Japan independently supports the political request.")
        self.assertEqual(
            next(item for item in self.state["conflict_participation_proposals"]
                 if item["id"] == japan["id"])["status"], "accepted")
        self.assertEqual(
            next(item for item in self.state["conflict_participation_proposals"]
                 if item["id"] == brazil["id"])["status"], "pending")
        self.assertEqual(self.state["at_war"], ["Iran", "France"])

    def test_ai_review_cannot_decide_another_country_invitation(self):
        proposal = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        with self.assertRaises(ValueError):
            ai_participation.record_ai_review_decision(
                self.state, proposal["id"], "Brazil", "decline", "No.")

    def test_ai_review_must_match_original_requesting_country(self):
        proposal = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        with self.assertRaises(ValueError):
            ai_participation.record_ai_review_decision(
                self.state, proposal["id"], "Japan", "accept", "Yes.",
                requesting_country="Brazil")

    def test_ai_review_exact_replay_is_idempotent(self):
        proposal = ai_participation.create_invitation(
            self.state, "Iran", "Japan", origin="player")["proposal"]
        first = ai_participation.record_ai_review_decision(
            self.state, proposal["id"], "Japan", "accept",
            "Japan supports a diplomatic discussion.",
            requesting_country="Iran")
        replay = ai_participation.record_ai_review_decision(
            self.state, proposal["id"], "Japan", "accept",
            "Japan supports a diplomatic discussion.",
            requesting_country="Iran")
        self.assertFalse(first.get("duplicate", False))
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["proposal"]["status"], "accepted")
        with self.assertRaises(ValueError):
            ai_participation.record_ai_review_decision(
                self.state, proposal["id"], "Japan", "decline",
                "A conflicting late response.", requesting_country="Iran")
        stored = next(item for item in self.state["conflict_participation_proposals"]
                      if item["id"] == proposal["id"])
        self.assertEqual(stored["status"], "accepted")
        self.assertEqual(stored["decision_summary"],
                         "Japan supports a diplomatic discussion.")


    def test_ai_review_rejects_player_as_reviewer(self):
        proposal = ai_participation.create_invitation(
            self.state, "France", "Iran", origin="ai")["proposal"]
        with self.assertRaises(ValueError):
            ai_participation.record_ai_review_decision(
                self.state, proposal["id"], "Iran", "accept", "Yes.")


    def test_proactive_diplomacy_task_is_specific_to_one_ai_country(self):
        task = ai_participation.build_proactive_diplomacy_task(
            self.state, "Japan")
        self.assertEqual(task["initiating_country"], "Japan")
        self.assertEqual(task["counterpart"], "Iran")
        self.assertIn("humanitarian_support",
                      task["allowed_initiative_types"])

    def test_proactive_diplomacy_task_rejects_player_country(self):
        with self.assertRaises(ValueError):
            ai_participation.build_proactive_diplomacy_task(
                self.state, "Iran")

    def test_proactive_ai_offer_is_stored_pending_and_requires_player_decision(self):
        payload = {
            "initiating_country": "Japan",
            "counterpart": "Iran",
            "support_category": "civilian_economic_support",
            "topic": "Civilian trade cooperation",
            "proposal_summary": "Offer to explore a non-binding civilian trade dialogue.",
        }
        result = ai_participation.create_ai_diplomatic_initiative(
            self.state, payload)
        offer = result["initiative"]
        self.assertEqual(offer["status"], "pending")
        self.assertEqual(offer["initiator"], "Japan")
        ai_participation.decide_ai_diplomatic_initiative(
            self.state, offer["id"], "accept")
        self.assertEqual(
            self.state["ai_diplomatic_initiatives"][0]["status"], "accepted")
        self.assertEqual(self.state["at_war"], ["Iran", "France"])

    def test_proactive_ai_offer_cannot_claim_another_country_or_unsafe_category(self):
        payload = {
            "initiating_country": "Iran",
            "counterpart": "Iran",
            "support_category": "civilian_economic_support",
            "topic": "Trade",
            "proposal_summary": "Offer.",
        }
        with self.assertRaises(ValueError):
            ai_participation.create_ai_diplomatic_initiative(
                self.state, payload)
        payload["initiating_country"] = "Japan"
        payload["support_category"] = "direct_conflict_participation"
        with self.assertRaises(ValueError):
            ai_participation.create_ai_diplomatic_initiative(
                self.state, payload)

    def test_proactive_ai_no_offer_does_not_create_record(self):
        result = ai_participation.create_ai_diplomatic_initiative(
            self.state, {"no_offer": True})
        self.assertTrue(result["no_offer"])
        self.assertEqual(
            self.state.get("ai_diplomatic_initiatives", []), [])

    def test_ai_initiative_decisions_are_independent(self):
        base = {
            "counterpart": "Iran",
            "support_category": "political_support",
            "topic": "Political dialogue",
            "proposal_summary": "A non-binding offer for dialogue.",
        }
        first = dict(base, initiating_country="Japan")
        second = dict(base, initiating_country="Brazil",
                      topic="Another political dialogue")
        a = ai_participation.create_ai_diplomatic_initiative(
            self.state, first)["initiative"]
        b = ai_participation.create_ai_diplomatic_initiative(
            self.state, second)["initiative"]
        ai_participation.decide_ai_diplomatic_initiative(
            self.state, a["id"], "decline")
        self.assertEqual(
            self.state["ai_diplomatic_initiatives"][1]["status"], "pending")


    def test_offer_chat_is_persistent_and_bound_to_player_and_ai_country(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Political dialogue",
                "proposal_summary": "A proposal to open a dialogue.",
            })["initiative"]
        started = ai_participation.start_initiative_conversation(
            self.state, offer["id"])
        conversation = started["conversation"]
        self.assertEqual(conversation["ai_country"], "Japan")
        self.assertEqual(conversation["player_country"], "Iran")
        self.assertEqual(len(conversation["messages"]), 1)
        again = ai_participation.start_initiative_conversation(
            self.state, offer["id"])
        self.assertFalse(again["created"])
        self.assertEqual(again["conversation"]["id"], conversation["id"])

    def test_offer_chat_turn_is_bound_and_ai_reply_is_correlated(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "civilian_economic_support",
                "topic": "Civilian trade", "proposal_summary": "Discuss trade.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        task = ai_participation.add_player_chat_message(
            self.state, conversation["id"], "What terms are you proposing?")
        self.assertEqual(task["task"], "initiative_chat_turn")
        self.assertEqual(task["initiating_country"], "Japan")
        self.assertEqual(task["counterpart"], "Iran")
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "request-123")
        with self.assertRaises(ValueError):
            ai_participation.add_player_chat_message(
                self.state, conversation["id"], "A second message too early")
        updated = ai_participation.record_ai_chat_reply(
            self.state, conversation["id"], "request-123",
            "We can discuss a civilian trade framework.")
        self.assertIsNone(updated["pending_request_id"])
        self.assertEqual(updated["messages"][-1]["sender"], "ai")
        self.assertEqual(len(updated["messages"]), 3)

    def test_chat_recovery_rebuilds_only_the_bound_latest_player_turn(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Peaceful talks",
                "proposal_summary": "Discuss a peaceful diplomatic framework.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        task = ai_participation.add_player_chat_message(
            self.state, conversation["id"], "Can we discuss peaceful terms?")
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "old-request")
        rebuilt = ai_participation.build_chat_recovery_task(
            self.state, conversation["id"], "old-request")
        self.assertEqual(rebuilt["task"], task["task"])
        self.assertEqual(rebuilt["chat_history"][-1]["text"],
                         "Can we discuss peaceful terms?")
        updated = ai_participation.replace_chat_pending_request(
            self.state, conversation["id"], "old-request", "new-request")
        self.assertEqual(updated["pending_request_id"], "new-request")
        with self.assertRaises(ValueError):
            ai_participation.build_chat_recovery_task(
                self.state, conversation["id"], "old-request")

    def test_chat_task_stays_within_prompt_input_limit(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "T" * 160,
                "proposal_summary": "S" * 700,
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        stored_conversation = next(
            item for item in self.state["ai_diplomatic_conversations"]
            if item["id"] == conversation["id"])
        for index in range(4):
            stored_conversation["messages"].append({
                "id": str(index), "sender": "player" if index % 2 == 0 else "ai",
                "country": "Japan", "text": "H" * 1000,
                "created_date": "2026-11-29",
            })
        task = ai_participation.add_player_chat_message(
            self.state, conversation["id"], "M" * 1000)
        self.assertEqual(len(task["chat_history"]), 5)
        self.assertTrue(all(len(item["text"]) <= 300
                            for item in task["chat_history"]))
        encoded = json.dumps(task, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(encoded), 4000)

    def test_offer_decision_closes_chat_and_prevents_further_messages(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Brazil", "counterpart": "Iran",
                "support_category": "humanitarian_support",
                "topic": "Humanitarian coordination",
                "proposal_summary": "Discuss humanitarian cooperation.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "pending-request")
        ai_participation.decide_ai_diplomatic_initiative(
            self.state, offer["id"], "decline")
        stored = ai_participation.public_initiative_conversation(
            self.state, conversation["id"])
        self.assertEqual(stored["status"], "closed")
        self.assertIsNone(stored["pending_request_id"])
        with self.assertRaises(ValueError):
            ai_participation.add_player_chat_message(
                self.state, conversation["id"], "Can we continue?")


    def test_public_chat_snapshot_is_detached_and_private_to_current_player(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Political dialogue",
                "proposal_summary": "A proposal to open a dialogue.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        snapshot = ai_participation.public_initiative_conversation(
            self.state, conversation["id"])
        snapshot["messages"].append({"sender": "player", "text": "outside edit"})
        stored = next(
            item for item in self.state["ai_diplomatic_conversations"]
            if item["id"] == conversation["id"])
        self.assertEqual(len(stored["messages"]), 1)
        self.state["player"] = "Germany"
        self.assertIsNone(ai_participation.public_initiative_conversation(
            self.state, conversation["id"]))

    def test_inbox_request_can_start_private_chat_and_build_diplomacy_task(self):
        from ai_participation import start_inbox_message_conversation, add_inbox_chat_message
        self.state["inbox_messages"] = [{
            "id": "MSG-000001", "sender_country": "Japan",
            "message_type": "treaty_offer", "title": "Civilian trade proposal",
            "body": "Japan proposes talks on civilian trade.",
            "response_allowed": True, "status": "unread",
        }]
        started = start_inbox_message_conversation(self.state, "MSG-000001")
        self.assertTrue(started["created"])
        repeated = start_inbox_message_conversation(self.state, "MSG-000001")
        self.assertFalse(repeated["created"])
        self.assertEqual(started["conversation"]["id"], repeated["conversation"]["id"])
        task = add_inbox_chat_message(
            self.state, started["conversation"]["id"],
            "Can we discuss peaceful trade terms?")
        self.assertEqual(task["task"], "inbox_message_chat_turn")
        self.assertEqual(task["initiating_country"], "Japan")
        self.assertEqual(task["message_type"], "treaty_offer")
        self.assertIn("Do not provide military", task["instruction"])

    def test_inbox_chat_rejects_non_replyable_or_wrong_player_messages(self):
        from ai_participation import start_inbox_message_conversation, add_inbox_chat_message
        self.state["inbox_messages"] = [{
            "id": "MSG-000002", "sender_country": "Brazil",
            "message_type": "message", "title": "News",
            "body": "A general news item.", "response_allowed": False,
        }]
        with self.assertRaises(ValueError):
            start_inbox_message_conversation(self.state, "MSG-000002")
        self.state["inbox_messages"][0]["response_allowed"] = True
        self.state["inbox_messages"][0]["message_type"] = "request"
        conv = start_inbox_message_conversation(self.state, "MSG-000002")["conversation"]
        self.state["player"] = "France"
        with self.assertRaises(ValueError):
            add_inbox_chat_message(
                self.state, conv["id"], "A reply from the wrong player.")

    def test_inbox_chat_request_binding_checks_source_message_identity(self):
        from ai_participation import start_inbox_message_conversation
        self.state["inbox_messages"] = [{
            "id": "MSG-000004", "sender_country": "Brazil",
            "message_type": "request", "title": "Mediation request",
            "body": "Request a peaceful dialogue.",
            "response_allowed": True,
        }]
        conv = start_inbox_message_conversation(
            self.state, "MSG-000004")["conversation"]
        self.state["inbox_messages"][0]["sender_country"] = "Japan"
        with self.assertRaises(ValueError):
            ai_participation.set_chat_pending_request(
                self.state, conv["id"], "inbox-chat-req-1")
        self.state["inbox_messages"][0]["sender_country"] = "Brazil"
        stored = ai_participation.set_chat_pending_request(
            self.state, conv["id"], "inbox-chat-req-2")
        self.assertEqual(stored["pending_request_id"], "inbox-chat-req-2")
        self.assertEqual(stored["inbox_message_id"], "MSG-000004")

    def test_conflict_proposal_chat_is_private_and_non_operational(self):
        proposal = ai_participation.create_invitation(self.state, "France", "Iran", origin="ai")["proposal"]
        started = ai_participation.start_conflict_proposal_conversation(self.state, proposal["id"])
        self.assertTrue(started["created"])
        repeated = ai_participation.start_conflict_proposal_conversation(self.state, proposal["id"])
        self.assertFalse(repeated["created"])
        task = ai_participation.add_conflict_proposal_chat_message(
            self.state, started["conversation"]["id"], "Discuss diplomatic and humanitarian implications.")
        self.assertEqual(task["task"], "conflict_proposal_chat_turn")
        self.assertEqual(task["proposal_id"], proposal["id"])
        self.assertIn("No tactics", task["instruction"])
        self.assertEqual(proposal["status"], "pending")
        ai_participation.set_chat_pending_request(self.state, started["conversation"]["id"], "proposal-chat-req")
        self.state["player"] = "Japan"
        with self.assertRaises(ValueError):
            ai_participation.set_chat_pending_request(self.state, started["conversation"]["id"], "wrong-player")

    def test_inbox_chat_and_initiative_chat_are_isolated(self):
        from ai_participation import start_inbox_message_conversation
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Political dialogue",
                "proposal_summary": "A proposal to open a dialogue.",
            })["initiative"]
        initiative_chat = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        self.state["inbox_messages"] = [{
            "id": "MSG-000003", "sender_country": "Brazil",
            "message_type": "meeting_request", "title": "Peaceful meeting",
            "body": "Brazil invites Iran to a diplomatic meeting.",
            "response_allowed": True,
        }]
        inbox_chat = start_inbox_message_conversation(
            self.state, "MSG-000003")["conversation"]
        self.assertNotEqual(initiative_chat["id"], inbox_chat["id"])
        self.assertEqual(inbox_chat["ai_country"], "Brazil")
        self.assertEqual(initiative_chat["ai_country"], "Japan")

    def test_chat_pending_request_requires_current_player_and_pending_offer(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Political dialogue",
                "proposal_summary": "A proposal to open a dialogue.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        with self.assertRaises(ValueError):
            ai_participation.set_chat_pending_request(
                self.state, conversation["id"], "")
        before = copy.deepcopy(self.state)
        self.state["player"] = "Germany"
        with self.assertRaises(ValueError):
            ai_participation.set_chat_pending_request(
                self.state, conversation["id"], "request-1")
        self.state = before
        ai_participation.decide_ai_diplomatic_initiative(
            self.state, offer["id"], "decline")
        with self.assertRaises(ValueError):
            ai_participation.set_chat_pending_request(
                self.state, conversation["id"], "request-2")

    def test_separate_ai_country_chats_keep_independent_histories_and_decisions(self):
        base = {
            "counterpart": "Iran",
            "support_category": "humanitarian_support",
            "topic": "Humanitarian coordination",
            "proposal_summary": "Discuss civilian humanitarian cooperation.",
        }
        japan = ai_participation.create_ai_diplomatic_initiative(
            self.state, dict(base, initiating_country="Japan"))["initiative"]
        brazil = ai_participation.create_ai_diplomatic_initiative(
            self.state, dict(base, initiating_country="Brazil",
                             topic="Independent humanitarian dialogue"))["initiative"]
        japan_chat = ai_participation.start_initiative_conversation(
            self.state, japan["id"])["conversation"]
        brazil_chat = ai_participation.start_initiative_conversation(
            self.state, brazil["id"])["conversation"]
        task = ai_participation.add_player_chat_message(
            self.state, japan_chat["id"], "Let's discuss civilian aid.")
        self.assertEqual(task["initiating_country"], "Japan")
        self.assertEqual(
            ai_participation.public_initiative_conversation(
                self.state, brazil_chat["id"])["messages"],
            brazil_chat["messages"])
        ai_participation.decide_ai_diplomatic_initiative(
            self.state, japan["id"], "accept")
        self.assertEqual(
            ai_participation.public_initiative_conversation(
                self.state, brazil_chat["id"])["status"], "open")
        self.assertEqual(
            next(item for item in self.state["ai_diplomatic_initiatives"]
                 if item["id"] == brazil["id"])["status"], "pending")

    def test_chat_reply_rejects_stale_request_and_invalid_text_without_mutation(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Political dialogue",
                "proposal_summary": "A proposal to open a dialogue.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        ai_participation.add_player_chat_message(
            self.state, conversation["id"], "Please clarify the proposal.")
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "request-current")
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            ai_participation.record_ai_chat_reply(
                self.state, conversation["id"], "request-stale", "A reply.")
        with self.assertRaises(ValueError):
            ai_participation.record_ai_chat_reply(
                self.state, conversation["id"], "request-current", "   ")
        with self.assertRaises(ValueError):
            ai_participation.record_ai_chat_reply(
                self.state, conversation["id"], "request-current", "R" * 4001)
        self.assertEqual(self.state, before)

    def test_conflict_proposal_reply_is_rejected_after_proposal_is_decided(self):
        proposal = ai_participation.create_invitation(
            self.state, "France", "Iran", origin="ai")["proposal"]
        conversation = ai_participation.start_conflict_proposal_conversation(
            self.state, proposal["id"])["conversation"]
        ai_participation.add_conflict_proposal_chat_message(
            self.state, conversation["id"], "Discuss the political implications.")
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "conflict-request")
        ai_participation.decide_invitation(
            self.state, proposal["id"], "Iran", "decline")
        stored = ai_participation.public_player_conversation(
            self.state, conversation["id"])
        self.assertEqual(stored["status"], "closed")
        self.assertIsNone(stored["pending_request_id"])
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            ai_participation.record_ai_chat_reply(
                self.state, conversation["id"], "conflict-request", "Late reply.")
        self.assertEqual(self.state, before)

    def test_inbox_reply_is_rejected_if_source_message_becomes_unreplyable(self):
        from ai_participation import start_inbox_message_conversation, add_inbox_chat_message
        self.state["inbox_messages"] = [{
            "id": "MSG-STALE", "sender_country": "Japan",
            "message_type": "request", "title": "Peaceful dialogue",
            "body": "Discuss mediation.", "response_allowed": True,
        }]
        conversation = start_inbox_message_conversation(
            self.state, "MSG-STALE")["conversation"]
        add_inbox_chat_message(
            self.state, conversation["id"], "Let's discuss mediation.")
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "inbox-request")
        self.state["inbox_messages"][0]["response_allowed"] = False
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            ai_participation.record_ai_chat_reply(
                self.state, conversation["id"], "inbox-request", "Late reply.")
        self.assertEqual(self.state, before)

    def test_initiative_reply_is_rejected_if_offer_is_no_longer_pending(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Political dialogue",
                "proposal_summary": "A proposal to open a dialogue.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        ai_participation.add_player_chat_message(
            self.state, conversation["id"], "Please clarify the proposal.")
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "initiative-request")
        ai_participation.decide_ai_diplomatic_initiative(
            self.state, offer["id"], "decline")
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            ai_participation.record_ai_chat_reply(
                self.state, conversation["id"], "initiative-request", "Late reply.")
        self.assertEqual(self.state, before)
 
    def test_unknown_conversation_type_cannot_queue_or_commit_ai_reply(self):
        offer = ai_participation.create_ai_diplomatic_initiative(
            self.state, {
                "initiating_country": "Japan", "counterpart": "Iran",
                "support_category": "mediation", "topic": "Political dialogue",
                "proposal_summary": "A proposal to open a dialogue.",
            })["initiative"]
        conversation = ai_participation.start_initiative_conversation(
            self.state, offer["id"])["conversation"]
        stored = next(item for item in self.state["ai_diplomatic_conversations"]
                      if item["id"] == conversation["id"])
        stored["conversation_type"] = "unexpected_type"
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            ai_participation.set_chat_pending_request(
                self.state, conversation["id"], "unknown-type-request")
        self.assertEqual(self.state, before)

        stored["conversation_type"] = "initiative"
        ai_participation.add_player_chat_message(
            self.state, conversation["id"], "Please clarify the proposal.")
        ai_participation.set_chat_pending_request(
            self.state, conversation["id"], "known-type-request")
        stored["conversation_type"] = "unexpected_type"
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            ai_participation.record_ai_chat_reply(
                self.state, conversation["id"], "known-type-request", "Untrusted reply.")
        self.assertEqual(self.state, before)


    def test_agreement_review_task_is_bound_to_one_pending_ai_party(self):
        proposal = {
            "id": "AGR-000041", "kind": "pact", "pact_type": "trade",
            "initiator": "Iran", "parties": ["Iran", "France", "Japan"],
            "status": "pending", "accepted_by": ["Iran"], "rejected_by": [],
        }
        self.state["agreement_proposals"] = [proposal]
        self.state["world"]["France"] = {
            "region": "West", "eco": 80, "stab": 65,
        }
        self.state["world"]["Japan"] = {
            "region": "East", "eco": 120, "stab": 75,
        }
        task = ai_participation.build_agreement_review_task(
            self.state, "AGR-000041", "France")
        self.assertEqual(task["task"], "independent_agreement_review")
        self.assertEqual(task["reviewing_country"], "France")
        self.assertEqual(task["requesting_country"], "Iran")
        self.assertEqual(task["decision_options"], ["accept", "reject"])
        self.assertEqual(task["reviewing_country_context"]["economy"], 80)
        with self.assertRaises(ValueError):
            ai_participation.build_agreement_review_task(
                self.state, "AGR-000041", "Brazil")
        proposal["accepted_by"].append("France")
        with self.assertRaises(ValueError):
            ai_participation.build_agreement_review_task(
                self.state, "AGR-000041", "France")

    def test_meeting_review_task_is_bound_to_one_undecided_ai_party(self):
        session = {
            "id": "CONV-000123", "participants": ["Iran", "France", "Japan"],
            "meeting_status": "pending_ai_acceptance",
            "meeting_party_decisions": {"Iran": {"decision": "accept"}},
            "topic": "Civilian trade discussion", "meeting_date": "2026-12-10",
            "negotiation_type": "trade", "visibility_mode": "confidential",
        }
        self.state["conversation_sessions"] = [session]
        self.state["world"]["France"] = {
            "region": "West", "eco": 90, "stab": 70,
        }
        task = ai_participation.build_meeting_review_task(
            self.state, session, "France")
        self.assertEqual(task["task"], "independent_meeting_review")
        self.assertEqual(task["meeting_id"], "CONV-000123")
        self.assertEqual(task["reviewing_country"], "France")
        self.assertEqual(task["requesting_country"], "Iran")
        self.assertEqual(task["decision_options"], ["accept", "reject"])
        self.assertEqual(task["reviewing_country_context"]["economy"], 90)
        with self.assertRaises(ValueError):
            ai_participation.build_meeting_review_task(
                self.state, session, "Iran")
        session["meeting_party_decisions"]["France"] = {"decision": "accept"}
        with self.assertRaises(ValueError):
            ai_participation.build_meeting_review_task(
                self.state, session, "France")


    def test_meeting_chat_task_uses_only_latest_player_message(self):
        session = {
            "id": "CONV-CHAT-1", "participants": ["Iran", "France"],
            "meeting_status": "due", "chat_enabled": True,
            "visibility_mode": "confidential", "topic": "Civilian trade",
            "messages": [
                {"id": "M1", "sender_country": "Iran", "body": "Earlier", "sequence": 1},
                {"id": "M2", "sender_country": "Iran", "body": "Latest question", "sequence": 2},
            ],
        }
        self.state["live_ai_active"] = True
        self.state["conversation_sessions"] = [session]
        task = ai_participation.build_meeting_chat_task(
            self.state, session, "France")
        self.assertEqual(task["task"], "meeting_chat_turn")
        self.assertEqual(task["meeting_id"], "CONV-CHAT-1")
        self.assertEqual(task["responding_country"], "France")
        self.assertEqual(task["perspective_mode"], "independent_national_interest")
        self.assertEqual(task["in_reply_to_message_id"], "M2")
        self.assertEqual(task["visibility_mode"], "confidential")
        self.assertEqual(len(task["chat_history"]), 2)
        with self.assertRaises(ValueError):
            ai_participation.build_meeting_chat_task(
                self.state, session, "Iran")
        session["messages"].append({
            "id": "M3", "sender_country": "France", "body": "Already replied", "sequence": 3,
        })
        with self.assertRaises(ValueError):
            ai_participation.build_meeting_chat_task(
                self.state, session, "France")



    def test_meeting_chat_tasks_filter_untrusted_history_fields_and_senders(self):
        state = {
            "player": "Iran",
            "live_ai_active": True,
            "conversation_sessions": [{
                "id": "MEETING-1",
                "participants": ["Iran", "Germany", "Japan"],
                "meeting_status": "due",
                "chat_enabled": True,
                "visibility_mode": "confidential",
                "topic": "Economic cooperation",
                "messages": [
                    {"id": "m1", "sender_country": "Iran",
                     "body": "Let's discuss cooperation.", "sequence": 1,
                     "private_prompt": "must not enter model history"},
                    {"id": "m2", "sender_country": "Outside",
                     "body": "forged sender", "sequence": 2},
                    {"id": "m3", "sender_country": "Germany",
                     "body": "   ", "sequence": 3},
                    {"id": "m4", "sender_country": "Japan",
                     "body": "We can discuss civilian trade.", "sequence": "4",
                     "provider_payload": {"secret": "no"}},
                    {"id": "m5", "sender_country": "Iran",
                     "body": "latest player turn", "sequence": "not-a-number"},
                ],
            }],
        }
        session = state["conversation_sessions"][0]
        task = ai_participation.build_meeting_chat_task(
            state, session, "Germany")
        self.assertEqual(task["in_reply_to_message_id"], "m5")
        self.assertEqual(task["chat_history"], [
            {"sender_country": "Iran", "body": "Let's discuss cooperation.",
             "sequence": 1},
            {"sender_country": "Japan", "body": "We can discuss civilian trade.",
             "sequence": 4},
        ])
        self.assertNotIn("private_prompt", repr(task))
        self.assertNotIn("provider_payload", repr(task))
        rebuilt = ai_participation.build_meeting_chat_recovery_task(
            state, "MEETING-1", "Germany", "m5")
        self.assertEqual(rebuilt["chat_history"], task["chat_history"])
        self.assertNotIn("forged sender", repr(rebuilt))

if __name__ == "__main__":
    unittest.main()
