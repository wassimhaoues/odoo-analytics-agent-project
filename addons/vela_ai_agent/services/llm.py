"""The LLM behind the analyst (plan 0003 §8). Every provider is one function with the same
input and output, so the loop never knows which one answers."""
import json
import os
import re

import requests


class ProviderError(Exception):
    """The LLM could not answer: wrong key, timeout, quota... The analysis ends as failed."""


# ---- mock: a scripted LLM, no network, no key ---------------------------------------------

def _call(name, **arguments):
    # The mock calls each tool once at most, so its name is also the id of the call
    return {"text": None, "tool_calls": [{"id": name, "name": name, "arguments": arguments}]}


def _say(text):
    return {"text": text, "tool_calls": []}


def _mock(model, messages, tools, timeout):
    """Reads the alerts, quotes one, and proposes an action when the question asks for it.
    The tools are the real ones, so the numbers in its answers come from the database."""
    question = messages[1]["content"]
    done = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m["role"] == "tool"}

    if "list_anomalies" not in done:
        period = re.findall(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", question)
        return _call("list_anomalies", **(dict(zip(("since", "until"), period, strict=True))
                                         if len(period) == 2 else {}))
    result = done["list_anomalies"]
    if "error" in result:
        return _say(f"I could not read the alerts: {result['error']}.")
    wanted = re.search(r"alert #(\d+)", question)
    alerts = [a for a in result["alerts"] if not wanted or a["id"] == int(wanted[1])]
    if not alerts:
        return _say("I found no alert in this period.")

    alert = alerts[0]
    text = (f"{alert['type']} ({alert['segment']}) from {alert['window_start']} to "
            f"{alert['window_end']}: measured {alert['measured']}, normal {alert['normal']}, "
            f"on {alert['sample_size']} cases. Source: {result['source']}.")
    if result["stale"]:
        text += " These numbers are out of date."
    if result["pipeline_stale"]:
        text += " The pipeline stopped reporting: these are Odoo's local numbers."
    if not re.search(r"propos|suggest|action|restock|replenish", question, re.IGNORECASE):
        return _say(text)
    return _mock_action(alert, text, done)


def _mock_action(alert, text, done):
    """One proposal: buy the variant with the lowest stock, or a follow-up without a product."""
    reason = f"{alert['type']}: measured {alert['measured']}, normal {alert['normal']}"
    sku = alert["segment"].removeprefix("product:")
    if "propose_action" not in done:
        if sku == alert["segment"]:    # not about a product
            return _call("propose_action", kind="follow_up", reason=reason, alert_id=alert["id"])
        if "get_product_availability" not in done:
            return _call("get_product_availability", sku=sku)
        stock = done["get_product_availability"]
        if "error" in stock:
            return _say(f"{text} I could not read the stock: {stock['error']}.")
        lowest = min(stock["variants"], key=lambda variant: variant["forecast"])
        return _call("propose_action", kind="replenishment", reason=reason, sku=lowest["sku"],
                    quantity=10, alert_id=alert["id"])
    proposal = done["propose_action"]
    if "error" in proposal:
        return _say(f"{text} I could not propose an action: {proposal['error']}.")
    return _say(f"{text} I made one proposal. A manager has to approve it.")


# ---- Claude (Anthropic Messages API) ------------------------------------------------------

CLAUDE_URL = "https://api.anthropic.com/v1/messages"


def _claude_messages(messages):
    """Our format to theirs: tool results are user messages, and the results of one turn go
    together. Their own turns are sent back untouched, as the API requires."""
    out = []
    for message in messages:
        if message["role"] == "assistant":
            out.append({"role": "assistant", "content": message["raw"]})
        elif message["role"] == "tool":
            block = {"type": "tool_result", "tool_use_id": message["tool_call_id"],
                     "content": message["content"]}
            if out[-1]["role"] == "user":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif message["role"] == "user":
            out.append({"role": "user", "content": message["content"]})
    return out


def _claude(model, messages, tools, timeout):
    key = os.environ.get("VELA_AI_API_KEY")
    if not key:
        raise ProviderError("VELA_AI_API_KEY is not set in .env")
    try:
        response = requests.post(CLAUDE_URL, timeout=timeout, headers={
            "x-api-key": key, "anthropic-version": "2026-10-21",
        }, json={
            "model": model,
            "max_tokens": 16000,
            "system": messages[0]["content"],
            "messages": _claude_messages(messages),
            "tools": [{"name": tool["name"], "description": tool["description"],
                       "input_schema": tool["parameters"]} for tool in tools],
        })
        body = response.json()
        if response.status_code != 200:
            raise ProviderError(f"the LLM refused the request ({response.status_code}): "
                                f"{body['error']['message'][:200]}")
        if body["stop_reason"] not in ("end_turn", "tool_use"):    # refusal, max_tokens...
            raise ProviderError(f"the LLM stopped before the end ({body['stop_reason']})")
        content = body["content"]
        return {
            "text": "".join(b["text"] for b in content if b["type"] == "text") or None,
            "tool_calls": [{"id": b["id"], "name": b["name"], "arguments": b["input"]}
                           for b in content if b["type"] == "tool_use"],
            "raw": content,
        }
    except requests.Timeout:
        raise ProviderError("the LLM did not answer in time") from None
    except requests.JSONDecodeError:
        raise ProviderError(f"the LLM sent an unreadable answer ({response.status_code})") from None
    except requests.RequestException:    # no detail: it could hold the request and its key
        raise ProviderError("the LLM cannot be reached") from None
    except (KeyError, TypeError, AttributeError):
        raise ProviderError("the LLM sent an answer in an unknown format") from None


# ---- the interface ------------------------------------------------------------------------

# name in .env: (function, model used when VELA_AI_MODEL is empty)
PROVIDERS = {"mock": (_mock, "scripted"), "claude": (_claude, "claude-opus-5-5")}


def config():
    """(provider, model), read from the environment: .env, never the database."""
    name = os.environ.get("VELA_AI_PROVIDER") or "mock"
    default = PROVIDERS[name][1] if name in PROVIDERS else None
    return name, os.environ.get("VELA_AI_MODEL") or default


def chat(messages, tools, timeout):
    """Returns {"text": str | None, "tool_calls": [{"id", "name", "arguments"}]}, plus "raw"
    when the provider needs its own turn back."""
    name, model = config()
    if name not in PROVIDERS:
        raise ProviderError(f"unknown provider {name!r}, choose one of: {', '.join(PROVIDERS)}")
    return PROVIDERS[name][0](model, messages, tools, timeout)
