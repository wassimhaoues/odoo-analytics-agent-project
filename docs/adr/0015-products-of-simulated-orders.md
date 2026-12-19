# 0015. Say which product a simulated order contains

- Status: proposed
- Date: 2026-12-19
- Changes: the metric table of `.claude/rules/tracking-contract.md`

## Context
Simulated visitors create no Odoo order, and their `order_confirmed` events named no product. In
demo data the analyst could count the orders, but not answer "how many phones did we sell today?".

## Decision
- The generators put `product` and `quantity` on a simulated `order_confirmed`: one product, taken
  from the cart. The envelope already allows these fields: `vela.events.v1` does not change.
- A new metric `order_confirmed`, segment `product:<sku>`, computed like `product_view` (ADR 0014)
  by Odoo and by Spark. No new alert. The shared parity fixture covers it.
- A real `order_confirmed` still names no product: real sales are read from Odoo's orders.
- The analyst's `get_sales` gives both in demo data, apart and never added together.
- Not chosen: creating fake sales orders in Odoo. They would change the stock and real sales.

## Consequences
- Odoo must be updated before the pipeline: an older Odoo refuses the new rows.
- The count starts when the new code runs. Earlier simulated orders have no product.
- A simulated order has no amount.
