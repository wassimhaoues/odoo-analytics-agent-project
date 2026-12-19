---
paths:
  - "addons/vela_theme/**"
  - "addons/vela_analytics/**"
  - "addons/*/views/*templates*.xml"
  - "addons/*/static/src/js/**"
---

# Tracking contract (theme ↔ analytics ↔ pipeline)

The theme emits, `vela_analytics` collects, the pipeline and AI agent consume.
This contract is what keeps those three in sync. Change it only through an ADR.

## Markup

Every element a visitor can click, or a section whose visibility matters, carries:

| Attribute | Required | Example | Meaning |
|---|---|---|---|
| `data-track` | yes | `hero.cta.shop_now` | Stable id `<area>.<component>.<action>`, snake_case, never reused |
| `data-track-type` | yes | `click` / `view` / `submit` | Interaction kind |
| `data-track-product` | on product UI | `VT-LAP-001` | Product SKU (`default_code`), never the DB id |
| `data-track-category` | on category UI | `laptops` | Public category slug |
| `data-track-position` | in lists | `3` | 1-based index in a grid/carousel |

Areas: `header`, `megamenu`, `hero`, `rail`, `bento`, `deals`, `shop`, `filters`, `product`,
`recommend` (alternative/accessory product snippets), `carousel`, `cart`, `checkout`, `search`,
`footer`, `promo`, `chat`, `consent` (cookie bar), `empty` / `<area>.empty.*` (empty states),
`account` (login, signup, password reset), `page` (content pages: about, privacy, cookies, blog;
`page.<page>.<action>`), `auto` (fallback only, see below). Added by ADR 0007, `page` by ADR 0009.

## Where ids are set

- Our templates: directly in QWeb (`views/*.xml`).
- Odoo-core UI we don't template: `static/src/js/tracking_annotations.js` (header/footer)
  and `static/src/js/shop_tracking.js` (shop, filters, product page). The `RULES` list there
  also re-applies on DOM changes, for content Odoo injects later (dynamic snippets, dialogs).
- Product SKU: `data-vela-sku` on shop tiles and `#product_details` (views/shop.xml). The
  scripts copy it to `data-track-product`.
- **Fallback:** any interactive element no rule covers gets `auto.<area>` plus
  `data-track-auto="1"`. Analytics still sees the click, and `scripts/page_check.mjs` lists it
  under `autoTracked`. A non-empty `autoTracked` is a gap: add a named rule.

## Event envelope `vela.events.v1`

```json
{ "v": 1, "event_id": "<uuid, stable across retries>", "event": "click",
  "track": "hero.cta.shop_now", "ts": "2026-11-15T10:00:00.000Z",
  "visitor": "<16-hex HMAC of the Odoo visitor token>", "session": "<uuid, vela_session cookie>",
  "website_id": 1, "page": "/shop/category/laptops", "ref": "<referrer host>",
  "product": "VT-LAP-001", "category": "laptops", "position": 3,
  "device": "desktop", "source": "instagram", "is_synthetic": false, "origin": "browser",
  "viewport": "1440x900", "utm": {"source": "", "medium": "", "campaign": ""} }
```

This is also the spec's canonical Kafka event (docs/specs/02-big-data.md §3, ADR 0008).
Required: `v`, `event_id`, `event`, `ts`, `session`, `website_id`, `is_synthetic`
(`session` is absent only on `order_confirmed` without consent).
`event` is one of `page_view`, `product_view`, `search`, `add_to_cart`, `checkout_started`,
`checkout_error`, `order_confirmed` (server only, never from the browser), or `click` for any
other tracked control (its `track` id says which). Optional bounded fields: `quantity`,
`search_results_count`, `region` (country level), `error_code`, `variant`.
Since ADR 0010: `origin` = `browser` / `server` / `demo`; the browser may send only
`page_view`, `product_view`, `click`, `checkout_started`, `checkout_error` (`form_validation`);
`search`, `add_to_cart`, the other `error_code` values (`address_invalid`,
`delivery_unavailable`, `out_of_stock`, `payment_error`, `payment_rejected`, `server_error`)
and `order_confirmed` come from Odoo. `product` is the theme's SKU (template code for
multi-variant products); `variant` carries the exact variant code. `page` has no query string,
`ref` is a host. Events without consent are never stored, except `order_confirmed` without
`session`/`visitor`.

## Rules

- Ids describe **intent, not layout**: `product.add_to_cart`, not `button_3`.
- No personal data in events (no names, emails, addresses, typed text, search text).
  The visitor id is a salted hash of Odoo's `website.visitor` token, computed server-side (ADR 0010).
- Consent: no beacon before the cookie banner's "accept"; events raised earlier wait in
  memory and are dropped on refusal. Implementation: `vela_analytics/static/src/js/tracker.js`.
- Built-in Odoo tracking (`website.track`, visitor page views) stays on. We add to it.

## Odoo → Kafka bridge (HTTP, ADR 0010)

`vela_analytics` delivers its outbox every minute to a bridge service in `pipeline/` that
produces to Kafka `vela.events.v1`. Implementation: the gateway `pipeline/gateway/` (ADR 0011);
test double: `addons/vela_analytics/tests/fake_bridge.py`. The gateway validates every envelope
with `pipeline/common/schema.py`, a byte-identical copy of `vela_analytics/services/envelope.py`:
change both together, and add the case to `vela_analytics/tests/parity/envelopes.jsonl`.

```
POST {VELA_BRIDGE_URL}/v1/events
Authorization: Bearer {VELA_BRIDGE_TOKEN}
Content-Type: application/json
{"events": [ <vela.events.v1 envelope>, … ]}        1..500 events

200 {"results": [{"event_id": "…", "status": "accepted" | "duplicate" | "rejected", "error": "<reason code>"}]}
401 bad token · 400 bad body · 413 body > 1 MB → Odoo logs an error and retries with backoff
5xx / timeout / unreachable → Odoo retries with backoff (2, 4, 8 … 60 min; dead after 20)
```

- One result per event. `accepted` and `duplicate` → Odoo marks the row sent; `rejected` →
  dead (visible in *CommercePulse ▸ Tracking ▸ Outbox*, Retry button). A missing result → retry.
- Delivery is **at least once**: the same `event_id` can arrive twice. `duplicate` is an
  allowed answer (Odoo treats it like `accepted`) but **not used by our gateway**: the gateway
  is stateless (plan 0002 P7) and Spark is the single place that deduplicates on `event_id`.
- Kafka record key = `session`, or `event_id` when there is no session (order without consent);
  `event_id` also as a header. The bridge must not add, drop or rename envelope fields.
- Envelope extras the bridge must accept: `origin`, `variant`, `field` (browser form field on
  `checkout_error`), `fields` (list, server `address_invalid`), `utm`, `viewport`.

## Metrics and alerts (shared shape: Odoo local ↔ Spark, read by `vela_ai_agent`)

`vela.analytics.metric`: one row per (`metric_key`, `window_start`, `segment`, `source`, `dataset`),
5-minute tumbling windows aligned on UTC clock time. `source` = `local` (Odoo cron) or
`pipeline` (Spark); `dataset` = `real` or `demo` (`is_synthetic` events). Keys:

| `metric_key` | `segment` | `numerator` / `denominator` → `value` |
|---|---|---|
| `events.<event>` | `all`, `device:<device>`, `source:<source>` | count → count |
| `checkout_error_ratio` | `all`, `device:<device>` | checkout_error / checkout_started → ratio |
| `add_to_cart` | `product:<sku>` | count → count |
| `product_view` | `product:<sku>` | count → count (ADR 0014; no alert) |
| `order_confirmed` | `product:<sku>` | count → count (ADR 0015; simulated orders only: a real one names no product) |
| `search_zero_results` | `all` | searches with 0 results → count |

`vela.analytics.alert`: `checkout_error_spike`, `demand_spike`, `zero_result_search_spike`, one per
(type, segment, window, source, dataset), with `measured`, `baseline`, `threshold`,
`sample_size`, `detection_rule` and `evidence` (JSON numbers). Rules and defaults:
`vela_analytics/services/metrics.py` (baseline = previous 12 windows), byte-identical to
`pipeline/common/rules.py`; `tests/parity/events.jsonl` → `expected.json` must hold on both
sides. Event ratios are not session conversion rates (spec 02 §5).

## Pipeline → Odoo results (plan 0002 §9.2, phase D)

The gateway's pusher sends the pipeline's rows (source `pipeline`) back. Only in bridge mode.

```
POST {ODOO_URL}/vela/analytics/pipeline
Authorization: Bearer {VELA_PIPELINE_TOKEN}
{"heartbeat": {"at": "<last Spark progress, YYYY-MM-DDTHH:MM:SSZ>", "last_window": {"real": "…", "demo": "…"}},
 "metrics": [<metric row>, …], "alerts": [<alert row>, …]}        each list ≤ 500, body ≤ 2 MB

200 {"metrics": {"created", "updated", "unchanged", "rejected", "errors"}, "alerts": {…}}
404 not bridge mode · 401 bad token · 413 body > 2 MB · 400 bad body
```

- Rows use the metric/alert shape above (`window_start`/`window_end` as `…Z` text on a
  5-minute boundary); a row whose key, segment, numbers or window could not come from valid
  events is rejected alone, with a reason code. Odoo keeps an alert's status on update.
- The pusher's cursor (`change_seq`) moves only after a 200: a resend is a keyed re-upsert.
- Odoo reads one source for metrics **and** alerts (`vela.analytics.metric._snapshot`): the
  pipeline while its heartbeat is ≤ 15 minutes old, else its own local rows.

