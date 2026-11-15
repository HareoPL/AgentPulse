---
description: Reguły pisania testów AgentPulse — jeden plik na moduł, wyrocznie niezależne, zero pominięć, kontrola mutacyjna, tryby, dowody testów zewnętrznych
paths:
  - "tests/**"
  
metadata:
  version: "1.1.0"
  last-reviewed: 2026-11-15
---

# Testy — reguły

1. **Jeden plik testowy na moduł produkcyjny w danej warstwie**, nazwa mechaniczna (`test_<modul>.py`,
   `<modul>_test.c`, `<Klasa>Test.java`, `<modul>.test.ts`). Zakaz plików testujących wycinek modułu.
2. **Zmiana logiki = zmiana testu w tym samym commicie.** Każda nowa funkcja ma test na właściwej warstwie.
3. **Wyrocznia niezależna od testowanego kodu**: wartości kontrolne ze standardu/specyfikacji, implementacja
   referencyjna (np. biblioteka standardowa), drugi koniec kanału (enkoder jednej strony ↔ dekoder drugiej).
   Test porównujący wynik kodu z nim samym nic nie dowodzi.
4. **Kontrola mutacyjna dla każdego nowego zestawu**: celowo zepsuj badaną własność i pokaż, że padają dokładnie
   te testy, które mają. Wynik w komunikacie commita lub README zestawu. (Lekcja z praktyki: pierwszy zestaw
   testów dekodera przechodził na wadliwym dekoderze — dopiero mutacja to ujawniła.)
5. **Zero pominięć**: `skip`/`xfail`/`@Disabled`/`.skip(` wyłącznie z tokenem `AGP-NNN` w tej linii
   (bramka pre-commit). Test dokumentujący znany defekt nazywamy jawnie i wiążemy z ticketem.
6. **Zero bramek doradczych.** Każda bramka blokuje. Niestabilny test = naprawa niestabilności, nie degradacja
   bramki. Czerwony test zatrzymuje pracę. Jedyny wyjątek: tryb `warn` bramki jakości kodu (`QUALITY_GATE` w
   `gates.conf`) wyłącznie na czas wdrożenia listy startowej — potem `block`.
7. **Test ujawnia błąd produktu → naprawiamy produkt**, nie osłabiamy testu pod błędne zachowanie.
8. **Progi pokrycia są zapadką**: tylko w górę; obniżenie wyłącznie decyzją właściciela (D-NN).
9. **Determinizm**: zegar, system plików, sieć i losowość w testach `pr-safe` są wirtualne lub wstrzykiwane;
   brak `sleep` jako synchronizacji (bramka `FORBID sleep-w-testach` na katalogach `pr-safe`; skrypty `live-*`
   czekające na sprzęt są poza zakresem), brak magicznych czasów — limity czasowe z jednego nazwanego źródła
   na warstwę; brak zależności od maszyny, strefy czasowej i kolejności testów.
10. **Dane testowe z realnych źródeł**: wektory generowane z prawdziwego enkodera/specyfikacji (skrypt w repo),
    nie ręcznie składane bajty. Dane osobowe i identyfikatory produkcyjne — wyłącznie fikcyjne, jawnie oznaczone.
11. **Atrapy platformy** (shim/stub) dopasowują środowisko do kodu — kodu produkcyjnego nie zmieniamy „pod test”
    bez własnego testu i podbicia wersji. Konstrukcje, które przechodzą na hoście, a zawodzą na platformie
    docelowej, blokuje statyczna bramka `FORBID` w `scripts/hooks/gates.conf`.
12. **Tryby**: `pr-safe` (bez sprzętu i sieci), `live-*` (markery, lista zmiennych środowiskowych, jedna komenda
    na tryb). Wynik `pr-safe` nie jest przedstawiany jako `live-*`.
13. **Dowód testu zewnętrznego** (`tests/external/`) = surowy eksport (JSON/log) + skrypt powtórzenia + SHA-256
    + wersje/commity wszystkich komponentów biorących udział. Raport oddziela realizację od dowodu i oznacza
    metodę: `[TEST]`, `[ŚRODOWISKO]`, `[KOD]`, `[OTWARTE]`.
14. Testy kontraktowe (`tests/contract`) są bramką pre-commit: rozjazd kodu z kontraktem = czerwono, chyba że
    wpis w `deviations` z ticketem.
