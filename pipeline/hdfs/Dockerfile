# HDFS NameNode / DataNode (plan 0002 §3): the official image plus one folder for the volume.
# A Docker volume on a new path is owned by root; /data here is owned by the image's `hadoop`
# user, so the volume inherits that on first use. Build context: pipeline/
FROM apache/hadoop:3.5.0@sha256:46980ea1653eb3453d9cf43c4b7cb69c4729e19612d4902da0372d11e11a7a12
USER root
RUN mkdir /data && chown hadoop:users /data
USER hadoop
