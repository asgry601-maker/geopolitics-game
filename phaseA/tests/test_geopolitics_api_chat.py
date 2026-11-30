# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import io
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.abspath(os.path.dirname(__file__))
PHASE_A = os.path.dirname(HERE)
if PHASE_A not in sys.path:
    sys.path.insert(0, PHASE_A)

import geopolitics_api


class ConversationChatApiTests(unittest.TestCase):
    def test_meeting_chat_sync_summary_never_contains_message_body(self):
        summary = geopolitics_api._meeting_chat_delivery_summary(
            "CONFIDENTIAL-1", "Germany", {
                "id": "CONFIDENTIAL-1-M0002",
                "body": "SECRET_MEETING_REPLY",
                "visibility_mode": "confidential",
                "private_context": "SECRET_CONTEXT_VALUE",
            })
        self.assertEqual(summary, {
            "type": "meeting_chat_reply",
            "meeting_id": "CONFIDENTIAL-1",
            "country": "Germany",
            "message_id": "CONFIDENTIAL-1-M0002",
        })
        self.assertNotIn("SECRET_MEETING_REPLY", repr(summary))
        self.assertNotIn("SECRET_CONTEXT_VALUE", repr(summary))
        self.assertNotIn("visibility_mode", summary)

    def test_post_chat_returns_only_safe_message_not_private_session(self):
        state = {
            "game_date": "2026-11-30",
            "player": "Iran",
            "live_ai_active": True,
            "world": {"Iran": {}, "Germany": {}},
            "conversation_sessions": [{
                "id": "CONFIDENTIAL-1",
                "participants": ["Iran", "Germany"],
                "topic": "Trade discussion",
                "visibility_mode": "confidential",
                "meeting_status": "due",
                "chat_enabled": True,
                "context": {"private_notes": "SECRET_CONTEXT_VALUE"},
                "messages": [],
            }],
        }
        request_body = json.dumps({
            "conversation_id": "CONFIDENTIAL-1",
            "message": "A private proposal",
        }).encode("utf-8")
        handler = geopolitics_api.Handler.__new__(geopolitics_api.Handler)
        handler.path = "/api/conversations/chat"
        handler.headers = {"Content-Length": str(len(request_body))}
        handler.rfile = io.BytesIO(request_body)
        responses = []
        handler._json = lambda payload, code=200: responses.append((code, payload))

        with mock.patch.object(geopolitics_api, "get_state",
                               side_effect=[state, state]), \
             mock.patch.object(geopolitics_api.G, "load",
                               return_value=state), \
             mock.patch.object(geopolitics_api.G, "save") as save, \
             mock.patch.object(geopolitics_api, "api_state",
                               return_value={"safe": True}):
            handler._do_post()

        self.assertEqual(len(responses), 1)
        code, payload = responses[0]
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["message"]["body"], "A private proposal")
        self.assertEqual(
            set(payload["message"]),
            {"id", "sender_country", "body", "date", "sequence"})
        self.assertNotIn("session", payload)
        self.assertNotIn("messages", payload)
        self.assertNotIn("context", repr(payload))
        self.assertNotIn("SECRET_CONTEXT_VALUE", repr(payload))
        self.assertNotIn("CONFIDENTIAL-1", repr(payload))
        save.assert_called_once_with(state)


if __name__ == "__main__":
    unittest.main()
