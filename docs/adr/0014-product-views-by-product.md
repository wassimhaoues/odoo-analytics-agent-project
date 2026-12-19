# 0014. Count product views for each product

- Status: proposed
- Date: 2026-12-19
- Changes: the metric table of `.claude/rules/tracking-contract.md`

## Context
Product views were counted for all traffic, by device and by source, but not by product. The
analyst could not answer "how many views per product?" or "which products are the most viewed?".

## Decision
- A new metric `product_view`, segment `product:<sku>`, computed like `add_to_cart`, on both
  sides: `analytics_metric.py` (Odoo) and `pipeline/spark/windows.py` (Spark). No new alert.
- The shared parity fixture covers it.
- The analyst's `get_top_products` ranks by `cart` (default) or by `views`.

## Consequences
- Odoo must be updated before the pipeline: an older Odoo refuses the new rows.
- The count starts when the new code runs. Earlier 5-minute windows have no views by product.
- More rows: one for each product viewed in a window.
