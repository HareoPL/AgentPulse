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
        git-lfs \
        tig \
        less \
        nano \
        jq \
        diffutils \
        patch \
        bash-completion \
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
    && rm -rf /var/lib/apt/lists/* \
    && git lfs install --system 2>/dev/null || true \
    && git config --system --add safe.directory "*" \
    && git config --system color.ui auto \
    && git config --system core.pager "less -FRX" \
    && git config --system alias.st "status -sb" \
    && git config --system alias.lg "log --oneline --graph --decorate -n 25" \
    && git config --system alias.wt "worktree list" \
    && git config --system alias.br "branch -vv"

# Konfiguracja Herdr i integracje `claude` / `antigravity-cli` NIE są zapisywane w obrazie: trafiają do
# `.apcfg/home` przy starcie (docker/entrypoint.sh, AGP-038) — w obrazie tylko binaria.
# Instalacja oficjalnego Herdr TUI (herdr) oraz Herdr Core (hc) — dedykowany runtime i menedżer terminala agentów AI (herdr.dev)
RUN curl -fsSL https://herdr.dev/install.sh | HERDR_INSTALL_DIR=/usr/local/bin sh \
    && curl -fsSL https://releases.herdr.dev/core/install.sh | HC_INSTALL_DIR=/usr/local/bin sh \
    && ln -sf /usr/local/bin/herdr /usr/local/bin/herder 2>/dev/null || true \
    && printf '#!/bin/bash\nif [ $# -gt 0 ]; then\n  exec /bin/bash "$@"\nfi\nexec /bin/bash --rcfile /etc/git-bash.bashrc -i\n' > /usr/local/bin/git-bash \
    && chmod +x /usr/local/bin/git-bash

# Instalacja silników agentów AI w Linuksie: Claude Code oraz Antigravity CLI (agy)
RUN npm install -g @anthropic-ai/claude-code \
    && (curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- -d /usr/local/bin 2>/dev/null \
        || curl -fsSL https://antigravity.google/cli/install.sh | bash 2>/dev/null \
        || true) \
    && (cp /root/.local/bin/agy /usr/local/bin/agy 2>/dev/null || true) \
    && (chmod +x /usr/local/bin/agy 2>/dev/null || true)

# Konfiguracja tmux systemowa — niezależna od HOME użytkownika `agent`.
COPY docker/.tmux.conf /etc/tmux.conf

COPY --from=builder /install /usr/local

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    SHELL=/bin/bash \
    PYTHONUNBUFFERED=1 \
    AGENTPULSE_WORKSPACE_ROOT=/workspace \
    PYTHONPATH=/app \
    HOME=/workspace/.apcfg/home \
    XDG_CACHE_HOME=/tmp/cache \
    npm_config_cache=/tmp/npm \
    HERDR_SOCKET_PATH=/workspace/.apcfg/home/.config/herdr/herdr.sock \
    DISABLE_AUTOUPDATER=1

WORKDIR /app
COPY src/ /app/src/
COPY contracts/ /app/contracts/
COPY web/ /app/web/
COPY agentpulse.example.json /app/agentpulse.example.json
COPY CLAUDE.md /app/CLAUDE.md
COPY GEMINI.md /app/GEMINI.md

# Profil Terminala Gita (/etc/git-bash.bashrc) generowany w czasie budowy z kodu aplikacji — w runtime
# użytkownik `agent` nie ma prawa zapisu do /etc (src/terminal_bridge.py pomija wtedy zapis).
RUN python -c "import sys; sys.path.insert(0, '/app'); from src.terminal_bridge import _ensure_git_bash_environment; _ensure_git_bash_environment()" \
    && test -f /etc/git-bash.bashrc

# Wartości domyślne `.apcfg` i bootstrap przy starcie (kopiowane wyłącznie brakujące pliki, AGP-038).
COPY docker/defaults/apcfg/ /app/defaults/apcfg/
COPY docker/entrypoint.sh /app/docker/entrypoint.sh
RUN chmod 0755 /app/docker/entrypoint.sh

# Użytkownik non-root `agent` (uid/gid 1000): `claude` odmawia --dangerously-skip-permissions pod root.
# HOME w `.apcfg/home` na zamontowanym workspace — cały stan agentów przeżywa usunięcie kontenera (D-10).
# Obraz startuje jako root: entrypoint.sh jednorazowo przejmuje pliki workspace po dawnym kontenerze root
# (bind mount drvfs/9p z `metadata` na Docker Desktop), a potem przez `setpriv` (util-linux) uruchamia
# wszystko jako `agent`. Nie dodawać `USER agent` — faza migracji praw nie miałaby uprawnień.
RUN command -v setpriv >/dev/null \
    && groupadd --gid 1000 agent \
    && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /workspace/.apcfg/home --shell /bin/bash agent \
    && mkdir -p /workspace /tmp/cache /tmp/npm \
    && chown agent:agent /workspace /tmp/cache /tmp/npm

# Profile opcjonalne obrazu (D-25, AGP-119): wybór wyłącznie przy budowie przez APPLIANCE_PROFILES.
# Blok na końcu etapu runtime, aby zmiana APPLIANCE_PROFILES nie unieważniała pamięci podręcznej wcześniejszych warstw.
ARG APPLIANCE_PROFILES=""
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY docker/profiles/ /opt/agentpulse/profiles/
RUN set -eu; \
    chmod 0755 /opt/agentpulse/profiles/*.sh; \
    KNOWN_PROFILES="gui-test"; \
    for p in ${APPLIANCE_PROFILES}; do \
        found=0; \
        for k in ${KNOWN_PROFILES}; do \
            if [ "${p}" = "${k}" ]; then \
                found=1; \
                break; \
            fi; \
        done; \
        if [ "${found}" -eq 0 ]; then \
            echo "Błąd budowy: nieznany profil obrazu '${p}'. Dozwolone profile: ${KNOWN_PROFILES}" >&2; \
            exit 1; \
        fi; \
    done
RUN set -eu; \
    for p in ${APPLIANCE_PROFILES}; do \
        if [ "${p}" = "gui-test" ]; then \
            /opt/agentpulse/profiles/gui-test.sh; \
            break; \
        fi; \
    done
ENV AGENTPULSE_PROFILES="${APPLIANCE_PROFILES}"
LABEL org.agentpulse.profiles="${APPLIANCE_PROFILES}"

USER root

WORKDIR /workspace

EXPOSE 8765

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["python", "/app/src/server.py", "--host", "0.0.0.0", "--port", "8765", "--web", "/app/web", "--discover", "/workspace"]
