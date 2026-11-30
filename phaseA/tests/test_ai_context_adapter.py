# -*- coding: utf-8 -*-
import os
import sys
import unittest

PHASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PHASE_DIR not in sys.path:
    sys.path.insert(0, PHASE_DIR)

import ai_context_adapter


class FakeEngine(object):
    REGIONS = ["Europe", "Asia"]
    INCOME_K = 0.15

    @staticmethod
    def get_rel(state, left, right):
        return state.get("relations", {}).get(left + "|" + right, 12)


class AIContextAdapterTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "player": "Iran",
            "game_date": "2026-11-05",
            "hour": 8,
            "minute": 30,
            "elapsed_days": 0,
            "world": {
                "Iran": {"region": "Asia", "eco": 45, "stab": 50, "money": 70,
                         "mil": 99, "tech": 80, "nukes": 4},
                "France": {"region": "Europe", "eco": 64, "stab": 70, "money": 100,
                           "mil": 80},
                "Japan": {"region": "Asia", "eco": 72, "stab": 85, "money": 90},
            },
            "relations": {"Iran|France": 22, "Iran|Japan": 35},
            "at_war": ["Iran", "France"],
            "game_events": [{
                "id": "EV-000001", "category": "diplomacy", "country": "France",
                "date": "2026-11-05", "status": "recorded", "severity": 2,
                "title": "PRIVATE TITLE", "description": "PRIVATE DESCRIPTION",
                "metadata": {"secret": "do not copy"},
            }],
            "pact_records": [{
                "id": "P-1", "type": "trade", "status": "active",
                "members": ["Iran", "Japan"], "terms": {"private": "omit"},
            }, {
                "id": "P-2", "type": "defense", "status": "active",
                "members": ["Iran", "France"],
            }],
            "agreement_proposals": [{
                "id": "A-1", "kind": "pact", "status": "pending",
                "parties": ["Iran", "Japan"], "terms": {"secret": "omit"},
            }],
            "conversation_sessions": [{
                "visibility_mode": "confidential",
                "messages": [{"body": "private negotiation"}],
            }],
            "calendar_events": [
                {"id": "CAL-1", "category": "diplomatic", "due_date": "2026-11-08",
                 "status": "scheduled", "days_remaining": 3,
                 "title": "PRIVATE CALENDAR TITLE", "details": {"secret": "calendar secret"}},
                {"id": "CAL-2", "category": "military", "due_date": "2026-11-09",
                 "status": "scheduled", "days_remaining": 4},
            ],
            "inbox_messages": [{"id": "MSG-1"}],
            "live_ai_active": False,
        }

    def test_builds_only_supported_public_context_fields(self):
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        expected = {
            "game_clock", "state_integrity_summary", "subsystem_health",
            "recent_system_events", "public_country_summaries", "economy_summary",
            "active_diplomatic_topics", "public_events", "public_conflict_summary",
            "broad_region_status", "upcoming_calendar_events",
        }
        self.assertEqual(set(result.keys()), expected)

    def test_explicitly_confidential_records_never_enter_public_ai_context(self):
        self.state["agreement_proposals"] = [{
            "id": "SECRET-AGREEMENT", "kind": "trade", "status": "pending",
            "parties": ["Iran", "France"], "visibility_mode": "محرمانه",
            "terms": {"details": "secret negotiation terms"},
        }]
        self.state["pact_records"] = [{
            "id": "SECRET-PACT", "type": "trade", "status": "active",
            "members": ["Iran", "France"], "visibility": "confidential",
        }]
        self.state["calendar_events"].append({
            "id": "SECRET-MEETING", "category": "diplomatic",
            "due_date": "2026-11-07", "status": "scheduled",
            "visibility_mode": "private",
        })
        self.state["game_events"].append({
            "id": "SECRET-EVENT", "category": "diplomacy", "country": "France",
            "date": "2026-11-06", "status": "recorded", "severity": 3,
            "public": False, "description": "private meeting details",
        })

        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        encoded = repr(result)
        for secret in ("SECRET-AGREEMENT", "SECRET-PACT", "SECRET-MEETING",
                       "SECRET-EVENT", "secret negotiation terms",
                       "private meeting details"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(result["active_diplomatic_topics"], [])
        self.assertEqual(
            [item["id"] for item in result["upcoming_calendar_events"]],
            ["CAL-1"])
        self.assertEqual(
            [item["id"] for item in result["public_events"]], ["EV-000001"])

    def test_visibility_normalization_blocks_common_private_spellings(self):
        private_values = (
            " NON-PUBLIC ", "not_public", "unpublished", "restricted",
            "غیر عمومی", "غیر‌علنی", "CONFIDENTIAL",
        )
        for index, value in enumerate(private_values):
            with self.subTest(value=value):
                self.state["game_events"] = [{
                    "id": "PRIVATE-%d" % index,
                    "category": "diplomacy",
                    "visibility": value,
                    "country": "France",
                }]
                result = ai_context_adapter.build_public_context(
                    self.state, FakeEngine)
                self.assertEqual(result["public_events"], [])

    def test_confidential_conversation_linked_calendar_and_events_stay_private(self):
        self.state["conversation_sessions"] = [
            {"id": "CONV-SECRET", "visibility_mode": "confidential"},
            {"id": "CONV-PUBLIC", "visibility_mode": "public"},
        ]
        self.state["calendar_events"].extend([
            {
                "id": "CAL-SECRET-LINKED", "category": "meeting",
                "due_date": "2026-11-07", "status": "scheduled",
                "linked_session_id": "CONV-SECRET",
                "details": {"visibility_mode": "confidential"},
            },
            {
                "id": "CAL-PUBLIC-LINKED", "category": "meeting",
                "due_date": "2026-11-08", "status": "scheduled",
                "linked_session_id": "CONV-PUBLIC",
                "details": {"visibility_mode": "public"},
            },
            {
                "id": "CAL-UNKNOWN-LINKED", "category": "meeting",
                "due_date": "2026-11-09", "status": "scheduled",
                "linked_session_id": "CONV-MISSING",
            },
        ])
        self.state["game_events"].append({
            "id": "EV-SECRET-LINKED", "category": "diplomacy",
            "country": "France", "date": "2026-11-06",
            "status": "recorded", "severity": 2,
            "linked_session_id": "CONV-SECRET",
        })

        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        calendar_ids = [item["id"] for item in result["upcoming_calendar_events"]]
        event_ids = [item["id"] for item in result["public_events"]]
        self.assertIn("CAL-PUBLIC-LINKED", calendar_ids)
        self.assertNotIn("CAL-SECRET-LINKED", calendar_ids)
        self.assertNotIn("CAL-UNKNOWN-LINKED", calendar_ids)
        self.assertNotIn("EV-SECRET-LINKED", event_ids)

    def test_ambiguous_linked_session_ids_are_hidden_from_public_context(self):
        self.state["conversation_sessions"] = [
            {"id": "CONV-DUPLICATE", "visibility_mode": "public"},
            {"id": "CONV-DUPLICATE", "visibility_mode": "confidential"},
        ]
        self.state["calendar_events"].append({
            "id": "CAL-AMBIGUOUS", "category": "meeting",
            "due_date": "2026-11-10", "status": "scheduled",
            "linked_session_id": "CONV-DUPLICATE",
        })
        self.state["game_events"].append({
            "id": "EV-AMBIGUOUS", "category": "diplomacy",
            "country": "France", "date": "2026-11-06",
            "status": "recorded", "severity": 2,
            "linked_session_id": "CONV-DUPLICATE",
        })

        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        calendar_ids = [item["id"] for item in result["upcoming_calendar_events"]]
        event_ids = [item["id"] for item in result["public_events"]]
        self.assertNotIn("CAL-AMBIGUOUS", calendar_ids)
        self.assertNotIn("EV-AMBIGUOUS", event_ids)

    def test_does_not_expose_military_or_private_conversation_data(self):
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        encoded = repr(result)
        for forbidden in ("PRIVATE TITLE", "PRIVATE DESCRIPTION",
                          "private negotiation", "secret", "'mil'", "'nukes'",
                          "'defense'"):
            self.assertNotIn(forbidden, encoded)

    def test_country_summaries_are_civilian_only(self):
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        countries = result["public_country_summaries"]
        self.assertEqual(countries[0]["name"], "Japan")
        self.assertNotIn("mil", countries[0])
        self.assertNotIn("nukes", countries[0])

    def test_conflict_context_is_aggregated_by_region(self):
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        self.assertEqual(result["public_conflict_summary"]["pair_count"], 1)
        self.assertEqual(len(result["broad_region_status"]), 2)
        self.assertTrue(all("country" not in item for item in result["broad_region_status"]))

    def test_public_security_diplomacy_topics_are_shared_without_private_terms(self):
        self.state["pact_records"].append({
            "id": "P-3", "type": "ceasefire", "status": "active",
            "members": ["Iran", "France"],
            "terms": {"private": "never expose"},
        })
        self.state["agreement_proposals"].append({
            "id": "A-2", "kind": "security_dialogue", "status": "pending",
            "parties": ["Iran", "France"],
            "terms": {"private": "never expose"},
        })
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        topics = result["active_diplomatic_topics"]
        kinds = [item["kind"] for item in topics]
        self.assertIn("active_ceasefire", kinds)
        self.assertIn("security_dialogue", kinds)
        self.assertTrue(all("terms" not in item for item in topics))
        self.assertNotIn("never expose", repr(topics))

    def test_non_operational_wartime_support_topics_are_publicly_summarized(self):
        self.state["agreement_proposals"] = [{
            "id": "A-3", "kind": "humanitarian_support", "status": "pending",
            "parties": ["Iran", "France"],
            "terms": {"private": "must not leak"},
        }]
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        topics = result["active_diplomatic_topics"]
        self.assertEqual(topics[0]["kind"], "humanitarian_support")
        self.assertNotIn("terms", topics[0])
        self.assertNotIn("must not leak", repr(topics))

    def test_direct_conflict_participation_proposal_is_publicly_summarized(self):
        self.state["agreement_proposals"] = [{
            "id": "A-4", "kind": "direct_conflict_participation",
            "status": "pending", "parties": ["Iran", "Russia"],
            "terms": {"private": "must remain private"},
        }]
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        topics = result["active_diplomatic_topics"]
        self.assertEqual(topics[0]["kind"], "direct_conflict_participation")
        self.assertEqual(topics[0]["status"], "pending")
        self.assertNotIn("terms", topics[0])
        self.assertNotIn("must remain private", repr(topics))

    def test_only_public_agreement_topics_are_shared(self):
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        topics = result["active_diplomatic_topics"]
        self.assertEqual(len(topics), 2)
        self.assertTrue(all("terms" not in item for item in topics))

    def test_calendar_context_is_public_and_excludes_private_or_military_fields(self):
        result = ai_context_adapter.build_public_context(self.state, FakeEngine)
        calendar = result["upcoming_calendar_events"]
        self.assertEqual(len(calendar), 1)
        self.assertEqual(calendar[0]["id"], "CAL-1")
        self.assertEqual(calendar[0]["days_remaining"], 3)
        self.assertNotIn("title", calendar[0])
        self.assertNotIn("details", calendar[0])

    def test_handles_missing_or_invalid_state(self):
        self.assertEqual(ai_context_adapter.build_public_context(None, FakeEngine), {})
        result = ai_context_adapter.build_public_context({"world": []}, FakeEngine)
        self.assertEqual(result["public_country_summaries"], [])
        self.assertFalse(result["state_integrity_summary"]["player_present"])


if __name__ == "__main__":
    unittest.main()
