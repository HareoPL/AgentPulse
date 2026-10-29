# Buduje obraz testowy i uruchamia w nim testy (repozytorium montowane w /work) — odpowiednik run-tests.sh.
#   .\docker\run-tests.ps1                      # komplet pr-safe
#   .\docker\run-tests.ps1 <polecenie> [arg…]   # dowolne polecenie w kontenerze
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Image = ('AgentPulse'.ToLowerInvariant()) + '-test:local'  # nazwa obrazu Dockera małymi literami
docker build -q -t $Image -f (Join-Path $Root 'docker/test.Dockerfile') (Join-Path $Root 'docker') | Out-Null
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
# pr-safe = bez sieci naprawdę (--network none); TEST_NETWORK=1 tylko dla trybów live-*.
$Net = @('--network', 'none'); if ($env:TEST_NETWORK -eq '1') { $Net = @() }
docker run --rm @Net -v "${Root}:/work" -w /work $Image @args
exit $LASTEXITCODE
