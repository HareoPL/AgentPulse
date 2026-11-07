#!/usr/bin/env bash
# Odbiór autora w opisie PR — sekcja, której asystent NIE pisze (standard 1.8).
#   bash scripts/hooks/check-pr-body.sh <plik z treścią opisu PR>
# CI (gates.yml) zapisuje ${{ github.event.pull_request.body }} do pliku i woła ten skrypt.
# Sprawdza tylko to, co da się sprawdzić: sekcja „## Odbiór autora” istnieje, ma ≥ 4 niepuste linie treści,
# nie zawiera placeholderów szablonu ani fraz-wypełniaczy. Autorstwa hook nie odróżni — pilnuje recenzent,
# który pyta autora o jego własne „co by tę zmianę obaliło”.
set -uo pipefail
BODY_FILE="${1:?użycie: check-pr-body.sh <plik>}"
[ -f "${BODY_FILE}" ] || { echo "✗ brak pliku z opisem PR" >&2; exit 2; }
SECTION="$(awk '/^## Odbiór autora/{f=1; next} /^## /{f=0} f' "${BODY_FILE}" | grep -vE '^\s*$|^\s*<!--|-->\s*$')"
[ -n "${SECTION}" ] || { echo "✗ Opis PR bez sekcji „## Odbiór autora” albo sekcja pusta — pięć linijek człowieka: co zmieniono, co zmierzono, czego nie uruchomiono, co by tę zmianę obaliło." >&2; exit 1; }
N="$(printf '%s\n' "${SECTION}" | wc -l | tr -d ' ')"
[ "${N}" -ge 4 ] || { echo "✗ Sekcja „Odbiór autora” ma ${N} linii — potrzebne co najmniej 4 (zmieniono / zmierzono / nie uruchomiono / co obali)." >&2; exit 1; }
if printf '%s\n' "${SECTION}" | grep -qiE 'wypełnij|todo|tbd|n/a|jak wyżej|patrz commit|zgodnie z komunikatem'; then
  echo "✗ Sekcja „Odbiór autora” zawiera wypełniacz zamiast treści (wypełnij/TODO/jak wyżej/patrz commit)." >&2; exit 1
fi
for k in 'zmien' 'zmierz|pomiar|uruchom|test' 'nie uruchom|nie zmierz|nie sprawdz|pominię' 'obali|obalił|zaprzecz|błędn'; do
  printf '%s\n' "${SECTION}" | grep -qiE "${k}" || { echo "✗ W sekcji „Odbiór autora” brakuje odpowiedzi na: /${k}/ (co zmieniono, co zmierzono, czego nie uruchomiono, co by zmianę obaliło)." >&2; exit 1; }
done
echo "✓ Odbiór autora: ${N} linii, cztery odpowiedzi obecne"
