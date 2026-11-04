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

# --- Etap 2: Runtime (obraz produkcyjny appliance ze wsparciem Herdr i Agentów AI) ---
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
        tar \
        nodejs \
        npm \
    && rm -rf /var/lib/apt/lists/*

# Instalacja oficjalnego Herdr Core (hc) — dedykowany runtime i menedżer terminala agentów AI (herdr.dev)
RUN curl -fsSL https://releases.herdr.dev/core/install.sh | HC_INSTALL_DIR=/usr/local/bin sh \
    && ln -sf /usr/local/bin/herdr-core /usr/local/bin/herder 2>/dev/null || true

# Instalacja silników agentów AI w Linuksie: Claude Code oraz Antigravity CLI (agy)
RUN npm install -g @anthropic-ai/claude-code \
    && (curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- -d /usr/local/bin 2>/dev/null \
        || curl -fsSL https://antigravity.google/cli/install.sh | bash 2>/dev/null \
        || true) \
    && (cp /root/.local/bin/agy /usr/local/bin/agy 2>/dev/null || true) \
    && (chmod +x /usr/local/bin/agy 2>/dev/null || true)

COPY docker/.tmux.conf /root/.tmux.conf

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

# Skrypt wejściowy dla Agenta Zarządcy w Herdr
RUN printf '#!/bin/sh\nif [ $# -eq 0 ]; then\n  if command -v hc >/dev/null 2>&1; then\n    hc get supervisor >/dev/null 2>&1 || hc run --bg --name supervisor --cwd "${AGENTPULSE_WORKSPACE_ROOT:-/workspace}" python -m src.terminal_bridge --herder\n    exec hc attach supervisor\n  else\n    exec python -m src.terminal_bridge --herder\n  fi\nfi\nexec hc "$@"\n' > /usr/local/bin/herder \
    && chmod +x /usr/local/bin/herder

RUN mkdir -p /workspace

WORKDIR /workspace

EXPOSE 8765

CMD ["python", "/app/src/server.py", "--host", "0.0.0.0", "--port", "8765", "--web", "/app/web", "--discover", "/workspace"]
