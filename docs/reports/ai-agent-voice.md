# The AI analyst by voice

- Date: 2026-12-18 · voice `gpt-live-1.2`, answers `gpt-6.2-sol` (ADR 0013)
- Data: `vela_test`, demo scenario `checkout_error_spike`, Odoo's local numbers
- How: Chrome with an audio file as microphone. The questions were spoken by a synthetic voice.

| Spoken question | Transcribed | Numbers in the answer | In the database | Answer ready after |
|---|---|---|---|---|
| Hello. Why are the checkouts failing today? | word for word | 41.7%, normal 6.7% | 0.4167, 0.0671 | 9.3 s |
| And what was the error rate on mobile, at the worst moment? | word for word | 35.5%, normal 9.0%; 27.8% | 11/31, 0.0896; 5/18 | 5.4 s |

- The second question only makes sense after the first one: the follow-up works.
- The transcript of the voice has the same numbers as the written answers.
- The call lasted 80 seconds, as counted by OpenAI: about $0.07 of voice at $0.05 per minute.
- Microphone refused: a clear message, writing still works. Leaving the page ends the call.

## The owner's own test, and what we changed
The owner then spoke to the agent on `CommercePulse`: 16 questions, in English and in Tunisian Arabic.
The speech was understood and the follow-ups worked, but the agent only knew SKUs. It could not
answer "all the keyboards" or "iPhone 15", and asked for a code. It also called itself ChatGPT.

We added two tools (`find_products`, `get_top_products`), periods of up to 31 days, and two rules:
say who you are, and say when the numbers are demo data. Tried again with the synthetic voice:

| Spoken question | Answer | In the database |
|---|---|---|
| Hello. Who are you? What is the stock of all the keyboards in the store? | AI analyst of Vela Tech; 10, 9 and 2 units | 10, 9, 2 |
| And the iPhone 15? | 60 units | 60 |

## Limits
Two conversations with a synthetic voice, and one person's test. Spoken French and a noisy
room were not measured. The new tools were not tried again with a human voice.
