"""Validation parity with Odoo (plan 0002 P13): same file, same reasons."""
import json

import pytest
from common.schema import envelope_errors
from conftest import PIPELINE, REPO

ODOO_COPY = REPO / "addons" / "vela_analytics" / "services" / "envelope.py"
FIXTURE = REPO / "addons" / "vela_analytics" / "tests" / "parity" / "envelopes.jsonl"
CASES = [json.loads(line) for line in FIXTURE.read_text().splitlines() if line.strip()]


def test_schema_is_byte_identical_to_odoo_copy():
    assert (PIPELINE / "common" / "schema.py").read_bytes() == ODOO_COPY.read_bytes(), \
        "copy addons/vela_analytics/services/envelope.py to pipeline/common/schema.py"


@pytest.mark.parametrize("case", CASES, ids=[c["note"] for c in CASES])
def test_fixture_reason(case):
    assert envelope_errors(case["envelope"]) == case["reason"]


def test_fixture_covers_every_reason():
    reasons = {c["reason"] for c in CASES}
    assert None in reasons and "unsupported_version" in reasons
    assert len(reasons) >= 30
