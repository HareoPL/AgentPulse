#!/bin/sh
# Buduje obraz testowy i uruchamia w nim testy (repozytorium montowane w /work).
# To jest przebieg recenzenta i CI — ta sama komenda wszędzie.
#   sh docker/run-tests.sh                      # komplet pr-safe (BEZ SIECI: --network none — pr-safe to tryb bez sieci naprawdę, nie z definicji)
#   sh docker/run-tests.sh <polecenie> [arg…]   # dowolne polecenie w kontenerze
#   TEST_NETWORK=1 sh docker/run-tests.sh …     # z siecią (tylko tryby live-*, nigdy pr-safe)
# Kontekst budowy = katalog docker/ (bez kodu projektu): zależności przypięte w Dockerfile po wersji; instalacja
# z lockfile projektu wymagałaby kontekstu repo (`docker build -f docker/test.Dockerfile .` + .dockerignore).
# Działa na Linux/macOS i w Git Bash (ścieżka Windows przez pwd -W, bez konwersji MSYS).
set -e
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) ROOT="$(pwd -W)" ;;
esac
# Nazwa obrazu Dockera musi być małymi literami.
IMAGE="$(printf '%s' 'AgentPulse' | tr '[:upper:]' '[:lower:]')-test:local"
NET="--network none"; [ "${TEST_NETWORK:-0}" = 1 ] && NET=""
docker build -q -t "${IMAGE}" -f docker/test.Dockerfile docker >/dev/null
MSYS_NO_PATHCONV=1 docker run --rm ${NET} -v "${ROOT}:/work" -w /work "${IMAGE}" "$@"
