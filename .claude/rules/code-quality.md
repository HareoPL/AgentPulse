---
description: Jakość kodu AgentPulse — odpowiedzialność, nazewnictwo, higiena, komentarze
metadata:
  version: "1.2.0"
  last-reviewed: "2026-12-04"
---

# Jakość kodu

Ładowana zawsze; reguły komponentów mogą ją uzupełniać, nie znosić.

- **Jedna odpowiedzialność** funkcji, klasy, modułu. Progi normy `02_Areas/Code_Quality/` (`QUALITY_GATE` w `gates.conf`):
  funkcja > 50 linii — sygnał podziału, > 100 — blokada; wyjątek tylko stopką `Wyjątek-jakości:` z pozycją na liście startowej.
- DRY przy trzecim użyciu; KISS/YAGNI — nic „na przyszłość” bez ticketu; jawne zamiast sprytnego; magiczne liczby →
  nazwane stałe (jednostki, skale, pola dzielone — w `contracts/`).
- Nazwy mówią o intencji, booleany `is_*`/`has_*`/`can_*`/`should_*`; jeden termin na pojęcie; język identyfikatorów z profilu.
- Zero zakomentowanego kodu — historia jest w gicie.
- Dług wyłącznie jako `TODO(AGP-NNN): <czynność>` (bramka pre-commit); `FIXME`/`HACK`/`XXX` zakazane.
- Zero pustych `except`/`catch` — co najmniej log z kontekstem. Zasoby zamykane także na ścieżce wyjątku (`with`/RAII).
- Wyciszenia ostrzeżeń: najmniejszy zakres, identyfikator reguły, przyczyna w tej samej linii.
- Komentarz tłumaczy trwałą przyczynę albo kontrakt (niezmiennik, tryb awarii, obejście z numerem błędu), nigdy widoczne
  „co”; bez odwołań do planów (`FORBID odwolania-do-planow`). Zastany komentarz to hipoteza: sprawdź z kodem i testem,
  potem `KEEP` / `REWRITE` / `DELETE` / `MOVE`. Kod generowany i źródła dostawcy zmieniamy w generatorze, nie ręcznie.
- README w każdym katalogu najwyższego poziomu: cel, budowa i testy, kluczowe decyzje (D-NN).
