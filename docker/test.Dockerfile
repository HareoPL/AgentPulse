ARG PYTHON_BASE_IMAGE=python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258
FROM ${PYTHON_BASE_IMAGE}
RUN apt-get update \
    && apt-get install -y --no-install-recommends git make gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pytest==8.3.3 pytest-xdist==3.6.1 execnet==2.1.1 jsonschema==4.23.0
ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    AGENTPULSE_PROFILES=gui-test
COPY profiles/ /opt/agentpulse/profiles/
RUN chmod 0755 /opt/agentpulse/profiles/*.sh \
    && /opt/agentpulse/profiles/gui-test.sh
WORKDIR /work
CMD ["sh", "-c", "make test-pr-safe"]
