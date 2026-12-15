# Multi-stage Dockerfile dla AgentPulse Appliance (Linux)
# Zgodny ze Standardem 1.8.5 oraz regułami agenta devops-docker-engineer.
# Baza ze statycznym SHA256 digestem (ta sama warstwa bazowa co docker/selftest.Dockerfile).
# Wersje i sumy narzędzi: konwencja pinów `ARG <ID>_VERSION` + jedna suma (AGP-106, docker/README.md „Wersje narzędzi”).
ARG PYTHON_BASE_IMAGE=python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258

# --- Etap 1: Builder (narzędzia kompilacji i pakiety pomocnicze) ---
FROM ${PYTHON_BASE_IMAGE} AS builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        libc6-dev \
        make \
        git \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir --prefix=/install \
    pytest==8.3.3 \
    pytest-xdist==3.6.1 \
    execnet==2.1.1 \
    jsonschema==4.23.0

# --- Etap 2: Runtime (obraz produkcyjny appliance ze wsparciem Herdr i Agentów AI) ---
FROM ${PYTHON_BASE_IMAGE} AS runtime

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
    && git config --system color.ui auto \
    && git config --system core.pager "less -FRX" \
    && git config --system alias.st "status -sb" \
    && git config --system alias.lg "log --oneline --graph --decorate -n 25" \
    && git config --system alias.wt "worktree list" \
    && git config --system alias.br "branch -vv"

# Piny i sumy dotyczą wyłącznie linux-x86_64 (decyzja Właściciela, AGP-106) — inna architektura przerywa budowę.
RUN arch="$(uname -m)"; \
    if [ "${arch}" != "x86_64" ]; then \
        echo "Błąd budowy: obraz appliance wspiera tylko linux-x86_64 (uname -m = ${arch}); piny narzędzi w AGP-106" >&2; \
        exit 1; \
    fi

# Konfiguracja Herdr i integracje `claude` / `antigravity-cli` NIE są zapisywane w obrazie: trafiają do
# `.apcfg/home` przy starcie (docker/entrypoint.sh, AGP-038) — w obrazie tylko binaria.
# Herdr TUI (herdr.dev): plik wydania z GitHub, suma z manifestu https://herdr.dev/latest.json.
ARG HERDR_VERSION=0.9.5
ARG HERDR_SHA256=14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d
RUN set -eu; \
    curl -fsSL -o /tmp/herdr "https://github.com/herdrdev/herdr/releases/download/v${HERDR_VERSION}/herdr-linux-x86_64"; \
    echo "${HERDR_SHA256}  /tmp/herdr" | sha256sum -c -; \
    install -m 0755 /tmp/herdr /usr/local/bin/herdr; \
    rm -f /tmp/herdr; \
    ln -sf /usr/local/bin/herdr /usr/local/bin/herder; \
    printf '#!/bin/bash\nif [ $# -gt 0 ]; then\n  exec /bin/bash "$@"\nfi\nexec /bin/bash --rcfile /etc/git-bash.bashrc -i\n' > /usr/local/bin/git-bash; \
    chmod +x /usr/local/bin/git-bash

# Herdr Core (`hc`): archiwum wydania, suma z manifestu https://releases.herdr.dev/core/<wersja>/manifest.json.
ARG HC_VERSION=0.1.18
ARG HC_SHA256=5b2f97cb4b2a9d7a6b2cc5942628203ed9fbb7cc0c2b4b09ad8a6f5648e246b7
RUN set -eu; \
    mkdir /tmp/hc; \
    curl -fsSL -o /tmp/hc/herdr-core.tar.gz "https://releases.herdr.dev/core/${HC_VERSION}/herdr-core-linux-x86_64.tar.gz"; \
    echo "${HC_SHA256}  /tmp/hc/herdr-core.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/hc/herdr-core.tar.gz -C /tmp/hc; \
    install -m 0755 /tmp/hc/herdr-core /usr/local/bin/herdr-core; \
    ln -sf /usr/local/bin/herdr-core /usr/local/bin/hc; \
    rm -rf /tmp/hc

# Claude Code: oba tarballe z rejestru npm (pakiet główny i natywny linux-x64), `integrity` = `npm view <pakiet>@<wersja>
# dist.integrity` (SHA-512 w base64); instalacja offline z dwóch plików — sposób zmierzony przez Planistę (AGP-106).
ARG CLAUDE_CODE_VERSION=2.1.319
ARG CLAUDE_CODE_INTEGRITY=sha512-XoyAxGXBmNsb9ahz0xLAtyz/I6b1j+4lyLpucyTQIq4FcKUxrMDM2AzA2sHipHoN1DdMJINQQrLZxRZRq7FqBA==
ARG CLAUDE_CODE_LINUX_X64_VERSION=2.1.319
ARG CLAUDE_CODE_LINUX_X64_INTEGRITY=sha512-FO4Sd23BO1VCQPiJe5vG3bNnmV5+YiTau7o1lqK3Fr5VlE4TLdKiyYpwQRwEXO91kE2l12Ep2i7J19T8Md2oOQ==
RUN set -eu; \
    mkdir /tmp/claude-code; \
    cd /tmp/claude-code; \
    curl -fsSL -o "claude-code-${CLAUDE_CODE_VERSION}.tgz" \
        "https://registry.npmjs.org/@anthropic-ai/claude-code/-/claude-code-${CLAUDE_CODE_VERSION}.tgz"; \
    curl -fsSL -o "claude-code-linux-x64-${CLAUDE_CODE_LINUX_X64_VERSION}.tgz" \
        "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-${CLAUDE_CODE_LINUX_X64_VERSION}.tgz"; \
    for pin in "${CLAUDE_CODE_INTEGRITY} claude-code-${CLAUDE_CODE_VERSION}.tgz" \
               "${CLAUDE_CODE_LINUX_X64_INTEGRITY} claude-code-linux-x64-${CLAUDE_CODE_LINUX_X64_VERSION}.tgz"; do \
        integrity="${pin%% *}"; \
        file="${pin#* }"; \
        case "${integrity}" in sha512-*) ;; *) echo "Błąd budowy: integrity ${file} bez prefiksu sha512-" >&2; exit 1 ;; esac; \
        hex="$(printf '%s' "${integrity#sha512-}" | base64 -d | od -An -v -tx1 | tr -d ' \n')"; \
        echo "${hex}  ${file}" | sha512sum -c -; \
    done; \
    npm install -g --offline "./claude-code-${CLAUDE_CODE_VERSION}.tgz" "./claude-code-linux-x64-${CLAUDE_CODE_LINUX_X64_VERSION}.tgz"; \
    cd /; \
    rm -rf /tmp/claude-code; \
    test "$(DISABLE_AUTOUPDATER=1 claude --version)" = "${CLAUDE_CODE_VERSION} (Claude Code)"

# Antigravity CLI (`agy`): manifest .../manifests/linux_amd64.json wskazuje tylko najnowszą wersję, a adres pliku zawiera
# numer kompilacji — stąd AGY_URL. Samoaktualizacja wyłączona: AGY_CLI_DISABLE_AUTO_UPDATE=true (wartość `1` nie działa).
ARG AGY_VERSION=1.5.9
ARG AGY_URL=https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.9-4515810895593472/linux-x64/cli_linux_x64.tar.gz
ARG AGY_SHA512=d01eb13ba7750eed18907f1ae8860864371e0ad9064415e8d033d22b4bd7b9b4e4c7f962058520b452d67db1c33163d9a889d55a7dffa159596ec6cd91a87b79
RUN set -eu; \
    mkdir /tmp/agy; \
    curl -fsSL -o /tmp/agy/cli_linux_x64.tar.gz "${AGY_URL}"; \
    echo "${AGY_SHA512}  /tmp/agy/cli_linux_x64.tar.gz" | sha512sum -c -; \
    tar -xzf /tmp/agy/cli_linux_x64.tar.gz -C /tmp/agy antigravity; \
    install -o root -g root -m 0755 /tmp/agy/antigravity /usr/local/bin/agy; \
    rm -rf /tmp/agy; \
    test "$(AGY_CLI_DISABLE_AUTO_UPDATE=true agy --version)" = "${AGY_VERSION}"

# Klient Docker CLI dla laboratorium sond `lab` (D-27, AGP-124): wyłącznie binarka `docker/docker`, bez demona.
ARG DOCKER_CLI_VERSION=29.10.1
ARG DOCKER_CLI_SHA256=061642059fa7f2ed9b2f04a327a951cff4249585cf04b2661c2a6539197c9962
RUN set -eu; \
    mkdir /tmp/docker-cli; \
    curl -fsSL -o /tmp/docker-cli/docker.tgz \
        "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_CLI_VERSION}.tgz"; \
    echo "${DOCKER_CLI_SHA256}  /tmp/docker-cli/docker.tgz" | sha256sum -c -; \
    tar -xzf /tmp/docker-cli/docker.tgz -C /tmp/docker-cli docker/docker; \
    install -o root -g root -m 0755 /tmp/docker-cli/docker/docker /usr/local/bin/docker; \
    rm -rf /tmp/docker-cli; \
    ver="$(docker --version)"; \
    case "${ver}" in *"${DOCKER_CLI_VERSION}"*) ;; *) echo "Błąd budowy: docker --version='${ver}' bez ${DOCKER_CLI_VERSION}" >&2; exit 1 ;; esac

# Wtyczka `docker compose` dla klienta Docker CLI (D-27, AGP-124): suma z oficjalnego `checksums.txt` wydania.
ARG DOCKER_COMPOSE_PLUGIN_VERSION=5.8.0
ARG DOCKER_COMPOSE_PLUGIN_SHA256=b8840f5008c447f41fce0a57ae3adeab42c89b1eb6e6012524bcabbfb4ffbaf6
RUN set -eu; \
    curl -fsSL -o /tmp/docker-compose \
        "https://github.com/docker/compose/releases/download/v${DOCKER_COMPOSE_PLUGIN_VERSION}/docker-compose-linux-x86_64"; \
    echo "${DOCKER_COMPOSE_PLUGIN_SHA256}  /tmp/docker-compose" | sha256sum -c -; \
    install -d -m 0755 /usr/local/lib/docker/cli-plugins; \
    install -o root -g root -m 0755 /tmp/docker-compose /usr/local/lib/docker/cli-plugins/docker-compose; \
    rm -f /tmp/docker-compose; \
    ver="$(docker compose version)"; \
    case "${ver}" in *"v${DOCKER_COMPOSE_PLUGIN_VERSION}"*) ;; *) echo "Błąd budowy: docker compose version='${ver}' bez v${DOCKER_COMPOSE_PLUGIN_VERSION}" >&2; exit 1 ;; esac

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
    DISABLE_AUTOUPDATER=1 \
    AGY_CLI_DISABLE_AUTO_UPDATE=true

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
COPY docker/serve.sh /app/docker/serve.sh
COPY docker/serve_support.py /app/docker/serve_support.py
RUN chmod 0755 /app/docker/entrypoint.sh /app/docker/serve.sh /app/docker/serve_support.py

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
CMD ["/app/docker/serve.sh", "python", "/app/src/server.py", "--host", "0.0.0.0", "--port", "8765", "--web", "/app/web", "--discover", "/workspace"]
