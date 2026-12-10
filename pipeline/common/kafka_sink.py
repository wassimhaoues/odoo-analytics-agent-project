"""Kafka producer shared by the gateway and the generator (plan 0002 §3, P7).

Idempotent producer, acks=all: a batch counts as written only when every record is
acknowledged by the broker. Anything else raises SinkUnavailable and the whole batch is
answered 503, so Odoo retries it (at least once; Spark deduplicates on event_id).
"""
import json
import os

TOPIC = "vela.events.v1"
FLUSH_TIMEOUT_S = 8  # under Odoo's 10 s client timeout (services/delivery.py): a clean 503


class SinkUnavailable(Exception):
    """Kafka did not acknowledge the batch."""


def record_of(envelope):
    """(key, value, headers) for one valid envelope, unchanged (contract: no field edits)."""
    key = envelope.get("session") or envelope["event_id"]
    value = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
    return key.encode(), value.encode(), [("event_id", envelope["event_id"].encode())]


class KafkaSink:
    def __init__(self, bootstrap=None, topic=TOPIC):
        from confluent_kafka import Producer  # imported here so tests run without librdkafka

        self.topic = topic
        self.bootstrap = bootstrap or os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")
        self._offsets_client = None
        self.producer = Producer({
            "bootstrap.servers": self.bootstrap,
            "enable.idempotence": True,
            "acks": "all",
            "linger.ms": 5,
            "message.timeout.ms": FLUSH_TIMEOUT_S * 1000 - 1000,
            "client.id": "vela-gateway",
        })

    def send(self, envelopes):
        errors = []

        def on_delivery(err, _msg):
            if err is not None:
                errors.append(err)

        try:
            for envelope in envelopes:
                key, value, headers = record_of(envelope)
                self.producer.produce(self.topic, value=value, key=key, headers=headers,
                                      on_delivery=on_delivery)
                self.producer.poll(0)
        except BufferError as exc:
            raise SinkUnavailable("producer queue full") from exc
        remaining = self.producer.flush(FLUSH_TIMEOUT_S)
        if remaining:
            self.producer.purge(in_queue=True, in_flight=False)
            self.producer.poll(0)
            raise SinkUnavailable(f"{remaining} record(s) not acknowledged")
        if errors:
            raise SinkUnavailable(f"delivery failed: {errors[0]}")

    def end_offsets(self):
        """{partition: (earliest, end)} of the topic, for the lag in /v1/health; None on error."""
        from confluent_kafka import Consumer, KafkaException, TopicPartition

        try:
            if self._offsets_client is None:
                self._offsets_client = Consumer({
                    "bootstrap.servers": self.bootstrap, "group.id": "vela-gateway-lag",
                    "enable.auto.commit": False, "client.id": "vela-gateway-lag"})
            meta = self._offsets_client.list_topics(topic=self.topic, timeout=3)
            return {p: self._offsets_client.get_watermark_offsets(
                        TopicPartition(self.topic, p), timeout=3)
                    for p in meta.topics[self.topic].partitions}
        except (KafkaException, KeyError):  # lag is informative: unknown, not an error
            return None

    def ready(self):
        """Broker reachable (metadata within 3 s)."""
        try:
            self.producer.list_topics(topic=self.topic, timeout=3)
        except Exception:  # noqa: BLE001 - any client error means "not ready"
            return False
        return True
