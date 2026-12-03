# Generator: synthetic vela.events.v1 traffic (plan 0002 §7). Build context: pipeline/
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
RUN pip install --no-cache-dir --only-binary :all: confluent-kafka==2.16.2
COPY common/ common/
COPY generator/ generator/
USER 10001
ENTRYPOINT ["python", "-m", "generator"]
