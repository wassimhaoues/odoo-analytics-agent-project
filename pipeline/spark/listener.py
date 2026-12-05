"""Progress of the streaming queries, one JSON line per event in the `stream` logs (plan §5).

Idle events keep a heartbeat when there is no traffic. Phase C writes the same records to the
`stream_health` table (heartbeat for Odoo, Kafka lag for /v1/health).
"""
import json

from pyspark.sql.streaming import StreamingQueryListener


def _log(**record):
    print("vela-progress " + json.dumps(record, default=str), flush=True)


class ProgressLog(StreamingQueryListener):
    def onQueryStarted(self, event):
        _log(kind="started", query=event.name, at=event.timestamp)

    def onQueryProgress(self, event):
        p = event.progress
        _log(kind="progress", query=p.name, batch=p.batchId, at=p.timestamp,
             rows=p.numInputRows, rows_per_s=round(p.processedRowsPerSecond or 0, 1),
             offsets=json.loads(p.sources[0].endOffset) if p.sources else None)

    def onQueryIdle(self, event):
        _log(kind="idle", at=event.timestamp)

    def onQueryTerminated(self, event):
        _log(kind="terminated", error=event.exception)
