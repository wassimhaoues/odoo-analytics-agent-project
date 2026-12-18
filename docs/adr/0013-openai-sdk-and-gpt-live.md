# 0013. OpenAI through its SDK for the analyst, GPT-Live for the voice

- Status: accepted
- Date: 2026-12-18
- Plan: [docs/plans/0003-vela-ai-agent.md](../plans/0003-vela-ai-agent.md) (changes D3, D4 and D8)

## Context
ADR 0012 left the real LLM open, and chose HTTP calls with `requests` so that the Odoo image
stays unmodified. A first adapter for another provider was written but never tried with a key.
The owners then chose OpenAI with its SDK, and want to talk to the analyst, not only to write.

## Decision
- **Text:** the `openai` Python package, Responses API, model `gpt-6.2-sol`. One adapter in
  `services/llm.py` (`VELA_AI_PROVIDER=openai`). It replaces the untried one. The mock stays the default.
- **Our loop stays.** The SDK only carries the calls: limits, access rights, trace and number
  check do not move. `openai-agents`, which runs the loop itself, is not used.
- **`store=False`:** we ask OpenAI not to store the responses. Each turn sends the conversation back.
- **Our own Odoo image:** `docker/odoo/Dockerfile` = the pinned `odoo:20.0` + the packages of
  `requirements.txt`, locked with hashes. `setup.sh` and `update.sh` build it. This changes ADR 0001.
- **Voice:** `gpt-live-1.2` listens and speaks, with *client delegation*: it hands the question to
  our own loop, through the same `ask()` as a written one. The sound goes from the browser to
  OpenAI over WebRTC; our server only opens the session, so the key never reaches the browser.
  The written answer and its evidence stay on the screen. The voice never approves a proposal.

## Consequences
- After pulling, `./scripts/update.sh` is required: without the new image the addon cannot load.
- pip installs newer copies of `typing_extensions`, `idna` and `h11` in `/usr/local`, which Odoo
  then uses too. The Debian files are untouched.
- Questions, aggregates, product names and order lines go to OpenAI and are paid per token. With
  the voice, the user's speech goes there too: the screen must say so.
- Error messages of the API are not shown, only their code: OpenAI repeats a part of a wrong key.

- The voice is paid per minute: a call ends after 2 silent minutes, or 10 minutes in all. The
  browser enforces it, not the server.
- GPT-Live puts our answer in its own words. It is told to keep the numbers as they are, but
  nothing checks it: the screen says that the written answer is the one to trust.
- The microphone needs HTTPS or `localhost`.

## Alternatives considered
- **`requests` without SDK** (ADR 0012): no image to build, but the owners want the SDK, and
  the voice API would add more code to write by hand.
- **`openai-agents`**: would replace a loop that is written, tested and easy to explain.
- **GPT-Live with Responses delegation**: OpenAI would run the loop, outside our limits and trace.
