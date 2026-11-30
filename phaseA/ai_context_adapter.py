# -*- coding: utf-8 -*-
"""Build a small, public-only context snapshot for the AI Manager.

This adapter deliberately avoids raw save data, private conversation sessions,
negotiation notes, credentials, military capability fields and event prose.
"""
import datetime
import math


_PUBLIC_PACT_TYPES = set((
    "trade", "cooperation", "transit", "economic",
    "security_dialogue", "ceasefire", "peace", "non_aggression",
    "conflict_deescalation", "political_support", "mediation",
    "ceasefire_support", "humanitarian_support", "civilian_economic_support",
    "direct_conflict_participation",
))
_MAX_COUNTRIES = 30
_MAX_EVENTS = 20
_MAX_TOPICS = 30


_PRIVATE_VISIBILITY_VALUES = set((
    "secret", "confidential", "private", "hidden", "nonpublic",
    "notpublic", "unpublished", "restricted",
    "محرمانه", "خصوصی", "مخفی", "غیرعلنی", "غیرعمومی",
))


def _normalize_visibility(value):
    """Normalize common separators and Persian joiners before classification."""
    if not isinstance(value, str):
        return ""
    normalized = value.strip().lower()
    for separator in ("-", "_", " ", "\u200c", "\u200f", "\u200e"):
        normalized = normalized.replace(separator, "")
    return normalized


def _is_public_visibility(record):
    """Fail closed for explicitly private records; legacy records remain public."""
    if not isinstance(record, dict):
        return False
    if record.get("is_public") is False or record.get("public") is False:
        return False
    for field in ("visibility_mode", "visibility"):
        if _normalize_visibility(record.get(field)) in _PRIVATE_VISIBILITY_VALUES:
            return False
    details = record.get("details")
    if isinstance(details, dict):
        for field in ("visibility_mode", "visibility"):
            if _normalize_visibility(details.get(field)) in _PRIVATE_VISIBILITY_VALUES:
                return False
    return True


def _is_public_linked_record(state, record):
    """Hide records linked to a private or missing negotiation session."""
    if not _is_public_visibility(record):
        return False
    linked_id = record.get("linked_session_id")
    if not linked_id:
        return True
    sessions = state.get("conversation_sessions")
    if not isinstance(sessions, list):
        return False
    matches = [
        item for item in sessions
        if isinstance(item, dict) and item.get("id") == linked_id
    ]
    # Duplicate IDs make the visibility owner ambiguous. Fail closed rather
    # than allowing a public duplicate to mask a confidential session.
    return len(matches) == 1 and _is_public_visibility(matches[0])


def _number(value, default=0.0):
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(result):
        return default
    return result


def _date_is_valid(value):
    try:
        datetime.date.fromisoformat(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _safe_event_metadata(state):
    result = []
    events = state.get("game_events")
    if not isinstance(events, list):
        return result
    for event in events[-_MAX_EVENTS:]:
        if not isinstance(event, dict) or not _is_public_linked_record(state, event):
            continue
        severity = int(max(1, min(5, _number(event.get("severity"), 1))))
        result.append({
            "id": str(event.get("id") or "")[:40],
            "category": str(event.get("category") or "general")[:60],
            "country": str(event.get("country") or "")[:80],
            "date": str(event.get("date") or "")[:20],
            "status": str(event.get("status") or "recorded")[:30],
            "severity": severity,
        })
    return result


def _public_topics(state):
    topics = []
    for record in state.get("pact_records", []) if isinstance(state.get("pact_records"), list) else []:
        if not isinstance(record, dict) or not _is_public_visibility(record):
            continue
        if record.get("status") != "active" or record.get("type") not in _PUBLIC_PACT_TYPES:
            continue
        members = record.get("members")
        if not isinstance(members, list):
            continue
        members = [str(name)[:80] for name in members if isinstance(name, str)]
        if len(members) < 2:
            continue
        topics.append({
            "kind": "active_" + str(record.get("type")),
            "status": "active",
            "parties": members[:12],
            "date": str(record.get("updated_date") or record.get("created_date") or "")[:20],
        })
    proposals = state.get("agreement_proposals")
    if isinstance(proposals, list):
        for proposal in proposals:
            if (not isinstance(proposal, dict) or not _is_public_visibility(proposal)
                    or proposal.get("status") != "pending"):
                continue
            parties = proposal.get("parties")
            if not isinstance(parties, list):
                continue
            parties = [str(name)[:80] for name in parties if isinstance(name, str)]
            if len(parties) < 2:
                continue
            proposal_kind = str(proposal.get("kind") or "agreement").lower()
            safe_kinds = set((
                "trade", "cooperation", "transit", "economic",
                "security_dialogue", "ceasefire", "peace",
                "non_aggression", "conflict_deescalation", "political_support",
                "mediation", "ceasefire_support", "humanitarian_support",
                "civilian_economic_support", "direct_conflict_participation",
            ))
            if proposal_kind not in safe_kinds:
                proposal_kind = "agreement"
            topics.insert(0, {
                "kind": proposal_kind,
                "status": "pending",
                "parties": parties[:12],
                "date": str(proposal.get("created_date") or "")[:20],
            })
            if len(topics) >= _MAX_TOPICS:
                break
    return topics[-_MAX_TOPICS:]


def _conflict_overview(state, world, engine):
    regions = {}
    for region in getattr(engine, "REGIONS", []):
        regions[str(region)] = {"participants": 0, "dyads": 0}
    raw = state.get("at_war")
    if isinstance(raw, list):
        seen = set()
        for index in range(0, len(raw) - 1, 2):
            left, right = raw[index], raw[index + 1]
            if not isinstance(left, str) or not isinstance(right, str):
                continue
            if left not in world or right not in world or left == right:
                continue
            if not isinstance(world.get(left), dict) or not isinstance(world.get(right), dict):
                continue
            pair = tuple(sorted((left, right)))
            if pair in seen:
                continue
            seen.add(pair)
            left_region = world[left].get("region")
            right_region = world[right].get("region")
            for region in set((left_region, right_region)):
                if region not in regions:
                    continue
                regions[region]["dyads"] += 1
                regions[region]["participants"] += 1
    broad = []
    for region, counts in regions.items():
        dyads = counts["dyads"]
        status = "stable" if dyads == 0 else ("tense" if dyads == 1 else "crisis")
        broad.append({
            "region": region,
            "status": status,
            "intensity": min(3, dyads),
            "summary": "%d recorded conflict pair(s)" % dyads,
        })
    total = len(seen) if isinstance(raw, list) else 0
    return {
        "summary": "%d abstract conflict pair(s) recorded across %d region(s)" % (
            total, sum(1 for item in regions.values() if item["dyads"] > 0)),
        "pair_count": total,
    }, broad


def _safe_calendar_metadata(state):
    """Expose dates/status for civilian calendar items, never titles/details."""
    result = []
    events = state.get("calendar_events")
    if not isinstance(events, list):
        return result
    allowed_categories = set(("meeting", "political", "economic", "trade",
                              "diplomatic", "social", "project", "other", "general"))
    for event in events:
        if not isinstance(event, dict) or not _is_public_linked_record(state, event):
            continue
        category = event.get("category")
        status = event.get("status")
        if category not in allowed_categories:
            continue
        due_date = str(event.get("due_date") or "")[:20]
        if status not in ("scheduled", "due") or not _date_is_valid(due_date):
            continue
        result.append({
            "id": str(event.get("id") or "")[:40],
            "category": category,
            "due_date": due_date,
            "status": status,
            "days_remaining": max(0, min(36500, int(_number(event.get("days_remaining"), 0)))),
        })
    result.sort(key=lambda item: (item["due_date"], item["id"]))
    return result[-30:]

def build_public_context(state, engine):
    """Return only the allowlisted, summarized fields accepted by AI Manager."""
    if not isinstance(state, dict):
        return {}

    world = state.get("world")
    if not isinstance(world, dict):
        world = {}
    player = state.get("player")
    player_country = world.get(player) if isinstance(player, str) else None
    if not isinstance(player_country, dict):
        player_country = {}

    valid_countries = []
    malformed = 0
    for name, country in world.items():
        if not isinstance(name, str) or not isinstance(country, dict):
            malformed += 1
            continue
        valid_countries.append((name, country))

    game_date = str(state.get("game_date") or "")
    game_clock = {
        "date": game_date[:20],
        "hour": max(0, min(23, int(_number(state.get("hour"), 0)))),
        "minute": max(0, min(59, int(_number(state.get("minute"), 0)))),
        "elapsed_days": max(0, int(_number(state.get("elapsed_days"), 0))),
        "over": bool(state.get("over", False)),
    }

    player_name = player if isinstance(player, str) else ""
    player_eco = _number(player_country.get("eco"))
    player_stability = _number(player_country.get("stab"))
    player_money = _number(player_country.get("money"))
    income_factor = _number(getattr(engine, "INCOME_K", 0.15), 0.15)
    daily_income = player_eco * income_factor
    if player_stability < 30:
        daily_income *= 0.5

    ranked = sorted(
        valid_countries,
        key=lambda item: _number(item[1].get("eco")),
        reverse=True,
    )
    selected = ranked[:_MAX_COUNTRIES]
    if player_name and all(name != player_name for name, _ in selected):
        if player_name in world and isinstance(world[player_name], dict):
            selected = selected[:-1] + [(player_name, world[player_name])]
    public_countries = []
    for name, country in selected:
        relation = 0
        if player_name and name != player_name:
            try:
                relation = _number(engine.get_rel(state, player_name, name))
            except Exception:
                relation = 0
        public_countries.append({
            "name": name[:80],
            "region": str(country.get("region") or "")[:100],
            "economy": round(_number(country.get("eco")), 1),
            "stability": round(_number(country.get("stab")), 1),
            "treasury": round(_number(country.get("money")), 1),
            "relation_to_player": round(relation, 1),
        })

    eco_values = [_number(country.get("eco")) for _, country in valid_countries]
    economy_summary = {
        "player": player_name[:80],
        "player_economy": round(player_eco, 1),
        "player_stability": round(player_stability, 1),
        "player_treasury": round(player_money, 1),
        "estimated_daily_income": round(daily_income, 2),
        "world_country_count": len(valid_countries),
        "world_average_economy": round(sum(eco_values) / len(eco_values), 2) if eco_values else 0,
        "top_economies": [
            {"country": name[:80], "economy": round(_number(country.get("eco")), 1)}
            for name, country in ranked[:5]
        ],
    }

    event_metadata = _safe_event_metadata(state)
    calendar_metadata = _safe_calendar_metadata(state)
    conflict_summary, broad_regions = _conflict_overview(state, world, engine)
    calendar = state.get("calendar_events")
    pacts = state.get("pact_records")
    proposals = state.get("agreement_proposals")
    inbox = state.get("inbox_messages")
    events = state.get("game_events")
    integrity = {
        "world_country_count": len(valid_countries),
        "player_present": bool(player_name and player_name in world),
        "malformed_country_records": malformed,
        "game_date_valid": _date_is_valid(game_date),
        "event_records": len(events) if isinstance(events, list) else 0,
    }
    subsystem_health = {
        "calendar_records": len(calendar) if isinstance(calendar, list) else 0,
        "active_pacts": sum(1 for item in pacts if isinstance(item, dict) and item.get("status") == "active") if isinstance(pacts, list) else 0,
        "pending_agreement_proposals": sum(1 for item in proposals if isinstance(item, dict) and item.get("status") == "pending") if isinstance(proposals, list) else 0,
        "inbox_records": len(inbox) if isinstance(inbox, list) else 0,
        "live_ai_enabled": bool(state.get("live_ai_active", False)),
    }

    return {
        "game_clock": game_clock,
        "state_integrity_summary": integrity,
        "subsystem_health": subsystem_health,
        "recent_system_events": event_metadata[-10:],
        "public_country_summaries": public_countries,
        "economy_summary": economy_summary,
        "active_diplomatic_topics": _public_topics(state),
        "public_events": event_metadata,
        "upcoming_calendar_events": calendar_metadata,
        "public_conflict_summary": conflict_summary,
        "broad_region_status": broad_regions,
    }
