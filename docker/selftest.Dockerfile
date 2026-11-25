# Obraz samotestu bramek (standard 1.8.4). Samotest to ~140 prawdziwych `git commit` przez hooki w repo tymczasowym:
# na Linuksie trwa ~15 s, w Git Bash na Windows 25–27 min (uruchomienie procesu kosztuje 0,2–0,5 s). selftest.sh sam
# buduje ten obraz (`standard-selftest:local`) i uruchamia się w nim, gdy Docker jest dostępny; SELFTEST_NO_DOCKER=1
# wymusza bieg lokalny. Baza = ta sama przypięta warstwa co docker/test.Dockerfile projektu pilotażowego (jedna
# warstwa w cache, brak nowego pobrania). Potrzebne tylko: git, bash, awk, coreutils.
ARG PYTHON_BASE_IMAGE=python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258
FROM ${PYTHON_BASE_IMAGE}
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*
ENV LANG=C.UTF-8 LC_ALL=C.UTF-8
WORKDIR /work
