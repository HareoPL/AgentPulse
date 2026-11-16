#!/bin/sh
# Profil obrazu appliance/test: Playwright 1.65.2 + Chromium Headless Shell (--only-shell).
# Uruchamiany wyłącznie w czasie budowy obrazu Dockera jako root (D-25, AGP-119).
set -eu

export DEBIAN_FRONTEND=noninteractive
: "${PLAYWRIGHT_BROWSERS_PATH:=/ms-playwright}"
export PLAYWRIGHT_BROWSERS_PATH

apt-get update
apt-get install -y --no-install-recommends libatomic1
pip install --no-cache-dir playwright==1.65.2 greenlet==3.5.6
mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}"
python3 -m playwright install --with-deps --only-shell chromium
chmod -R a+rX "${PLAYWRIGHT_BROWSERS_PATH}"
rm -rf /var/lib/apt/lists/*
