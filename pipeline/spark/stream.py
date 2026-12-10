"""Spark Structured Streaming job (plan docs/plans/0002-pipeline.md §5).

Kafka vela.events.v1 → every record checked with common/schema.py (the same validator as Odoo
and the gateway) →
  valid    → <storage>/clean/date=<event date, UTC>/        Parquet, all envelope fields
  invalid  → <storage>/quarantine/date=<ingest date, UTC>/  raw text + reason + Kafka partition/offset

Two queries, each with Spark's Parquet file sink and its own checkpoint
(<storage>/checkpoints/ingest_clean, ingest_quarantine). The file sink logs committed files in
<path>/_spark_metadata, so a batch replayed after a crash never adds files twice, and
spark.read.parquet(<path>) reads only committed files.

Clean history keeps late and duplicate events (it is the raw truth). Deduplication on event_id
happens in the windows query and in the daily job (phase D).

Two more queries write to analytics-db (spark/serving.py), checkpoints next to the others:
  windows  valid events → watermark 10 min → drop duplicate event_id within it → 5-minute
           metrics (spark/windows.py), update mode → upsert `metric`, detect alerts → `alert`
  dates    event days of each batch → `dirty_date` (days the daily job recomputes)

Run: spark-submit stream.py (the `stream` service). Storage: VELA_STORAGE=hdfs|file.
"""
import json
import os

from common.schema import envelope_errors
from pyspark.sql import SparkSession
from pyspark.sql import functions as F
from pyspark.sql import types as T

TOPIC = "vela.events.v1"
WATERMARK = "10 minutes"  # later events still go to clean/, but not into the 5-minute metrics
TRIGGER = {"processingTime": "30 seconds"}
STORAGE = {"hdfs": "hdfs://namenode:8020/vela", "file": "file:///data/vela"}

_S, _I = T.StringType(), T.IntegerType()
# vela.events.v1 (tracking-contract.md); ts stays text here, parsed to a UTC timestamp below
ENVELOPE = T.StructType([
    T.StructField("v", _I), T.StructField("event_id", _S), T.StructField("event", _S),
    T.StructField("ts", _S), T.StructField("track", _S), T.StructField("visitor", _S),
    T.StructField("session", _S), T.StructField("website_id", _I), T.StructField("page", _S),
    T.StructField("ref", _S), T.StructField("product", _S), T.StructField("variant", _S),
    T.StructField("category", _S), T.StructField("position", _I), T.StructField("quantity", _I),
    T.StructField("search_results_count", _I), T.StructField("error_code", _S),
    T.StructField("device", _S), T.StructField("source", _S), T.StructField("origin", _S),
    T.StructField("region", _S), T.StructField("viewport", _S),
    T.StructField("utm", T.StructType([T.StructField(k, _S) for k in ("source", "medium", "campaign")])),
    T.StructField("field", _S), T.StructField("fields", T.ArrayType(_S)),
    T.StructField("is_synthetic", T.BooleanType()),
])


def storage_base():
    return STORAGE[os.environ.get("VELA_STORAGE", "file")]


def reason_of(raw):
    """None for a valid envelope, else the reason code (bad_json when it isn't JSON)."""
    try:
        envelope = json.loads(raw)
    except (TypeError, ValueError):
        return "bad_json"
    return envelope_errors(envelope)


def classify(source):
    """Kafka rows (value, partition, offset, timestamp) → raw, reason, Kafka position."""
    reason = F.udf(reason_of, _S, useArrow=False)
    return (source.select(F.col("value").cast("string").alias("raw"), "partition", "offset",
                          F.col("timestamp").alias("ingested_at"))
            .withColumn("reason", reason("raw")))


def clean(classified):
    """Valid events as columns; date = UTC day of the event time (partition)."""
    return (classified.where(F.col("reason").isNull())
            .select(F.from_json("raw", ENVELOPE).alias("e"), "partition", "offset", "ingested_at")
            .select("e.*", "partition", "offset", "ingested_at")
            .withColumn("ts", F.to_timestamp("ts"))
            .withColumn("date", F.to_date("ts")))


def quarantine(classified):
    """Invalid records, kept as received with their reason; never counted (plan P5)."""
    return (classified.where(F.col("reason").isNotNull())
            .select("raw", "reason", "partition", "offset", "ingested_at",
                    F.to_date("ingested_at").alias("date")))


def windowed(clean_events):
    """Deduplicated (event_id, within the watermark) 5-minute metric rows, for update mode."""
    from spark.windows import aggregate

    return aggregate(clean_events.withWatermark("ts", WATERMARK)
                     .dropDuplicatesWithinWatermark(["event_id"]))


def _rows(batch):
    return [row.asDict() for row in batch.collect()]


def start(source, base, store=None, trigger=None):
    """Start the ingest queries on a streaming source (+ windows and dates with a store)."""
    from spark.serving import apply_windows

    trigger = trigger or TRIGGER
    events = classify(source)
    queries = []
    for name, frame in (("clean", clean(events)), ("quarantine", quarantine(events))):
        # rows written (numInputRows counts every Kafka record read): listener → ingest_hourly
        frame = frame.observe(f"ingest_{name}", F.count(F.lit(1)).alias("rows"))
        queries.append(
            frame.writeStream.queryName(f"ingest_{name}").format("parquet")
            .option("path", f"{base}/{name}")
            .option("checkpointLocation", f"{base}/checkpoints/ingest_{name}")
            .partitionBy("date").trigger(**trigger).start())
    if store is None:
        return queries
    queries.append(
        windowed(clean(events)).writeStream.queryName("windows").outputMode("update")
        .foreachBatch(lambda batch, _id: apply_windows(store, _rows(batch)))
        .option("checkpointLocation", f"{base}/checkpoints/windows")
        .trigger(**trigger).start())
    queries.append(
        clean(events).select("date").writeStream.queryName("dates")
        .foreachBatch(lambda batch, _id: store.mark_dirty(
            [r["date"] for r in batch.distinct().collect() if r["date"]]))
        .option("checkpointLocation", f"{base}/checkpoints/dates")
        .trigger(**trigger).start())
    return queries


def main():
    from spark.listener import ProgressLog
    from spark.serving import PgStore

    store = PgStore()
    spark = (SparkSession.builder.appName("vela-stream")
             .config("spark.sql.session.timeZone", "UTC").getOrCreate())
    spark.streams.addListener(ProgressLog(store))
    source = (spark.readStream.format("kafka")
              .option("kafka.bootstrap.servers", os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092"))
              .option("subscribe", TOPIC)
              .option("startingOffsets", "earliest")  # first run only; then the checkpoint
              # past Kafka's 7-day retention after a long stop: continue, don't crash-loop
              .option("failOnDataLoss", "false")
              .load())
    start(source, storage_base(), store)
    spark.streams.awaitAnyTermination()


if __name__ == "__main__":
    main()
