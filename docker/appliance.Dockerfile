# Multi-stage Dockerfile dla AgentPulse Appliance (Linux)
# Zgodny ze Standardem 1.8.5 oraz regułami agenta devops-docker-engineer.
# Baza ze statycznym SHA256 digestem (ta sama warstwa bazowa co docker/selftest.Dockerfile).

# --- Etap 1: Builder (narzędzia kompilacji i pakiety pomocnicze) ---
FROM python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258 AS builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        libc6-dev \
        make \
        git \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir --prefix=/install \
    pytest==8.3.3 \
    jsonschema==4.23.0

# --- Etap 2: Runtime (minimalny obraz produkcyjny appliance) ---
FROM python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258 AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git \
        make \
        bash \
        tmux \
        procps \
        coreutils \
        openssh-client \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/*

RUN echo 'set -g mouse on\nset -g default-terminal "xterm-256color"\nset -g status-style "bg=colour235,fg=colour136"\n' > /root/.tmux.conf

COPY --from=builder /install /usr/local

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    AGENTPULSE_WORKSPACE_ROOT=/workspace \
    PYTHONPATH=/app

WORKDIR /app
COPY src/ /app/src/
COPY contracts/ /app/contracts/
COPY web/ /app/web/
COPY agentpulse.example.json /app/agentpulse.example.json
COPY CLAUDE.md /app/CLAUDE.md
COPY GEMINI.md /app/GEMINI.md

RUN echo '#!/bin/sh\nexec python -m src.terminal_bridge --herder "$@"' > /usr/local/bin/herder \
    && chmod +x /usr/local/bin/herder

RUN mkdir -p /workspace

WORKDIR /workspace

EXPOSE 8765

CMD ["python", "/app/src/server.py", "--host", "0.0.0.0", "--port", "8765", "--web", "/app/web", "--discover", "/workspace"]
