# Kelepir Radar container image for a generic Linux server (release 1.1, server mode).
#
# Built by deploy/install/linux/kur.sh through docker-compose.yml (build context = repo root).
# Unlike the owner's private image (deploy/Dockerfile) it has no Claude Code CLI and no CPU
# smoke test: in this image the AI runs through an API provider chosen in the wizard
# (anthropic / openai / gemini, key in secrets.yaml) or stays off ("none").
#
# No secrets in the image: profile.yaml and secrets.yaml live in the data volume (/data).

ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

LABEL org.opencontainers.image.title="kelepir-radar" \
      org.opencontainers.image.description="Kelepir Radar - ikinci el arac firsat degerlendirici (sunucu modu)"

# The container user gets the UID/GID of the host user that owns the data folder (kur.sh writes
# them to .env), so files in the data folder stay readable on the host.
ARG KELEPIR_UID=1000
ARG KELEPIR_GID=1000

ENV TZ=Europe/Istanbul \
    LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src \
    KELEPIR_CONFIG_DIR=/app/config \
    KELEPIR_DATA_DIR=/data \
    KELEPIR_MODE=server

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends tini tzdata ca-certificates; \
    rm -rf /var/lib/apt/lists/*; \
    if ! getent group "${KELEPIR_GID}" >/dev/null; then groupadd --gid "${KELEPIR_GID}" kelepir; fi; \
    test "${KELEPIR_UID}" != "0"; \
    if getent passwd "${KELEPIR_UID}" >/dev/null; then userdel --remove "$(getent passwd "${KELEPIR_UID}" | cut -d: -f1)" || true; fi; \
    useradd --uid "${KELEPIR_UID}" --gid "${KELEPIR_GID}" --create-home --shell /bin/bash kelepir; \
    install -d -o kelepir -g "${KELEPIR_GID}" -m 0700 /data; \
    install -d -o kelepir -g "${KELEPIR_GID}" -m 0755 /home/kelepir/Downloads /home/kelepir/Downloads/Kelepir

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt

# The app runs from the source tree (like on the PC): config_dir() = /app/config. The extension
# folder is copied so the wizard can point at it.
COPY src/ /app/src/
COPY config/ /app/config/
COPY extension/ /app/extension/
RUN python -m compileall -q /app/src

USER kelepir

EXPOSE 8765

# GET /saglik answers 200 (or 503 when a critical part failed); it is open from localhost even
# when the panel password is on. ProxyHandler({}) ignores a company HTTP_PROXY.
HEALTHCHECK --interval=1m --timeout=20s --start-period=2m --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8765/saglik', timeout=15)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
# KELEPIR_MODE=server: the app binds all interfaces and refuses to start without panel_password.
CMD ["python", "-m", "kelepir", "panel", "--no-browser"]
