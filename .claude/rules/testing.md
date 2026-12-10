# Testing & verification

## Levels

1. **Static**: `python3 -m py_compile` on Python, XML well-formed (the `edit-lint` hook does both).
2. **Dry-run**: run the change on `vela_test` first. For data loaders, run inside
   `odoo shell` and `env.cr.rollback()` at the end (see `odoo-addon-workflow`).
3. **Odoo tests**: `tests/test_*.py` using `TransactionCase` (model logic) or `HttpCase`
   (controllers, tours). Tag them: `@tagged("post_install", "-at_install", "vela")`.
   Run on the test DB (`--db-filter`: else HttpCase requests hit `CommercePulse`):
   ```bash
   docker compose run --rm --no-deps odoo odoo -d vela_test --db-filter='^vela_test$' -u <addon> \
     --test-enable --test-tags /<addon> --stop-after-init --http-port 8070
   ```
4. **Visual**: for UI, screenshots at 375/768/1440 px, light + dark, reduced-motion
   (Chrome DevTools emulation), keyboard-only pass. Then the `ui-critic` agent.

## CI = these same checks (run them before pushing)

```bash
ruff check addons scripts pipeline .claude/hooks          # ruff 0.17.5, config in ruff.toml
python3 scripts/ci/static_checks.py              # XML/JSON/py syntax, manifests, vela_setup depends
docker run --rm -v "$PWD:/mnt:ro" -w /mnt koalaman/shellcheck:v0.10.0 -S warning scripts/*.sh .claude/hooks/*.sh
.claude/hooks/bash-guard.test.sh && python3 scripts/catalog/validate.py
pipeline/.venv/bin/pytest -q pipeline/tests   # venv: see pipeline/README.md
# Spark tests run inside the Spark image (no PySpark wheel on PyPI), as the image user:
docker build -q --target test -f pipeline/spark/Dockerfile -t vela-pipeline/spark:test pipeline
docker run --rm -v "$PWD:/repo:ro" -w /repo/pipeline vela-pipeline/spark:test python3 -m pytest -q -p no:cacheprovider tests/test_stream.py tests/test_windows.py tests/test_schema.py tests/test_rules.py tests/test_daily.py
scripts/ci/pipeline_smoke.sh                     # end to end on profile stream (CI job "Pipeline smoke")
node scripts/page_check.mjs /tmp/pc / /shop --reduced-motion --strict          # needs Odoo running
node scripts/scroll_perf.mjs / --runs 2          # frame timing + paint/raster cost of the scroll scenes
```

The CI `store` job also rebuilds the whole store from scratch with `setup.sh`. If you
change `vela_setup`, the bootstrap or a manifest, expect it to catch drift.

## What needs a test (ponytail rule)

New non-trivial logic: a branch, a parser, money, security, an event endpoint, an AI tool.
Trivial view/markup changes need the visual check instead.

## Reporting

Say exactly what ran and what didn't. "Tests pass" only if you ran them in this session.
