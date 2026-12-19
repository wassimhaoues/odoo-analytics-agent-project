# Spark image for spark-master, spark-worker and the `stream` driver (plan 0002 §3).
# Build context: pipeline/. Target `test` adds pytest for the Spark unit tests (README).
FROM apache/spark:4.3.0-java21-python3@sha256:3dedc5c8665a6f472e2f0a3a828207a79a30785090ef325d3af219cb90a73d63 AS runtime
USER root
# Kafka source for Structured Streaming and the two dependencies Spark doesn't ship
# (spark-sql-kafka 4.3.0 pom). Pinned and checksummed at build time, never fetched at job start.
# Google's mirror of Maven Central: repo1.maven.org sometimes refuses GitHub's runners
ARG MAVEN=https://maven-central.storage-download.googleapis.com/maven2
ADD --chmod=644 --checksum=sha256:3e458fbf575e8bcdb58f2f3b1a6c51b60e47a75c627f242bc6911fb04de6939b \
  ${MAVEN}/org/apache/spark/spark-sql-kafka-0-10_2.13/4.3.0/spark-sql-kafka-0-10_2.13-4.3.0.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:e36eeca0a3950518567fa8d744e9948880fdc79a478baadad00e305d145d97c9 \
  ${MAVEN}/org/apache/spark/spark-token-provider-kafka-0-10_2.13/4.3.0/spark-token-provider-kafka-0-10_2.13-4.3.0.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:014b4ef36884478a932641818b080c36a8f8e2e92dc771e800c9d2694f4f83d8 \
  ${MAVEN}/org/apache/kafka/kafka-clients/3.9.2/kafka-clients-3.9.2.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:f77a5060d6936a9144023584232f9de3f2248f1abfe156e9d31795f18770674f \
  ${MAVEN}/org/apache/commons/commons-pool2/2.13.1/commons-pool2-2.13.1.jar /opt/spark/jars/
# analytics-db client for the windows query and the progress listener (spark/serving.py);
# VELA_STORAGE=file (profile stream): a new named volume on /data copies this owner
RUN python3 -m pip install --no-cache-dir --only-binary :all: "psycopg[binary]==3.3.10" \
 && mkdir -p /data/vela && chown -R spark /data
COPY common/ /opt/vela/common/
COPY spark/ /opt/vela/spark/
# executors import common.schema in the validation UDF: same code on driver and workers;
# Spark's own python dirs so plain python3 (tests) finds pyspark like spark-submit does;
# TZ=UTC: collect() turns timestamps into naive datetimes in the process time zone
ENV PYTHONPATH=/opt/vela:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=UTC
WORKDIR /opt/vela
USER spark

FROM runtime AS test
USER root
RUN python3 -m pip install --no-cache-dir --only-binary :all: pytest==9.2.0
USER spark
