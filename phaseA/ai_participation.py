# -*- coding: utf-8 -*-
"""Abstract, non-operational diplomatic participation invitations.

This module records political requests and each country's stated position.
It deliberately does not edit at_war, military units, capabilities, orders,
combat outcomes, or any operational game subsystem. Python 3.8 compatible.
"""
from __future__ import unicode_literals

import uuid

_STORE_KEY = "conflict_participation_proposals"
_SEQUENCE_KEY = "conflict_participation_sequence"
_MAX_RECORDS = 150
_ALLOWED_STATUS = ("pending", "accepted", "declined")


def _records(state):
    records = state.get(_STORE_KEY)
    if not isinstance(records, list):
        records = []
        state[_STORE_KEY] = records
    return records


def _country_exists(state, name):
    return isinstance(name, str) and name in state.get("world", {})


def _date(state):
    value = state.get("game_date")
    return str(value)[:20] if value else ""


def create_invitation(state, initiator, recipient, origin="player"):
    """Create a pending political invitation; never starts or changes a war."""
    if not isinstance(state, dict) or not isinstance(state.get("world"), dict):
        raise ValueError("active_game_required")
    if origin not in ("player", "ai"):
        raise ValueError("invalid_invitation_origin")
    if not _country_exists(state, initiator) or not _country_exists(state, recipient):
        raise ValueError("unknown_country")
    if initiator == recipient:
        raise ValueError("same_country_not_allowed")
    if origin == "player" and initiator != state.get("player"):
        raise ValueError("player_may_only_invite_from_own_country")
    if origin == "ai" and initiator == state.get("player"):
        raise ValueError("ai_origin_cannot_impersonate_player")

    records = _records(state)
    for item in records:
        if (isinstance(item, dict)
                and item.get("initiator") == initiator
                and item.get("recipient") == recipient
                and item.get("status") == "pending"):
            raise ValueError("duplicate_pending_invitation")

    sequence = int(state.get(_SEQUENCE_KEY, 0)) + 1
    state[_SEQUENCE_KEY] = sequence
    proposal_id = "cpi-%06d-%s" % (sequence, uuid.uuid4().hex[:8])
    item = {
        "id": proposal_id,
        "kind": "direct_conflict_participation",
        "initiator": initiator,
        "recipient": recipient,
        "origin": origin,
        "status": "pending",
        "created_date": _date(state),
        "updated_date": _date(state),
        "decision_by": None,
        "decision_date": None,
        "display_scope": "abstract_diplomatic_status",
    }
    records.append(item)
    if len(records) > _MAX_RECORDS:
        del records[:-_MAX_RECORDS]
    return dict(ok=True, proposal=dict(item))


def decide_invitation(state, proposal_id, actor_country, decision):
    """Record the recipient country's political response only."""
    if decision not in ("accept", "decline"):
        raise ValueError("invalid_decision")
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    records = _records(state)
    proposal = None
    for item in records:
        if isinstance(item, dict) and item.get("id") == proposal_id:
            proposal = item
            break
    if proposal is None:
        raise ValueError("invitation_not_found")
    if proposal.get("status") != "pending":
        raise ValueError("invitation_already_decided")
    if actor_country != proposal.get("recipient"):
        raise ValueError("only_invited_country_may_decide")
    if not _country_exists(state, actor_country):
        raise ValueError("unknown_country")

    proposal["status"] = "accepted" if decision == "accept" else "declined"
    proposal["decision_by"] = actor_country
    proposal["decision_date"] = _date(state)
    proposal["updated_date"] = _date(state)
    # Important: this records a political position only. It does not alter
    # state["at_war"], alliances, units, or any combat/operational subsystem.
    return dict(ok=True, proposal=dict(proposal))


def public_snapshot(state, limit=100):
    """Return only safe display metadata; no private messages or terms exist."""
    if not isinstance(state, dict):
        return []
    records = state.get(_STORE_KEY)
    if not isinstance(records, list):
        records = []
    try:
        count = max(0, min(int(limit), _MAX_RECORDS))
    except (TypeError, ValueError):
        count = 100
    result = []
    for item in records[-count:] if count else []:
        if not isinstance(item, dict):
            continue
        result.append({
            "id": str(item.get("id", ""))[:40],
            "kind": "direct_conflict_participation",
            "initiator": str(item.get("initiator", ""))[:80],
            "recipient": str(item.get("recipient", ""))[:80],
            "status": item.get("status") if item.get("status") in _ALLOWED_STATUS else "pending",
            "created_date": str(item.get("created_date", ""))[:20],
            "updated_date": str(item.get("updated_date", ""))[:20],
        })
    return result


def create_ai_invitation_from_diplomacy(state, payload):
    """Convert one validated DeepSeek diplomacy proposal into a pending invite.

    The caller must already have verified the staged response identity as
    DeepSeek/diplomacy. This function accepts only an AI-to-player request,
    one named counterpart, and a pending abstract political position.
    It never interprets the model response as an executable game command.
    """
    if not isinstance(state, dict) or not isinstance(payload, dict):
        raise ValueError("invalid_diplomacy_input")
    if payload.get("request_direction") not in (
            "ai_requests_player", "ai_offers_player"):
        raise ValueError("not_an_ai_to_player_request")
    if payload.get("support_category") != "direct_conflict_participation":
        raise ValueError("not_a_participation_proposal")
    if payload.get("participation_status") != "pending":
        raise ValueError("proposal_must_be_pending")

    initiator = payload.get("counterpart")
    player = state.get("player")
    if not _country_exists(state, initiator):
        raise ValueError("unknown_ai_counterpart")
    if initiator == player:
        raise ValueError("ai_counterpart_cannot_be_player")

    # Multilateral proposals are represented as separate country-by-country
    # invitations. A model cannot make several countries accept together.
    participants = payload.get("participating_countries", [])
    if not isinstance(participants, list) or len(participants) > 1:
        raise ValueError("each_country_requires_separate_invitation")
    if participants and participants[0] != initiator:
        raise ValueError("counterpart_participant_mismatch")

    return create_invitation(state, initiator, player, origin="ai")
