"""The voice of the analyst (ADR 0013): GPT-Live listens and speaks, our loop answers.

The server only opens the session, so the API key never reaches the browser. The sound goes
straight from the browser to OpenAI. When GPT-Live needs an answer, the browser calls ask()."""
import os

from . import llm

MODEL = "gpt-live-1.2"
MAX_OFFER = 64 * 1024    # an SDP offer is a few KB
TIMEOUT = 15

INSTRUCTIONS = """You are the voice of the analyst of the Vela Tech online shop, an AI.
Asked who you are, say that: never give the name of another assistant or of a model.
Speak calmly and briefly, in the language of the user.

Backchannel policy: Use few backchannels.

Interruption policy: Stop speaking when the user interrupts. Listen to what they say.

Delegation policy:
Backend tools:
- Analyst: reads the shop's traffic, checkout errors, alerts, orders, purchases and the products most
  added to the cart. Finds products by name, brand or category, with their stock: no code is needed.
  Can propose one action to a manager.

Delegate to the backend when:
- The user asks anything about the shop, its numbers, its products or its orders.
- The user asks for an action, or corrects or completes a question.

Do not delegate when:
- The user greets you, thanks you, or asks you to repeat a result.

Delegate to the backend before giving an answer that depends on it. Never guess a number.
Say the numbers of the backend exactly as they are: do not round, convert or compare them.
If the backend says that numbers are demo data, say it too.
Nobody can approve an action by voice: a manager does it on the screen."""


def model():
    """The voice model, or False when the provider has no voice."""
    return llm.config()[0] == "openai" and (os.environ.get("VELA_AI_VOICE_MODEL") or MODEL)


def open_session(offer):
    """Exchange the browser's WebRTC offer for OpenAI's answer."""
    if not model():
        raise llm.ProviderError("the voice needs VELA_AI_PROVIDER=openai")
    with llm.openai_client(TIMEOUT) as client:
        session = client.live.create(
            session={
                "model": model(),
                "instructions": INSTRUCTIONS,
                "delegation": {"type": "client"},    # our loop answers, not a model of theirs
                "store": False,
            },
            transport={"type": "webrtc", "sdp": offer},
        )
    return {"sdp": session.transport.sdp}
