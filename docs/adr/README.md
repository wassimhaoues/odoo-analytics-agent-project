# Architecture decisions

| # | Decision | Status |
|---|---|---|
| [0001](0001-monorepo-with-odoo-image.md) | One monorepo; Odoo source stays in the Docker image | accepted |
| [0002](0002-catalog-as-json-loader-addon.md) | Demo catalog as JSON + idempotent loader addon, real freely-licensed images | accepted |
| [0003](0003-custom-theme-addon.md) | Custom `theme_vela` addon instead of a stock theme + builder clicks | accepted |
| [0004](0004-identical-environments-from-git.md) | Identical environments from git: pinned images, `vela_setup`, setup/update/drift scripts | accepted |
| [0005](0005-theme-as-regular-addon.md) | Theme is a regular addon `vela_theme`, not a `theme_*` module | accepted |
| [0006](0006-motion-libraries.md) | Motion: vendored GSAP 3.12.5 + ScrollTrigger and Lenis 1.1.13 as Odoo Interactions | accepted |
| [0007](0007-tracking-areas-v1.md) | Tracking areas consent, recommend, carousel, empty, configurator, auto-fallback | accepted |
| [0008](0008-specs-use-repo-names.md) | Specs adopt repo names (`vela_analytics`, `vela_ai_agent`, `vela.*` models, topic `vela.events.v1`); one event envelope | accepted |
| [0009](0009-cash-on-delivery-only.md) | Cash on delivery only, 19% VAT on every product, cookie bar + content pages, tracking area `page` | accepted |
| [0010](0010-tracker-architecture.md) | Tracker: outbox + HTTP bridge to Kafka, cookie-bar consent with in-memory hold, session cookie + hashed visitor, server-only trusted events | accepted |
| [0011](0011-pipeline-architecture.md) | Pipeline: Kafka → Spark → HDFS on `vela_net`, one FastAPI gateway (bridge, snapshot API, pusher), shared envelope validator, Spark-only dedup, results pushed to an Odoo controller | accepted |
| [0012](0012-ai-agent-architecture.md) | AI agent: own loop in the Odoo server, allow-listed tools over `_snapshot`, one write tool that only creates a proposal, human approval, LLM behind a provider interface with a mock | accepted |
| [0013](0013-openai-sdk-and-gpt-live.md) | Real LLM: OpenAI through its SDK (`gpt-6.2-sol`), our own Odoo image, GPT-Live for the voice in front of the same loop | accepted |
| [0014](0014-product-views-by-product.md) | Product views counted for each product, in Odoo and in Spark | proposed |
| [0015](0015-products-of-simulated-orders.md) | Simulated orders say which product they contain, counted in Odoo and in Spark | proposed |
