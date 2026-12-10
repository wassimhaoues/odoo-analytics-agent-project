"""Progress of the streaming queries (plan 0002 §5): one JSON line per event in the `stream`
logs, and the latest record per query in analytics-db `stream_health` (+ rows written per
hour in `ingest_hourly`: clean and quarantine counts, from the queries' observe() metrics). Idle events keep the heartbeat moving when there is no traffic (P17);
the Kafka offsets feed the lag in the gateway's /v1/health.

A database error is logged and skipped: health must never stop the job.
"""
import json
from datetime import datetime, timezone

from pyspark.sql.streaming import StreamingQueryListener


def _log(**record):
    print("vela-progress " + json.dumps(record, default=str), flush=True)


def _time(text):
    """Spark's ISO-8601 UTC text (2026-12-08T10:00:00.000Z) → naive UTC datetime."""
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc) \
        .replace(tzinfo=None)  # noqa: UP017 (runs on Python 3.10)


def kafka_offsets(progress):
    """{"<partition>": next offset} of the Kafka source after the batch, or None."""
    for source in progress.sources:
        if source.endOffset and source.description.startswith("KafkaV2"):
            offsets = json.loads(source.endOffset)
            return next(iter(offsets.values()), None)
    return None


class ProgressLog(StreamingQueryListener):
    def __init__(self, store=None):
        super().__init__()
        self.store, self.names = store, {}

    def _save(self, **record):
        _log(**record)
        if self.store is None or not record.get("query"):
            return
        try:
            self.store.record_health({**record, "at": _time(record["at"])})
        except Exception as exc:  # noqa: BLE001 - see module docstring
            _log(kind="health_error", error=str(exc)[:300])

    def onQueryStarted(self, event):
        self.names[str(event.id)] = event.name
        self._save(kind="started", query=event.name, at=event.timestamp)

    def onQueryProgress(self, event):
        p = event.progress
        observed = p.observedMetrics.get(p.name)  # rows written, for the ingest queries
        self._save(kind="progress", query=p.name, batch=p.batchId, at=p.timestamp,
                   rows=p.numInputRows, rows_per_s=round(p.processedRowsPerSecond or 0, 1),
                   offsets=kafka_offsets(p), written=observed["rows"] if observed else None)

    def onQueryIdle(self, event):
        self._save(kind="idle", query=self.names.get(str(event.id)), at=event.timestamp)

    def onQueryTerminated(self, event):
        query = self.names.get(str(event.id))
        _log(kind="terminated", query=query, error=event.exception)
        if self.store is not None and query:
            try:
                self.store.record_health({"query": query, "kind": "terminated",
                                          "at": datetime.now(timezone.utc).replace(tzinfo=None),  # noqa: UP017
                                          "error": (event.exception or "")[:1000] or None})
            except Exception as exc:  # noqa: BLE001
                _log(kind="health_error", error=str(exc)[:300])
