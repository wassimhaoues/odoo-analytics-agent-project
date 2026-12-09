"""Spark ingest job (pipeline/spark/stream.py) with a local SparkSession.

Needs PySpark, so it runs inside the Spark image (CI job "Spark tests", see pipeline/README.md);
skipped in the plain pytest venv.
"""
import json
from datetime import date, datetime, timezone

import pytest

pyspark = pytest.importorskip("pyspark")

from conftest import REPO  # noqa: E402
from pyspark.sql import SparkSession  # noqa: E402
from pyspark.sql import functions as F  # noqa: E402
from spark import stream  # noqa: E402

FIXTURE = REPO / "addons" / "vela_analytics" / "tests" / "parity" / "envelopes.jsonl"
CASES = [json.loads(line) for line in FIXTURE.read_text().splitlines() if line.strip()]
INGESTED = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)  # noqa: UP017 (runs on Python 3.10)


@pytest.fixture(scope="module")
def spark():
    session = (SparkSession.builder.master("local[2]").appName("vela-tests")
               .config("spark.ui.enabled", "false")
               .config("spark.sql.shuffle.partitions", "2")
               .config("spark.sql.session.timeZone", "UTC").getOrCreate())
    yield session
    session.stop()


def kafka_rows(spark, values):
    """A DataFrame shaped like the Kafka source (value, partition, offset, timestamp)."""
    rows = [(v.encode() if isinstance(v, str) else v, 0, i, INGESTED) for i, v in enumerate(values)]
    return spark.createDataFrame(rows, "value binary, partition int, offset long, timestamp timestamp")


def envelope(**changes):
    base = dict(CASES[0]["envelope"])
    base.update(changes)
    return json.dumps(base)


def test_spark_gives_the_parity_reason_for_every_fixture_envelope(spark):
    values = [json.dumps(c["envelope"]) for c in CASES] + ["{not json", "[1, 2]"]
    got = [r.reason for r in stream.classify(kafka_rows(spark, values)).orderBy("offset").collect()]
    assert got == [c["reason"] for c in CASES] + ["bad_json", "not_object"]


def test_clean_parses_fields_and_partitions_by_utc_event_date(spark):
    late_night = envelope(ts="2026-11-15T00:30:00.5+01:00", utm={"source": "ig", "medium": "", "campaign": ""})
    with_fields = envelope(event="checkout_error", origin="server", error_code="address_invalid",
                           fields=["zip", "city"])
    rows = stream.clean(stream.classify(kafka_rows(spark, [late_night, with_fields]))).orderBy("offset").collect()
    first, second = rows
    assert first.ts == datetime(2026, 11, 14, 23, 30, 0, 500000)  # session time zone is UTC
    assert first.date == date(2026, 11, 14)
    assert first.utm.source == "ig" and first.website_id == 1 and first.is_synthetic is False
    assert second.fields == ["zip", "city"] and second.error_code == "address_invalid"
    assert (second.partition, second.offset) == (0, 1)


def test_quarantine_keeps_raw_text_reason_and_ingest_date(spark):
    bad = envelope(v=2)
    rows = stream.quarantine(stream.classify(kafka_rows(spark, [envelope(), bad, "nope"]))).collect()
    assert [(r.raw, r.reason, r.offset, r.date) for r in rows] == [
        (bad, "unsupported_version", 1, date(2026, 11, 16)),
        ("nope", "bad_json", 2, date(2026, 11, 16)),
    ]


def test_streaming_run_writes_each_record_once_and_resumes_from_checkpoint(spark, tmp_path):
    """Two runs of the real queries: the second only adds the new records (checkpoint + file sink)."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    base = f"file://{tmp_path}/vela"
    source = (spark.readStream.text(str(inbox))
              .select(F.col("value").cast("binary").alias("value"), F.lit(0).alias("partition"),
                      F.lit(0).cast("long").alias("offset"), F.lit(INGESTED).alias("timestamp")))

    def run(name, lines):
        (inbox / name).write_text("\n".join(lines) + "\n")
        for query in stream.start(source, base, trigger={"availableNow": True}):
            query.awaitTermination()

    run("1.jsonl", [envelope(), envelope(event_id="1b6f4a52-9d1e-4c3b-a1f2-1e2d3c4b5a69"), "bad"])
    run("2.jsonl", [envelope(event_id="2b6f4a52-9d1e-4c3b-a1f2-1e2d3c4b5a69")])

    clean = spark.read.parquet(f"{base}/clean")
    assert clean.count() == 3
    assert [r.date for r in clean.select("date").distinct().collect()] == [date(2026, 11, 15)]
    assert spark.read.parquet(f"{base}/quarantine").count() == 1
    assert (tmp_path / "vela" / "clean" / "date=2026-11-15").is_dir()
