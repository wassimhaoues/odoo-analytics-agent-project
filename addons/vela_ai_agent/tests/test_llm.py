"""The OpenAI adapter, without any network: the real SDK on a fake connection (plan 0003 §8)."""
import json
from unittest.mock import patch

import httpx2
from openai import OpenAI

from odoo.addons.vela_ai_agent.services import llm
from odoo.tests import BaseCase, tagged

KEY = "test-key"
TOOL = {"name": "list_anomalies", "description": "Alerts", "parameters": {"type": "object"}}


def call(call_id, arguments):
    return {"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "status": "completed",
            "name": "list_anomalies", "arguments": arguments}


def text(content):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": content, "annotations": []}]}


def answer(*output, status="completed"):
    return httpx2.Response(200, json={
        "id": "resp_1", "object": "response", "created_at": 0, "model": "gpt-6.2-sol",
        "status": status, "output": list(output), "tools": [], "tool_choice": "auto",
        "parallel_tool_calls": True})


@tagged("post_install", "-at_install", "vela")
class TestOpenAI(BaseCase):

    def _chat(self, result, messages=None, env=None):
        messages = messages or [{"role": "system", "content": "Rules"},
                                {"role": "user", "content": "Why?"}]
        env = {"VELA_AI_PROVIDER": "openai", "VELA_AI_API_KEY": KEY, "VELA_AI_MODEL": "", **(env or {})}
        self.requests = []

        def connection(request):
            self.requests.append(request)
            if isinstance(result, Exception):
                raise result
            return result

        def client(**kwargs):
            return OpenAI(http_client=httpx2.Client(transport=httpx2.MockTransport(connection)), **kwargs)

        with patch.dict("os.environ", env), patch.object(llm, "OpenAI", side_effect=client) as self.client:
            return llm.chat(messages, [TOOL], 12)

    def _fails(self, message, result, **kwargs):
        with self.assertRaisesRegex(llm.ProviderError, message) as caught:
            self._chat(result, **kwargs)
        self.assertNotIn(KEY, str(caught.exception))

    def test_one_turn_with_two_tools(self):
        reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "abc"}
        reply = self._chat(answer(reasoning, call("a", '{"severity": "high"}'), call("b", "{broken")))
        self.assertIsNone(reply["text"])
        self.assertEqual(reply["tool_calls"], [
            {"id": "a", "name": "list_anomalies", "arguments": {"severity": "high"}},
            {"id": "b", "name": "list_anomalies", "arguments": "{broken"}])    # refused by the tool
        self.assertEqual(self.client.call_args.kwargs["timeout"], 12)
        sent = json.loads(self.requests[0].content)
        self.assertEqual((sent["model"], sent["instructions"], sent["store"]),
                         ("gpt-6.2-sol", "Rules", False))
        self.assertEqual(sent["input"], [{"role": "user", "content": "Why?"}])
        self.assertEqual(sent["tools"], [{"type": "function", "strict": False, **TOOL}])

        reply = self._chat(answer(text("Hi")), [
            {"role": "system", "content": "Rules"}, {"role": "user", "content": "Why?"},
            {"role": "assistant", **reply},
            {"role": "tool", "tool_call_id": "a", "content": "1"},
            {"role": "tool", "tool_call_id": "b", "content": "2"}])
        self.assertEqual((reply["text"], reply["tool_calls"]), ("Hi", []))
        sent = json.loads(self.requests[0].content)["input"]
        self.assertEqual(sent[1]["encrypted_content"], "abc")    # its reasoning goes back
        self.assertEqual([item["call_id"] for item in sent[2:]], ["a", "b", "a", "b"])
        self.assertEqual(sent[4], {"type": "function_call_output", "call_id": "a", "output": "1"})

    def test_failures_are_clean(self):
        self._fails("is not set", None, env={"VELA_AI_API_KEY": ""})
        self._fails("unknown provider", None, env={"VELA_AI_PROVIDER": "other"})
        self._fails("in time", httpx2.ReadTimeout("slow"))
        self._fails("cannot be reached", httpx2.ConnectError(f"key {KEY}"))
        error = {"message": f"Incorrect API key provided: {KEY}", "code": "invalid_api_key"}
        self._fails("401, invalid_api_key", httpx2.Response(401, json={"error": error}))
        self.assertEqual(len(self.requests), 1)    # no retry
        self._fails("502, no detail", httpx2.Response(502, text="<html>"))
        self._fails("unreadable|unknown format", httpx2.Response(200, text="<html>"))
        self._fails("unknown format", httpx2.Response(200, json={"unexpected": 1}))
        self._fails("incomplete", answer(status="incomplete"))
