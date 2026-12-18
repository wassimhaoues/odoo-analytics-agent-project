# The official Odoo image + the OpenAI SDK for vela_ai_agent (ADR 0013).
# Pinned build 20.0-20261112; bump deliberately (ADR 0004).
FROM odoo:20.0@sha256:8bcae4c1f895683ee851e19dd3e7d999e81e770defe9015bc9dad8bbf10f2b0d

USER root
COPY requirements.txt /tmp/vela-requirements.txt
# --break-system-packages: installs in /usr/local, next to the Debian packages Odoo uses.
# --ignore-installed: pip cannot replace the Debian copies (typing_extensions, idna, h11), so
# newer ones go first on the path and the Debian files stay untouched.
# --no-deps + hashes: exactly the locked files, the same for every developer.
RUN pip install --no-cache-dir --only-binary :all: --break-system-packages --ignore-installed \
      --no-deps --require-hashes \
      -r /tmp/vela-requirements.txt \
    && python3 -c "import openai"
USER odoo
