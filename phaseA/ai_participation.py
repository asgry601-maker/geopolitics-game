# -*- coding: utf-8 -*-
"""Abstract, non-operational diplomatic participation invitations.

This module records political requests and each country's stated position.
It deliberately does not edit at_war, military units, capabilities, orders,
combat outcomes, or any operational game subsystem. Python 3.8 compatible.
"""
from __future__ import unicode_literals

import copy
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
    player_country = state.get("player")
    if not _country_exists(state, player_country):
        raise ValueError("invalid_player_country")
    if origin not in ("player", "ai"):
        raise ValueError("invalid_invitation_origin")
    if not _country_exists(state, initiator) or not _country_exists(state, recipient):
        raise ValueError("unknown_country")
    if initiator == recipient:
        raise ValueError("same_country_not_allowed")
    if origin == "player" and initiator != player_country:
        raise ValueError("player_may_only_invite_from_own_country")
    if origin == "ai" and initiator == player_country:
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
    for conversation in state.get("ai_diplomatic_conversations", []):
        if (isinstance(conversation, dict)
                and conversation.get("conversation_type") == "conflict_proposal"
                and conversation.get("proposal_id") == proposal_id):
            conversation["status"] = "closed"
            conversation["pending_request_id"] = None
            conversation["updated_date"] = _date(state)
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
            "decision_by": str(item.get("decision_by") or "")[:80],
            "decision_source": (
                "ai_recommendation"
                if item.get("decision_source") == "ai_recommendation"
                else "player"
                if item.get("decision_by")
                else ""
            ),
            "decision_summary": str(item.get("decision_summary") or "")[:500],
            "decision_date": str(item.get("decision_date") or "")[:20],
        })
    return result


def create_ai_invitations_from_diplomacy(state, payload):
    """Create independent pending invitations for each named AI country.

    All participant names are validated before any invitation is created.
    Duplicate names are collapsed, and an existing pending invitation is
    reported as skipped without affecting other countries' decisions.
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

    player = state.get("player")
    counterpart = payload.get("counterpart")
    participants = payload.get("participating_countries", [])
    if not isinstance(participants, list) or len(participants) > 20:
        raise ValueError("invalid_participating_countries")
    if not participants:
        participants = [counterpart]
    if not isinstance(counterpart, str) or counterpart not in participants:
        raise ValueError("counterpart_participant_mismatch")

    # Validate the complete set before mutating state.
    validated = []
    seen = set()
    for country in participants:
        if not isinstance(country, str) or not _country_exists(state, country):
            raise ValueError("unknown_ai_participant")
        if country == player:
            raise ValueError("ai_participant_cannot_be_player")
        if country not in seen:
            seen.add(country)
            validated.append(country)
    if not validated:
        raise ValueError("no_ai_participants")

    created = []
    skipped = []
    for country in validated:
        try:
            result = create_invitation(state, country, player, origin="ai")
            created.append(result["proposal"])
        except ValueError as exc:
            if str(exc) == "duplicate_pending_invitation":
                skipped.append(country)
            else:
                raise
    if not created and skipped:
        raise ValueError("all_participant_invitations_already_pending")
    return dict(
        ok=True,
        proposals=[dict(item) for item in created],
        skipped_countries=skipped,
    )


def build_independent_review_task(state, proposal):
    """Build one country-specific, non-operational AI review task.

    Resolve the invitation from trusted state instead of trusting a possibly
    stale caller copy. Each invitation is reviewed independently.
    """
    if not isinstance(state, dict) or not isinstance(proposal, dict):
        raise ValueError("invalid_review_input")
    proposal_id = proposal.get("id")
    if not isinstance(proposal_id, str) or not proposal_id:
        raise ValueError("invitation_not_found")
    stored = None
    for item in _records(state):
        if isinstance(item, dict) and item.get("id") == proposal_id:
            stored = item
            break
    if stored is None:
        raise ValueError("invitation_not_found")
    if stored.get("status") != "pending":
        raise ValueError("invitation_not_pending")
    reviewer = stored.get("recipient")
    requester = stored.get("initiator")
    if not _country_exists(state, reviewer) or not _country_exists(state, requester):
        raise ValueError("unknown_review_country")
    if reviewer == state.get("player"):
        raise ValueError("player_country_is_not_ai_reviewer")
    country = state.get("world", {}).get(reviewer)
    if not isinstance(country, dict):
        raise ValueError("review_country_data_unavailable")
    return {
        "task": "independent_diplomatic_review",
        "invitation_id": str(stored.get("id", ""))[:40],
        "reviewing_country": reviewer,
        "requesting_country": requester,
        "player_country": str(state.get("player", ""))[:80],
        "reviewing_country_context": {
            "region": str(country.get("region") or "")[:80],
            "economy": _safe_number(country.get("eco")),
            "stability": _safe_number(country.get("stab")),
        },
        "game_date": _date(state),
        "decision_options": ["accept", "decline", "pending"],
        "instruction": (
            "Assess only this country's political position independently. "
            "Do not infer consent from alliances or other countries' decisions. "
            "Return a non-binding recommendation; do not change game state. "
            "No operational or military execution details."
        ),
    }

def record_ai_review_decision(state, proposal_id, reviewer_country,
                                decision, summary="", requesting_country=None):
    """Persist one validated AI country's abstract political position."""
    if decision not in ("accept", "decline", "pending"):
        raise ValueError("invalid_ai_review_decision")
    if not isinstance(summary, str):
        raise ValueError("invalid_ai_review_summary")
    summary = summary.strip()[:500]
    if not isinstance(state, dict) or not _country_exists(state, reviewer_country):
        raise ValueError("unknown_review_country")
    if reviewer_country == state.get("player"):
        raise ValueError("player_cannot_be_ai_reviewer")
    proposal = None
    for item in _records(state):
        if isinstance(item, dict) and item.get("id") == proposal_id:
            proposal = item
            break
    if proposal is None:
        raise ValueError("invitation_not_found")
    if proposal.get("recipient") != reviewer_country:
        raise ValueError("reviewer_country_mismatch")
    if (requesting_country is not None
            and proposal.get("initiator") != requesting_country):
        raise ValueError("requesting_country_mismatch")
    expected_status = {"accept": "accepted", "decline": "declined",
                       "pending": "pending"}[decision]
    if proposal.get("status") != "pending":
        # A durable save may succeed just before delivery acknowledgement.
        # Permit an exact replay, but never let a later response overwrite it.
        if (proposal.get("decision_source") == "ai_recommendation"
                and proposal.get("decision_by") == reviewer_country
                and proposal.get("status") == expected_status
                and proposal.get("decision_summary", "") == summary):
            return dict(ok=True, duplicate=True, proposal=dict(proposal))
        raise ValueError("invitation_already_decided")
    proposal["status"] = expected_status
    proposal["decision_by"] = reviewer_country
    proposal["decision_source"] = "ai_recommendation"
    proposal["decision_summary"] = summary
    proposal["decision_date"] = _date(state)
    proposal["updated_date"] = _date(state)
    return dict(ok=True, proposal=dict(proposal))


def build_agreement_review_task(state, proposal_id, reviewing_country):
    """Build an isolated, non-binding review task for one agreement party."""
    if not isinstance(state, dict) or not _country_exists(state, reviewing_country):
        raise ValueError("unknown_review_country")
    proposal = next((item for item in state.get("agreement_proposals", [])
                     if isinstance(item, dict) and item.get("id") == proposal_id), None)
    if proposal is None or proposal.get("status") != "pending":
        raise ValueError("agreement_not_pending")
    parties = proposal.get("parties") or []
    if reviewing_country not in parties or reviewing_country == state.get("player"):
        raise ValueError("invalid_agreement_reviewer")
    if reviewing_country in proposal.get("accepted_by", []) or reviewing_country in proposal.get("rejected_by", []):
        raise ValueError("agreement_party_already_decided")
    country = state.get("world", {}).get(reviewing_country)
    if not isinstance(country, dict):
        raise ValueError("review_country_data_unavailable")
    return {
        "task": "independent_agreement_review",
        "proposal_id": str(proposal_id)[:40],
        "reviewing_country": reviewing_country,
        "requesting_country": str(proposal.get("initiator") or "")[:80],
        "parties": [str(item)[:80] for item in parties[:20]],
        "agreement_kind": proposal.get("kind"),
        "agreement_type": str(proposal.get("pact_type") or proposal.get("name") or "")[:80],
        "game_date": _date(state),
        "reviewing_country_context": {
            "region": str(country.get("region") or "")[:80],
            "economy": _safe_number(country.get("eco")),
            "stability": _safe_number(country.get("stab")),
        },
        "decision_options": ["accept", "reject"],
        "instruction": "Assess only this country independently. Do not infer another party decision. Return a non-binding political recommendation; do not mutate game state or provide operational military details.",
    }

def build_proactive_diplomacy_task(state, country_name):
    """Build one isolated AI country's optional civilian/political initiative task."""
    if not isinstance(state, dict) or not _country_exists(state, country_name):
        raise ValueError("unknown_initiative_country")
    if country_name == state.get("player"):
        raise ValueError("player_is_not_ai_initiator")
    country = state.get("world", {}).get(country_name)
    if not isinstance(country, dict):
        raise ValueError("initiative_country_data_unavailable")
    player = state.get("player")
    if not _country_exists(state, player):
        raise ValueError("invalid_player_country")
    return {
        "task": "proactive_diplomatic_initiative",
        "initiating_country": country_name,
        "counterpart": player,
        "game_date": _date(state),
        "country_context": {
            "region": str(country.get("region") or "")[:80],
            "economy": _safe_number(country.get("eco")),
            "stability": _safe_number(country.get("stab")),
        },
        "allowed_initiative_types": [
            "political_support", "mediation", "humanitarian_support",
            "civilian_economic_support"
        ],
        "instruction": (
            "Independently decide whether your country has a credible reason "
            "to make one optional, high-level diplomatic offer to the player "
            "country. Consider only this country's supplied context and public "
            "game facts. Do not infer another country's position. If no useful "
            "offer exists, return no_offer=true. Never propose military action, "
            "weapons, combat, targeting, deployment or operational logistics. "
            "An offer is only a proposal and requires explicit player review."
        ),
    }


def create_ai_diplomatic_initiative(state, payload):
    """Store a validated non-binding political/civilian offer from one AI country."""
    if not isinstance(state, dict) or not isinstance(payload, dict):
        raise ValueError("invalid_initiative_payload")
    if payload.get("no_offer") is True:
        return dict(ok=True, no_offer=True)
    initiator = payload.get("initiating_country")
    counterpart = payload.get("counterpart")
    kind = payload.get("support_category")
    allowed = ("political_support", "mediation",
               "humanitarian_support", "civilian_economic_support")
    if not _country_exists(state, initiator) or initiator == state.get("player"):
        raise ValueError("invalid_initiative_initiator")
    if counterpart != state.get("player"):
        raise ValueError("initiative_counterpart_mismatch")
    if kind not in allowed:
        raise ValueError("initiative_type_not_allowed")
    topic = payload.get("topic")
    summary = payload.get("proposal_summary")
    if not isinstance(topic, str) or not topic.strip() or len(topic) > 160:
        raise ValueError("invalid_initiative_topic")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 700:
        raise ValueError("invalid_initiative_summary")
    records = state.setdefault("ai_diplomatic_initiatives", [])
    if not isinstance(records, list):
        records = []
        state["ai_diplomatic_initiatives"] = records
    for item in records:
        if (isinstance(item, dict) and item.get("initiator") == initiator
                and item.get("topic") == topic
                and item.get("status") == "pending"):
            raise ValueError("duplicate_pending_initiative")
    sequence = int(state.get("ai_diplomatic_initiative_sequence", 0)) + 1
    state["ai_diplomatic_initiative_sequence"] = sequence
    item = {
        "id": "adi-%06d-%s" % (sequence, uuid.uuid4().hex[:8]),
        "initiator": initiator,
        "recipient": counterpart,
        "kind": kind,
        "topic": topic.strip(),
        "summary": summary.strip(),
        "status": "pending",
        "created_date": _date(state),
        "decision": None,
    }
    records.append(item)
    if len(records) > 100:
        del records[:-100]
    return dict(ok=True, initiative=dict(item))


def decide_ai_diplomatic_initiative(state, initiative_id, decision):
    if decision not in ("accept", "decline"):
        raise ValueError("invalid_initiative_decision")
    records = state.get("ai_diplomatic_initiatives")
    if not isinstance(records, list):
        raise ValueError("initiative_not_found")
    for item in records:
        if isinstance(item, dict) and item.get("id") == initiative_id:
            if item.get("status") != "pending":
                raise ValueError("initiative_already_decided")
            item["status"] = "accepted" if decision == "accept" else "declined"
            item["decision"] = decision
            item["decision_date"] = _date(state)
            for conversation in state.get("ai_diplomatic_conversations", []):
                if (isinstance(conversation, dict)
                        and conversation.get("initiative_id") == initiative_id):
                    conversation["status"] = "closed"
                    conversation["pending_request_id"] = None
                    conversation["updated_date"] = _date(state)
            return dict(ok=True, initiative=dict(item))
    raise ValueError("initiative_not_found")


def public_initiatives_snapshot(state, limit=50):
    if not isinstance(state, dict):
        return []
    records = state.get("ai_diplomatic_initiatives")
    if not isinstance(records, list):
        return []
    try:
        count = max(0, min(int(limit), 100))
    except (TypeError, ValueError):
        count = 50
    return [dict(item) for item in records[-count:]
            if isinstance(item, dict)] if count else []


def _safe_number(value):
    try:
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            return 0.0
        return round(max(-1000000000.0, min(1000000000.0, number)), 2)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def create_ai_invitation_from_diplomacy(state, payload):
    """Backward-compatible singular wrapper; rejects multi-country results."""
    result = create_ai_invitations_from_diplomacy(state, payload)
    if len(result["proposals"]) != 1 or result["skipped_countries"]:
        raise ValueError("multiple_country_invitations_created")
    return dict(ok=True, proposal=result["proposals"][0])


# ---------------------------------------------------------------------------
# Live chat attached to one pending AI diplomatic initiative.
# Messages are private to the player and the named AI country.
_CHAT_LIMIT = 120
_CHAT_MESSAGE_LIMIT = 1000


def start_initiative_conversation(state, initiative_id):
    """Create or return a persistent chat for one pending offer."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    initiative = None
    for item in state.get("ai_diplomatic_initiatives", []):
        if isinstance(item, dict) and item.get("id") == initiative_id:
            initiative = item
            break
    if initiative is None:
        raise ValueError("initiative_not_found")
    if initiative.get("recipient") != state.get("player"):
        raise ValueError("initiative_not_for_player")
    if initiative.get("status") != "pending":
        raise ValueError("initiative_not_pending")
    sessions = state.setdefault("ai_diplomatic_conversations", [])
    for session in sessions:
        if (isinstance(session, dict)
                and session.get("initiative_id") == initiative_id):
            return dict(ok=True, conversation=copy.deepcopy(session), created=False)
    sequence = int(state.get("ai_diplomatic_conversation_sequence", 0)) + 1
    state["ai_diplomatic_conversation_sequence"] = sequence
    conversation = {
        "id": "adc-%06d-%s" % (sequence, uuid.uuid4().hex[:8]),
        "initiative_id": initiative_id,
        "player_country": state.get("player"),
        "ai_country": initiative.get("initiator"),
        "status": "open",
        "messages": [{
            "id": uuid.uuid4().hex[:12],
            "sender": "ai",
            "country": initiative.get("initiator"),
            "text": str(initiative.get("summary", ""))[:700],
            "created_date": _date(state),
        }],
        "pending_request_id": None,
        "created_date": _date(state),
        "updated_date": _date(state),
    }
    sessions.append(conversation)
    if len(sessions) > 100:
        del sessions[:-100]
    return dict(ok=True, conversation=copy.deepcopy(conversation), created=True)


def add_player_chat_message(state, conversation_id, message):
    """Append a player turn and return a bounded, isolated AI task payload."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message_required")
    message = message.strip()
    if len(message) > _CHAT_MESSAGE_LIMIT:
        raise ValueError("message_too_long")
    conversation = None
    for item in state.get("ai_diplomatic_conversations", []):
        if isinstance(item, dict) and item.get("id") == conversation_id:
            conversation = item
            break
    if conversation is None:
        raise ValueError("conversation_not_found")
    if conversation.get("player_country") != state.get("player"):
        raise ValueError("conversation_player_mismatch")
    if conversation.get("status") != "open":
        raise ValueError("conversation_closed")
    if conversation.get("pending_request_id"):
        raise ValueError("ai_reply_pending")
    initiative = None
    for item in state.get("ai_diplomatic_initiatives", []):
        if isinstance(item, dict) and item.get("id") == conversation.get("initiative_id"):
            initiative = item
            break
    if initiative is None or initiative.get("status") != "pending":
        raise ValueError("initiative_not_pending")
    history = conversation.setdefault("messages", [])
    if len(history) >= _CHAT_LIMIT:
        raise ValueError("conversation_message_limit")
    history.append({
        "id": uuid.uuid4().hex[:12], "sender": "player",
        "country": state.get("player"), "text": message,
        "created_date": _date(state),
    })
    conversation["updated_date"] = _date(state)
    return {
        "task": "initiative_chat_turn",
        "conversation_id": conversation.get("id"),
        "initiative_id": initiative.get("id"),
        "initiating_country": initiative.get("initiator"),
        "counterpart": state.get("player"),
        "topic": initiative.get("topic"),
        "proposal_summary": initiative.get("summary"),
        "chat_history": [
            {"speaker": ("player" if m.get("sender") == "player" else initiative.get("initiator")),
             "text": str(m.get("text", ""))[:300]}
            for m in history[-5:] if isinstance(m, dict)
        ],
        "instruction": (
            "Continue this private in-game diplomatic conversation as the named AI country. "
            "Respond naturally to the latest player message, consider reasonable counteroffers, "
            "questions and clarifications, and remain consistent with the supplied offer and "
            "conversation history. Do not claim an agreement exists. Only the player can accept "
            "or decline the pending offer. Keep discussion to political, civilian economic, "
            "humanitarian, mediation and peace-related topics. Do not provide operational "
            "military, weapons, attack, targeting or deployment guidance."
        ),
    }


_INBOX_CHAT_TYPES = (
    "request", "treaty_offer", "alliance_invite",
    "meeting_request", "conversation"
)


def start_inbox_message_conversation(state, message_id):
    """Start a private, non-operational chat for one reply-enabled incoming request."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    message = next((
        item for item in state.get("inbox_messages", [])
        if isinstance(item, dict) and item.get("id") == message_id
    ), None)
    if message is None:
        raise ValueError("inbox_message_not_found")
    sender = message.get("sender_country")
    if (sender == state.get("player") or not _country_exists(state, sender)
            or message.get("message_type") not in _INBOX_CHAT_TYPES
            or message.get("response_allowed") is not True):
        raise ValueError("inbox_message_not_chat_eligible")
    sessions = state.setdefault("ai_diplomatic_conversations", [])
    for session in sessions:
        if (isinstance(session, dict)
                and session.get("inbox_message_id") == message_id
                and session.get("player_country") == state.get("player")):
            return dict(ok=True, conversation=copy.deepcopy(session), created=False)
    sequence = int(state.get("ai_diplomatic_conversation_sequence", 0)) + 1
    state["ai_diplomatic_conversation_sequence"] = sequence
    title = str(message.get("title") or "درخواست دیپلماتیک")[:160]
    body = str(message.get("body") or "")[:700]
    conversation = {
        "id": "adc-%06d-%s" % (sequence, uuid.uuid4().hex[:8]),
        "conversation_type": "inbox_message",
        "inbox_message_id": message_id,
        "initiative_id": None,
        "player_country": state.get("player"),
        "ai_country": sender,
        "status": "open",
        "topic": title,
        "messages": [{
            "id": uuid.uuid4().hex[:12], "sender": "ai",
            "country": sender, "text": body or title,
            "created_date": _date(state),
        }],
        "pending_request_id": None,
        "created_date": _date(state),
        "updated_date": _date(state),
    }
    sessions.append(conversation)
    if len(sessions) > 100:
        del sessions[:-100]
    return dict(ok=True, conversation=copy.deepcopy(conversation), created=True)


def add_inbox_chat_message(state, conversation_id, message):
    """Append a player message and create an isolated diplomacy-only AI task."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message_required")
    message = message.strip()
    if len(message) > _CHAT_MESSAGE_LIMIT:
        raise ValueError("message_too_long")
    conversation = next((
        item for item in state.get("ai_diplomatic_conversations", [])
        if isinstance(item, dict) and item.get("id") == conversation_id
    ), None)
    if conversation is None:
        raise ValueError("conversation_not_found")
    if conversation.get("conversation_type") != "inbox_message":
        raise ValueError("wrong_conversation_type")
    if conversation.get("player_country") != state.get("player"):
        raise ValueError("conversation_player_mismatch")
    if conversation.get("status") != "open":
        raise ValueError("conversation_closed")
    if conversation.get("pending_request_id"):
        raise ValueError("ai_reply_pending")
    source = next((
        item for item in state.get("inbox_messages", [])
        if isinstance(item, dict)
        and item.get("id") == conversation.get("inbox_message_id")
    ), None)
    if (source is None or source.get("sender_country") != conversation.get("ai_country")
            or source.get("response_allowed") is not True
            or source.get("message_type") not in _INBOX_CHAT_TYPES):
        raise ValueError("inbox_request_not_available")
    history = conversation.setdefault("messages", [])
    if len(history) >= _CHAT_LIMIT:
        raise ValueError("conversation_message_limit")
    history.append({
        "id": uuid.uuid4().hex[:12], "sender": "player",
        "country": state.get("player"), "text": message,
        "created_date": _date(state),
    })
    conversation["updated_date"] = _date(state)
    return {
        "task": "inbox_message_chat_turn",
        "conversation_id": conversation.get("id"),
        "inbox_message_id": source.get("id"),
        "initiating_country": source.get("sender_country"),
        "counterpart": state.get("player"),
        "message_type": source.get("message_type"),
        "topic": str(source.get("title") or "درخواست دیپلماتیک")[:160],
        "request_summary": str(source.get("body") or "")[:700],
        "chat_history": [
            {"speaker": ("player" if m.get("sender") == "player"
                         else source.get("sender_country")),
             "text": str(m.get("text", ""))[:300]}
            for m in history[-5:] if isinstance(m, dict)
        ],
        "instruction": (
            "Continue a private, high-level diplomatic conversation as the named AI country. "
            "Address the supplied incoming message and the latest player message. Discuss only "
            "political dialogue, peaceful treaty terms, mediation, humanitarian support and "
            "civilian economic cooperation. Never claim an agreement has been accepted or alter "
            "the request status. Only explicit player controls can decide a request. Do not "
            "provide military, weapons, combat, targeting, deployment or operational guidance."
        ),
    }



# Private chat for one abstract political participation proposal.
def start_conflict_proposal_conversation(state, proposal_id):
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    proposal = next((x for x in _records(state) if isinstance(x, dict) and x.get("id") == proposal_id), None)
    if (proposal is None or proposal.get("status") != "pending"
            or proposal.get("recipient") != state.get("player")
            or proposal.get("origin") != "ai"
            or not _country_exists(state, proposal.get("initiator"))):
        raise ValueError("proposal_not_chat_eligible")
    sessions = state.setdefault("ai_diplomatic_conversations", [])
    for session in sessions:
        if (isinstance(session, dict) and session.get("conversation_type") == "conflict_proposal"
                and session.get("proposal_id") == proposal_id
                and session.get("player_country") == state.get("player")):
            return dict(ok=True, conversation=copy.deepcopy(session), created=False)
    sequence = int(state.get("ai_diplomatic_conversation_sequence", 0)) + 1
    state["ai_diplomatic_conversation_sequence"] = sequence
    conversation = {
        "id": "adc-%06d-%s" % (sequence, uuid.uuid4().hex[:8]),
        "conversation_type": "conflict_proposal", "proposal_id": proposal_id,
        "initiative_id": None, "inbox_message_id": None,
        "player_country": state.get("player"), "ai_country": proposal.get("initiator"),
        "status": "open", "topic": "Political discussion of proposal",
        "messages": [{"id": uuid.uuid4().hex[:12], "sender": "ai",
                      "country": proposal.get("initiator"),
                      "text": "We can discuss the political, diplomatic and humanitarian implications.",
                      "created_date": _date(state)}],
        "pending_request_id": None, "created_date": _date(state), "updated_date": _date(state),
    }
    sessions.append(conversation)
    if len(sessions) > 100:
        del sessions[:-100]
    return dict(ok=True, conversation=copy.deepcopy(conversation), created=True)


def add_conflict_proposal_chat_message(state, conversation_id, message):
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message_required")
    message = message.strip()
    if len(message) > _CHAT_MESSAGE_LIMIT:
        raise ValueError("message_too_long")
    conversation = next((x for x in state.get("ai_diplomatic_conversations", [])
                         if isinstance(x, dict) and x.get("id") == conversation_id), None)
    if (conversation is None or conversation.get("conversation_type") != "conflict_proposal"
            or conversation.get("player_country") != state.get("player")):
        raise ValueError("conversation_not_found")
    if conversation.get("status") != "open" or conversation.get("pending_request_id"):
        raise ValueError("conversation_not_ready")
    proposal = next((x for x in _records(state) if isinstance(x, dict)
                     and x.get("id") == conversation.get("proposal_id")), None)
    if (proposal is None or proposal.get("status") != "pending"
            or proposal.get("recipient") != state.get("player")
            or proposal.get("initiator") != conversation.get("ai_country")):
        raise ValueError("proposal_not_pending")
    history = conversation.setdefault("messages", [])
    if len(history) >= _CHAT_LIMIT:
        raise ValueError("conversation_message_limit")
    history.append({"id": uuid.uuid4().hex[:12], "sender": "player",
                    "country": state.get("player"), "text": message,
                    "created_date": _date(state)})
    conversation["updated_date"] = _date(state)
    return {
        "task": "conflict_proposal_chat_turn", "conversation_id": conversation.get("id"),
        "proposal_id": proposal.get("id"), "initiating_country": proposal.get("initiator"),
        "counterpart": state.get("player"), "topic": "Political discussion of a proposal",
        "proposal_status": "pending",
        "chat_history": [{"speaker": "player" if m.get("sender") == "player" else proposal.get("initiator"),
                          "text": str(m.get("text", ""))[:300]} for m in history[-5:] if isinstance(m, dict)],
        "instruction": ("Discuss only high-level political position, diplomatic implications, mediation, "
                        "ceasefire options, humanitarian consequences, sanctions and civilian impacts. "
                        "Do not change proposal status. No tactics, weapons, targeting, deployment, "
                        "combat logistics, attack planning or operational military guidance."),
    }


def build_chat_recovery_task(state, conversation_id, previous_request_id):
    """Rebuild a pending diplomatic chat turn from the trusted saved conversation."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    conversation = next((
        item for item in state.get("ai_diplomatic_conversations", [])
        if isinstance(item, dict) and item.get("id") == conversation_id
    ), None)
    if (conversation is None or conversation.get("player_country") != state.get("player")
            or conversation.get("status") != "open"
            or conversation.get("pending_request_id") != previous_request_id):
        raise ValueError("conversation_not_recoverable")
    history = conversation.get("messages")
    if not isinstance(history, list) or not history:
        raise ValueError("chat_history_missing")
    last = history[-1]
    if not isinstance(last, dict) or last.get("sender") != "player":
        raise ValueError("latest_chat_turn_not_player")
    chat_history = [
        {"speaker": ("player" if item.get("sender") == "player"
                     else conversation.get("ai_country")),
         "text": str(item.get("text", ""))[:300]}
        for item in history[-5:] if isinstance(item, dict)
    ]
    kind = conversation.get("conversation_type")
    if kind == "inbox_message":
        source = next((
            item for item in state.get("inbox_messages", [])
            if isinstance(item, dict)
            and item.get("id") == conversation.get("inbox_message_id")
        ), None)
        if (source is None or source.get("sender_country") != conversation.get("ai_country")
                or source.get("response_allowed") is not True
                or source.get("message_type") not in _INBOX_CHAT_TYPES):
            raise ValueError("inbox_request_not_available")
        return {
            "task": "inbox_message_chat_turn",
            "conversation_id": conversation.get("id"),
            "inbox_message_id": source.get("id"),
            "initiating_country": source.get("sender_country"),
            "counterpart": state.get("player"),
            "message_type": source.get("message_type"),
            "topic": str(source.get("title") or "درخواست دیپلماتیک")[:160],
            "request_summary": str(source.get("body") or "")[:700],
            "chat_history": [
                {"speaker": ("player" if item.get("sender") == "player"
                             else source.get("sender_country")),
                 "text": str(item.get("text", ""))[:300]}
                for item in history[-5:] if isinstance(item, dict)
            ],
            "instruction": (
                "Continue a private, high-level diplomatic conversation as the named AI country. "
                "Discuss only political dialogue, peaceful treaty terms, mediation, humanitarian "
                "support and civilian economic cooperation. Do not claim an agreement has been "
                "accepted or alter request status. No military or operational guidance."
            ),
        }
    if kind == "conflict_proposal":
        proposal = next((
            item for item in _records(state)
            if isinstance(item, dict) and item.get("id") == conversation.get("proposal_id")
        ), None)
        if (proposal is None or proposal.get("status") != "pending"
                or proposal.get("recipient") != state.get("player")
                or proposal.get("origin") != "ai"
                or proposal.get("initiator") != conversation.get("ai_country")):
            raise ValueError("proposal_not_pending")
        return {
            "task": "conflict_proposal_chat_turn",
            "conversation_id": conversation.get("id"),
            "proposal_id": proposal.get("id"),
            "initiating_country": proposal.get("initiator"),
            "counterpart": state.get("player"),
            "topic": "Political discussion of a proposal",
            "proposal_status": "pending",
            "chat_history": chat_history,
            "instruction": (
                "Discuss only high-level political position, diplomatic implications, mediation, "
                "ceasefire options, humanitarian consequences, sanctions and civilian impacts. "
                "Do not change proposal status. No tactics, weapons, targeting, deployment, "
                "combat logistics or operational military guidance."
            ),
        }
    if kind not in (None, "initiative"):
        raise ValueError("invalid_conversation_type")
    initiative = next((
        item for item in state.get("ai_diplomatic_initiatives", [])
        if isinstance(item, dict) and item.get("id") == conversation.get("initiative_id")
    ), None)
    if (initiative is None or initiative.get("status") != "pending"
            or initiative.get("initiator") != conversation.get("ai_country")
            or initiative.get("recipient") != state.get("player")):
        raise ValueError("initiative_not_pending")
    return {
        "task": "initiative_chat_turn",
        "conversation_id": conversation.get("id"),
        "initiative_id": initiative.get("id"),
        "initiating_country": initiative.get("initiator"),
        "counterpart": state.get("player"),
        "topic": initiative.get("topic"),
        "proposal_summary": initiative.get("summary"),
        "chat_history": chat_history,
        "instruction": (
            "Continue this private in-game diplomatic conversation as the named AI country. "
            "Respond to the latest player message and remain consistent with the supplied offer. "
            "Do not claim an agreement exists. The player alone decides the pending offer. "
            "Keep discussion to political, civilian economic, humanitarian, mediation and peace "
            "topics. Do not provide operational military, weapons, attack, targeting or deployment guidance."
        ),
    }


def public_player_conversation(state, conversation_id):
    if not isinstance(state, dict):
        return None
    for item in state.get("ai_diplomatic_conversations", []):
        if (isinstance(item, dict) and item.get("id") == conversation_id
                and item.get("player_country") == state.get("player")):
            return copy.deepcopy(item)
    return None


def replace_chat_pending_request(state, conversation_id, previous_request_id,
                                 replacement_request_id):
    """Replace a restarted chat request only when its saved binding still matches."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    if (not isinstance(replacement_request_id, str)
            or not replacement_request_id.strip()
            or len(replacement_request_id) > 80):
        raise ValueError("invalid_chat_request_id")
    for item in state.get("ai_diplomatic_conversations", []):
        if not isinstance(item, dict) or item.get("id") != conversation_id:
            continue
        if (item.get("player_country") != state.get("player")
                or item.get("status") != "open"
                or item.get("pending_request_id") != previous_request_id):
            raise ValueError("conversation_recovery_binding_mismatch")
        kind = item.get("conversation_type")
        if kind == "conflict_proposal":
            source = next((entry for entry in _records(state)
                           if isinstance(entry, dict)
                           and entry.get("id") == item.get("proposal_id")), None)
            if (source is None or source.get("status") != "pending"
                    or source.get("recipient") != state.get("player")
                    or source.get("initiator") != item.get("ai_country")):
                raise ValueError("proposal_not_pending")
        elif kind == "inbox_message":
            source = next((entry for entry in state.get("inbox_messages", [])
                           if isinstance(entry, dict)
                           and entry.get("id") == item.get("inbox_message_id")), None)
            if (source is None or source.get("sender_country") != item.get("ai_country")
                    or source.get("response_allowed") is not True
                    or source.get("message_type") not in _INBOX_CHAT_TYPES):
                raise ValueError("inbox_request_not_available")
        elif kind in (None, "initiative"):
            source = next((entry for entry in state.get("ai_diplomatic_initiatives", [])
                           if isinstance(entry, dict)
                           and entry.get("id") == item.get("initiative_id")), None)
            if (source is None or source.get("status") != "pending"
                    or source.get("initiator") != item.get("ai_country")
                    or source.get("recipient") != item.get("player_country")):
                raise ValueError("initiative_not_pending")
        else:
            raise ValueError("invalid_conversation_type")
        item["pending_request_id"] = replacement_request_id
        item["updated_date"] = _date(state)
        return copy.deepcopy(item)
    raise ValueError("conversation_not_found")


def set_chat_pending_request(state, conversation_id, request_id):
    """Bind one queued provider request to the correct live player conversation."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 80:
        raise ValueError("invalid_chat_request_id")
    for item in state.get("ai_diplomatic_conversations", []):
        if isinstance(item, dict) and item.get("id") == conversation_id:
            if item.get("player_country") != state.get("player"):
                raise ValueError("conversation_player_mismatch")
            if item.get("status") != "open" or item.get("pending_request_id"):
                raise ValueError("conversation_not_ready")
            if item.get("conversation_type") == "conflict_proposal":
                proposal = next((entry for entry in _records(state) if isinstance(entry, dict) and entry.get("id") == item.get("proposal_id")), None)
                if (proposal is None or proposal.get("status") != "pending" or proposal.get("recipient") != state.get("player") or proposal.get("initiator") != item.get("ai_country")):
                    raise ValueError("proposal_not_pending")
            elif item.get("conversation_type") == "inbox_message":
                source = next((
                    message for message in state.get("inbox_messages", [])
                    if isinstance(message, dict)
                    and message.get("id") == item.get("inbox_message_id")
                ), None)
                if (source is None or source.get("sender_country") != item.get("ai_country")
                        or source.get("response_allowed") is not True
                        or source.get("message_type") not in _INBOX_CHAT_TYPES):
                    raise ValueError("inbox_request_not_available")
            elif item.get("conversation_type") in (None, "initiative"):
                initiative = next((
                    offer for offer in state.get("ai_diplomatic_initiatives", [])
                    if isinstance(offer, dict)
                    and offer.get("id") == item.get("initiative_id")
                ), None)
                if (initiative is None or initiative.get("status") != "pending"
                        or initiative.get("initiator") != item.get("ai_country")
                        or initiative.get("recipient") != item.get("player_country")):
                    raise ValueError("initiative_not_pending")
            else:
                raise ValueError("invalid_conversation_type")
            item["pending_request_id"] = request_id.strip()
            item["last_error"] = None
            return copy.deepcopy(item)
    raise ValueError("conversation_not_found")


def record_ai_chat_reply(state, conversation_id, request_id, reply):
    """Commit a provider reply only while its original diplomatic source is valid."""
    if not isinstance(state, dict):
        raise ValueError("active_game_required")
    if not isinstance(reply, str) or not reply.strip() or len(reply) > 4000:
        raise ValueError("invalid_ai_reply")
    for item in state.get("ai_diplomatic_conversations", []):
        if isinstance(item, dict) and item.get("id") == conversation_id:
            if item.get("player_country") != state.get("player"):
                raise ValueError("conversation_player_mismatch")
            if item.get("pending_request_id") != request_id:
                raise ValueError("chat_request_mismatch")
            if item.get("status") != "open":
                raise ValueError("conversation_closed")
            conversation_type = item.get("conversation_type")
            if conversation_type == "conflict_proposal":
                source = next((entry for entry in _records(state)
                               if isinstance(entry, dict)
                               and entry.get("id") == item.get("proposal_id")), None)
                if (source is None or source.get("status") != "pending"
                        or source.get("recipient") != state.get("player")
                        or source.get("initiator") != item.get("ai_country")):
                    raise ValueError("proposal_not_pending")
            elif conversation_type == "inbox_message":
                source = next((message for message in state.get("inbox_messages", [])
                               if isinstance(message, dict)
                               and message.get("id") == item.get("inbox_message_id")), None)
                if (source is None
                        or source.get("sender_country") != item.get("ai_country")
                        or source.get("response_allowed") is not True
                        or source.get("message_type") not in _INBOX_CHAT_TYPES):
                    raise ValueError("inbox_request_not_available")
            elif conversation_type in (None, "initiative"):
                source = next((offer for offer in state.get("ai_diplomatic_initiatives", [])
                               if isinstance(offer, dict)
                               and offer.get("id") == item.get("initiative_id")), None)
                if (source is None or source.get("status") != "pending"
                        or source.get("initiator") != item.get("ai_country")
                        or source.get("recipient") != state.get("player")):
                    raise ValueError("initiative_not_pending")
            else:
                raise ValueError("invalid_conversation_type")
            item.setdefault("messages", []).append({
                "id": uuid.uuid4().hex[:12], "sender": "ai",
                "country": item.get("ai_country"), "text": reply.strip(),
                "created_date": _date(state),
            })
            item["pending_request_id"] = None
            item["updated_date"] = _date(state)
            if len(item["messages"]) > _CHAT_LIMIT:
                del item["messages"][:-_CHAT_LIMIT]
            return copy.deepcopy(item)
    raise ValueError("conversation_not_found")


def public_initiative_conversation(state, conversation_id):
    if not isinstance(state, dict):
        return None
    for item in state.get("ai_diplomatic_conversations", []):
        if (isinstance(item, dict) and item.get("id") == conversation_id
                and item.get("player_country") == state.get("player")):
            return copy.deepcopy(item)
    return None



def _meeting_chat_history(messages, participants):
    """Return a bounded, participant-only history with a strict field allowlist."""
    if not isinstance(messages, list):
        return []
    allowed = set(item for item in participants if isinstance(item, str))
    history = []
    for item in messages[-12:]:
        if not isinstance(item, dict):
            continue
        sender = item.get("sender_country")
        body = item.get("body")
        sequence = item.get("sequence")
        if (sender not in allowed or not isinstance(body, str)
                or not body.strip() or isinstance(sequence, bool)):
            continue
        try:
            sequence = int(sequence)
        except (TypeError, ValueError, OverflowError):
            continue
        if sequence < 1:
            continue
        history.append({
            "sender_country": sender[:80],
            "body": body[:1000],
            "sequence": sequence,
        })
    return history


def build_meeting_chat_task(state, session, responding_country):
    """Build a bounded reply task for one AI participant in a due meeting."""
    if not isinstance(state, dict) or not isinstance(session, dict):
        raise ValueError("invalid_meeting_chat_input")
    meeting_id = session.get("id")
    matches = [item for item in state.get("conversation_sessions", [])
               if isinstance(item, dict) and item.get("id") == meeting_id]
    if (not isinstance(meeting_id, str) or not meeting_id or len(matches) != 1
            or matches[0].get("meeting_status") != "due"
            or not matches[0].get("chat_enabled") or not state.get("live_ai_active")):
        raise ValueError("meeting_chat_not_active")
    stored = matches[0]
    player = state.get("player")
    if responding_country == player or responding_country not in (stored.get("participants") or []):
        raise ValueError("invalid_meeting_chat_participant")
    messages = stored.get("messages") or []
    if not isinstance(messages, list) or not messages:
        raise ValueError("meeting_chat_has_no_messages")
    latest = messages[-1]
    if not isinstance(latest, dict) or latest.get("sender_country") != player:
        raise ValueError("latest_meeting_message_not_from_player")
    history = _meeting_chat_history(messages, stored.get("participants") or [])
    return {
        "task": "meeting_chat_turn",
        "meeting_id": meeting_id,
        "responding_country": responding_country,
        "perspective_mode": "independent_national_interest",
        "counterpart": str(player or "")[:80],
        "topic": str(stored.get("topic") or "گفت‌وگوی دیپلماتیک")[:120],
        "visibility_mode": str(stored.get("visibility_mode") or "public")[:20],
        "in_reply_to_message_id": str(latest.get("id") or "")[:100],
        "chat_history": history,
        "instruction": "Reply as this country in the diplomatic meeting. Stay within peaceful political, economic, humanitarian and mediation topics. Do not decide agreements or claim a binding commitment.",
    }




def build_meeting_chat_recovery_task(state, meeting_id, responding_country,
                                     reply_to_message_id):
    """Rebuild one country's still-current reply from the trusted meeting thread."""
    if not isinstance(state, dict) or not state.get("live_ai_active"):
        raise ValueError("meeting_chat_recovery_inactive")
    matches = [item for item in state.get("conversation_sessions", [])
               if isinstance(item, dict) and item.get("id") == meeting_id]
    if len(matches) != 1:
        raise ValueError("meeting_chat_recovery_session_ambiguous")
    session = matches[0]
    player = state.get("player")
    if (session.get("meeting_status") != "due" or not session.get("chat_enabled")
            or responding_country == player
            or responding_country not in (session.get("participants") or [])):
        raise ValueError("meeting_chat_recovery_not_eligible")
    messages = session.get("messages") or []
    target_index = None
    for index, item in enumerate(messages):
        if isinstance(item, dict) and item.get("id") == reply_to_message_id:
            if item.get("sender_country") != player:
                raise ValueError("meeting_chat_recovery_anchor_not_player")
            target_index = index
            break
    if target_index is None or any(
            isinstance(item, dict) and item.get("sender_country") == player
            for item in messages[target_index + 1:]):
        raise ValueError("meeting_chat_recovery_turn_superseded")
    history = _meeting_chat_history(messages, session.get("participants") or [])
    return {
        "task": "meeting_chat_turn", "meeting_id": meeting_id,
        "responding_country": responding_country,
        "perspective_mode": "independent_national_interest",
        "counterpart": str(player or "")[:80],
        "topic": str(session.get("topic") or "گفت‌وگوی دیپلماتیک")[:120],
        "visibility_mode": str(session.get("visibility_mode") or "public")[:20],
        "in_reply_to_message_id": str(reply_to_message_id)[:100],
        "chat_history": history,
        "instruction": ("Resume this country's pending diplomatic reply. Stay within peaceful "
                        "political, economic, humanitarian and mediation topics. Do not decide "
                        "agreements or claim a binding commitment."),
    }

def build_meeting_review_task(state, session, reviewer_country):
    """Build an isolated, high-level political review for one meeting invitee."""
    if not isinstance(state, dict) or not isinstance(session, dict):
        raise ValueError("invalid_meeting_review_input")
    meeting_id = session.get("id")
    player = state.get("player")
    matches = [item for item in state.get("conversation_sessions", [])
               if isinstance(item, dict) and item.get("id") == meeting_id]
    if (not isinstance(meeting_id, str) or not meeting_id or len(matches) != 1
            or matches[0].get("meeting_status") != "pending_ai_acceptance"):
        raise ValueError("meeting_not_pending")
    stored = matches[0]
    if reviewer_country == player or reviewer_country not in (stored.get("participants") or []):
        raise ValueError("invalid_meeting_reviewer")
    if reviewer_country in (stored.get("meeting_party_decisions") or {}):
        raise ValueError("meeting_country_already_decided")
    country = (state.get("world") or {}).get(reviewer_country)
    if not isinstance(country, dict):
        raise ValueError("meeting_reviewer_context_unavailable")
    return {
        "task": "independent_meeting_review",
        "meeting_id": meeting_id,
        "reviewing_country": reviewer_country,
        "requesting_country": str(player or "")[:80],
        "counterpart": str(player or "")[:80],
        "topic": str(stored.get("topic") or "گفت‌وگوی دیپلماتیک")[:120],
        "meeting_date": str(stored.get("meeting_date") or "")[:20],
        "negotiation_type": str(stored.get("negotiation_type") or "standard")[:30],
        "visibility_mode": str(stored.get("visibility_mode") or "public")[:20],
        "reviewing_country_context": {
            "region": str(country.get("region") or "")[:80],
            "economy": _safe_number(country.get("eco")),
            "stability": _safe_number(country.get("stab")),
        },
        "game_date": _date(state),
        "decision_options": ["accept", "reject"],
        "instruction": "Assess only this country's political willingness to attend. Return a non-binding accept/reject recommendation. Do not infer another country's consent or describe military operations.",
    }
