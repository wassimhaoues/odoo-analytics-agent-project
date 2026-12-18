# 0012. AI agent architecture: our own loop in Odoo, read tools, human approval

- Status: accepted; the LLM calls (`requests`, unmodified image) are changed by [ADR 0013](0013-openai-sdk-and-gpt-live.md)
- Date: 2026-12-16
- Plan: [docs/plans/0003-vela-ai-agent.md](../plans/0003-vela-ai-agent.md) (decisions D1–D8)

## Context
Spec 01 asks for an AI analyst in Odoo that explains alerts with evidence (FR-05) and proposes
a follow-up or a draft replenishment request that a person approves (FR-06). Spec 03 forbids it
to confirm a purchase or change stock by itself (IN-06). It must also work without Kafka (FR-07).

An LLM only produces text: it can invent numbers, pick the wrong tool, or obey instructions
hidden in the data it reads. Our own constraints: the Odoo image stays unmodified (ADR 0001),
and CI has no API key. `_snapshot` already returns metrics and alerts from one source, the
pipeline or Odoo's local numbers, with their freshness (ADR 0011, plan 0002 §9.2).

## Decision
- **The loop runs in the Odoo server**, in Python, with the access rights of the user who asks.
  Each question has a limit on tool calls and on time.
- **No agent framework.** We write the loop and call the LLM over HTTP with `requests`.
- **The LLM acts only through an allow-list of tools** with validated arguments. The code
  calculates, the LLM explains: every number must come from a tool.
- **Metrics and alerts come only from `_snapshot`**, never from the tables or the gateway.
- **One write tool, which creates only a pending proposal** (`vela.ai.proposal`). After a manager
  approves, our code creates the activity or the draft RFQ, with the manager's rights. The addon
  never confirms a purchase order.
- **Two models are the audit trail:** `vela.ai.analysis` keeps the question, tool trace, answer
  and evidence; `vela.ai.proposal` keeps the decision and its outcome, with Odoo's chatter.
- **The LLM sits behind a small provider interface.** A scripted mock is the default and serves
  the tests. The API key is read from the environment, never stored in the database.

The real LLM provider is not decided here: it is chosen in phase C of the plan.

## Consequences
- The worst result of a wrong or manipulated LLM answer is a bad explanation or a proposal that
  a person rejects. Prompt injection is contained, not prevented.
- The agent works with the pipeline off, and can say which source it used and how fresh it is.
- Tests and CI need no key and no network, but the mock says nothing about the quality of a real
  LLM: that needs a separate manual check with the chosen provider.
- Changing provider means writing one adapter, not changing the loop.
- We must handle provider errors, timeouts and malformed answers ourselves.
- A question keeps an Odoo request and its database transaction open while the LLM answers.
  This is fine for a few users; more would need a background job.
- With a cloud provider, the question, aggregates, product names and order lines leave Odoo. The
  tools must never return customer data.

## Alternatives considered
- **Loop in the browser**: exposes the API key, and its trace could be forged.
- **LangChain or a similar framework**: needs a custom Odoo image and hides the loop, for
  features we do not need (several agents, document search).
- **Calling the gateway's snapshot API**: the fallback to local numbers would be written a second
  time, and Odoo would need one more secret.
- **Letting the LLM create the activity or the RFQ itself**: a wrong answer would change business
  records before anyone reads it.
- **A separate `vela.ai.action.log` model**: it would repeat what the two models already keep.
- **Choosing the provider now**: it would hold up the models and tools, which need no LLM.
