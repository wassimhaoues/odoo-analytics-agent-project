"""The Claude adapter, without any network: what we send, what we accept (plan 0003 §8)."""
import json
from unittest.mock import patch

import requests

from odoo.addons.vela_ai_agent.services import llm
from odoo.tests import BaseCase, tagged

KEY = "test-key"
TOOL = {"name": "list_anomalies", "description": "Alerts", "parameters": {"type": "object"}}


def answer(body, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


@tagged("post_install", "-at_install", "vela")
class TestClaude(BaseCase):

    def _chat(self, result, messages=None, env=None):
        messages = messages or [{"role": "system", "content": "Rules"},
                                {"role": "user", "content": "Why?"}]
        env = {"VELA_AI_PROVIDER": "claude", "VELA_AI_API_KEY": KEY, "VELA_AI_MODEL": "", **(env or {})}
        with patch.dict("os.environ", env), \
                patch.object(requests, "post", side_effect=[result]) as self.post:
            return llm.chat(messages, [TOOL], 12)

    def _fails(self, message, result, **kwargs):
        with self.assertRaisesRegex(llm.ProviderError, message) as caught:
            self._chat(result, **kwargs)
        self.assertNotIn(KEY, str(caught.exception))

    def test_one_turn_with_two_tools(self):
        content = [{"type": "thinking", "thinking": "", "signature": "abc"},
                   {"type": "text", "text": "Let me look."},
                   {"type": "tool_use", "id": "a", "name": "list_anomalies", "input": {"severity": "high"}},
                   {"type": "tool_use", "id": "b", "name": "list_anomalies", "input": {}}]
        reply = self._chat(answer({"stop_reason": "tool_use", "content": content}))
        self.assertEqual(reply["tool_calls"][0],
                         {"id": "a", "name": "list_anomalies", "arguments": {"severity": "high"}})
        sent = self.post.call_args.kwargs
        self.assertEqual(sent["timeout"], 12)
        self.assertEqual(sent["json"]["system"], "Rules")
        self.assertEqual(sent["json"]["tools"][0]["input_schema"], {"type": "object"})

        reply = self._chat(answer({"stop_reason": "end_turn", "content": [{"type": "text", "text": "Hi"}]}), [
            {"role": "system", "content": "Rules"}, {"role": "user", "content": "Why?"},
            {"role": "assistant", **reply},
            {"role": "tool", "tool_call_id": "a", "content": "1"},
            {"role": "tool", "tool_call_id": "b", "content": "2"}])
        self.assertEqual((reply["text"], reply["tool_calls"]), ("Hi", []))
        question, turn, results = self.post.call_args.kwargs["json"]["messages"]
        self.assertEqual(question, {"role": "user", "content": "Why?"})
        self.assertEqual(turn["content"], content)    # untouched, thinking included
        self.assertEqual([block["tool_use_id"] for block in results["content"]], ["a", "b"])

    def test_failures_are_clean(self):
        self._fails("is not set", None, env={"VELA_AI_API_KEY": ""})
        self._fails("unknown provider", None, env={"VELA_AI_PROVIDER": "other"})
        self._fails("in time", requests.ReadTimeout("slow"))
        self._fails("cannot be reached", requests.ConnectionError(f"key {KEY}"))
        self._fails("401.*invalid", answer({"error": {"message": "invalid x-api-key"}}, 401))
        self._fails("unreadable answer .502", answer(b"<html>", 502))
        self._fails("unknown format", answer({"unexpected": 1}))
        self._fails("refusal", answer({"stop_reason": "refusal", "content": []}))
