---
name: three-layers-planning
description: >-
  Metodyka planowania projektu w 3 warstwach (DLACZEGO -> CO -> JAK) połączona ze Standardem Prowadzenia Projektu (wersja w standard-prowadzenia-projektu/VERSION).
  Używaj podczas rozmowy o nowym projekcie lub nowej funkcji w Second Brainie.
metadata:
  version: "1.0.3"
  last-reviewed: "2026-12-04"
  ssot: "00_System/Templates/Nowy_Projekt_3_Warstwy.md"
  ssot-sha256: "eea0b1389d284bef034996c1b6d96826934a43a719fd30e8a34d25e1bcf79b4b"
  source: Second Brain (metodyka 3 Warstw, Standard Prowadzenia Projektu)
  triggers: nowy projekt, zaplanuj, architektura, trzy warstwy, płot, kontrakt
  role: planner
  scope: planning
---
# Planowanie Metodą 3 Warstw (Second Brain -> Standard Prowadzenia Projektu, wersja w `standard-prowadzenia-projektu/VERSION`)

Gdy Właściciel rozpoczyna rozmowę o nowym projekcie lub zadaniu, prowadź wywiad według 3 warstw i zapisuj wyniki w `01_Projects/<NAZWA_PROJEKTU>/` oraz `work/<NAZWA_PROJEKTU>/`:

1. **Warstwa 1: DLACZEGO (Wizja, Cel, Ograniczenia):**
   - Ustal cel projektu, komponenty (firmware/backend/narzędzia/PCB), klucz ticketów (`<KLUCZ>`) oraz politykę AI.
   - Wygeneruj plik `work/<NAZWA_PROJEKTU>/PROJECT_PROFILE.md` (wypełniony wg szablonu ze `starter-kit/PROJECT_PROFILE.md`) oraz listę startowych decyzji `D-01..D-NN`.
2. **Warstwa 2: CO (Architektura i Kontrakty na granicach):**
   - Zidentyfikuj wszystkie granice między modułami (Pinout MCU, ramki CAN/UART, struktury telemetrii, API).
   - Przygotuj szkice plików `contracts/<nazwa>.json` oraz odpowiadających im schematów `.schema.json`.
3. **Warstwa 3: JAK (Atomowe Zadania i Płoty dla Agentów Wykonawczych):**
   - Rozbij pracę na małe kroki w `backlog.md` (`<KLUCZ>-001`, `<KLUCZ>-002`...).
   - Dla każdego zadania przygotuj projekt **Płotu zadania** (`docs/tasks/<KLUCZ>-NNN.md`), definiując dokładną listę `## Dozwolone ścieżki` (przypisaną do konkretnego agenta: HW, BSP, Core FW lub QA) oraz sprawdzalną `## Wyrocznia`.
4. **Wiedza wielokrotnego użytku (Baza Wiedzy AI-Ready):**
   - Jeśli w trakcie wywiadu lub dekompozycji zadań zostanie zidentyfikowany uniwersalny wzorzec, antywzorzec, pułapka sprzętowa lub reguła niezawodności, zarejestruj ją w Bazie Wiedzy zgodnie ze standardem `00_System/KB_Note_Standard.md` i szablonem `00_System/Templates/KB_Note.md` (skill `kb-note-authoring`).
   - Nowe szkice wiedzy umieszczaj w `work/kb_inbox/` ze statusem `draft`, a zweryfikowaną wiedzę domenową w `02_Areas/` z tagami z `00_System/kb_taxonomy.yaml`.
