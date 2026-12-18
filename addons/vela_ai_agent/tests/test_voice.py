"""The voice (ADR 0013): the server opens the session, and a spoken question takes the same path
as a written one. The sound itself is tried by hand: it needs a key and a microphone."""
import json
from unittest.mock import patch

import httpx2
from openai import OpenAI

from odoo.addons.vela_ai_agent.services import llm, voice
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

KEY = "test-key"


@tagged("post_install", "-at_install", "vela")
class TestVoice(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(cls.env, "ai_speaks", "vela_ai_agent.group_ai_user")
        cls.other = new_test_user(cls.env, "ai_speaks_too", "vela_ai_agent.group_ai_user")
        cls.Analysis = cls.env["vela.ai.analysis"].with_user(cls.user)

    def _start(self, response, offer="v=0", user=None, **env):
        self.sent = []

        def connection(request):
            self.sent.append(request)
            return response

        def client(**kwargs):
            return OpenAI(http_client=httpx2.Client(transport=httpx2.MockTransport(connection)), **kwargs)

        env = {"VELA_AI_PROVIDER": "openai", "VELA_AI_API_KEY": KEY, "VELA_AI_VOICE_MODEL": "", **env}
        with patch.dict("os.environ", env), patch.object(llm, "OpenAI", side_effect=client):
            return self.Analysis.with_user(user or self.user).start_voice(offer)

    def test_session(self):
        answer = {"session": {"id": "live_1"}, "transport": {"type": "webrtc", "sdp": "v=0 answer"}}
        self.assertEqual(self._start(httpx2.Response(201, json=answer)), {"sdp": "v=0 answer"})
        self.assertTrue(self.sent[0].url.path.endswith("/live/sessions"))
        sent = json.loads(self.sent[0].content)
        self.assertEqual(sent["transport"], {"type": "webrtc", "sdp": "v=0"})
        self.assertEqual(sent["session"]["model"], "gpt-live-1.2")
        self.assertEqual(sent["session"]["delegation"], {"type": "client"})
        self.assertIs(sent["session"]["store"], False)

    def test_refused(self):
        with self.assertRaises(AccessError):
            self._start(None, user=new_test_user(self.env, "ai_silent", "base.group_user"))
        for offer in (None, "", "x" * (voice.MAX_OFFER + 1)):
            with self.assertRaises(UserError):
                self._start(None, offer=offer)
        with self.assertRaisesRegex(UserError, "VELA_AI_PROVIDER=openai"):
            self._start(None, VELA_AI_PROVIDER="mock")
        self.assertFalse(self.sent)
        error = {"message": f"Incorrect API key provided: {KEY}", "code": "invalid_api_key"}
        with self.assertRaisesRegex(UserError, "401, invalid_api_key") as caught:
            self._start(httpx2.Response(401, json={"error": error}))
        self.assertNotIn(KEY, str(caught.exception))

    def test_the_mock_has_no_voice(self):
        with patch.dict("os.environ", {"VELA_AI_PROVIDER": "mock"}):
            self.assertFalse(self.Analysis.get_provider()["voice"])

    def _ask(self, question, answer, user=None, **options):
        seen = []

        def chat(messages, *_args):
            seen.extend(messages)
            return {"text": answer, "tool_calls": []}

        with patch.object(llm, "chat", side_effect=chat):
            analysis = self.Analysis.with_user(user or self.user).ask(question, "demo", **options)
        return analysis, seen

    def test_a_follow_up_knows_the_question_before(self):
        first, seen = self._ask("Page views today?", "None.", spoken=True)
        self.assertTrue(first.voice)
        self.assertIn("read aloud", seen[0]["content"])
        self.assertEqual(len(seen), 2)

        second, seen = self._ask("And on mobile?", "None.", spoken=True, previous_id=first.id)
        self.assertEqual(second.previous_id, first)
        self.assertEqual([m["role"] for m in seen], ["system", "user", "assistant", "user"])
        self.assertEqual((seen[1]["content"], seen[3]["content"]), ("Page views today?", "And on mobile?"))
        self.assertEqual(llm._openai_input(seen)[1], {"role": "assistant", "content": "None."})

        first, _seen = self._ask("iPhone 15?", "None.")
        second, _seen = self._ask("The standard one", "No iPhone 15, but 33 others.", previous_id=first.id)
        self.assertEqual(second.unverified_numbers, "33")

    def test_the_analysis_of_someone_else_is_not_read(self):
        first, _seen = self._ask("Page views today?", "None.", user=self.other)
        for wrong in (first.id, "1", [first.id], True, 10**9):
            analysis, seen = self._ask("And on mobile?", "None.", previous_id=wrong)
            self.assertFalse(analysis.previous_id)
            self.assertEqual(len(seen), 2)
        self.assertNotIn("read aloud", seen[0]["content"])
