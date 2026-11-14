# Inwentarz skilli Second Brain

Każdy katalog `.claude/skills/<nazwa>/SKILL.md` ma tu wiersz i odwrotnie — sprawdza `selftest.sh`.

| Skill | Cel |
|---|---|
| `firmware-review` | wiedza do przeglądu firmware: checklista P0–P3 (volatile, sekcje krytyczne, ISR, RTOS, DMA/cache, stos, sterta, UB) |
| `review-firmware` | `/review-firmware [ścieżki \| --diff]` — uruchamia przegląd w subagencie `firmware-reviewer` (`context: fork`) |
| `stm32cube-cli` | Obsługa STM32CubeCLI (`cube`, `cube bundle`, `cube cmake`, `cube mx` dla `.ioc2`) oraz STM32CubeMX CLI (`-q -s` dla `.ioc`) |
| `three-layers-planning` | planowanie w 3 warstwach (DLACZEGO -> CO -> JAK) generujące profil, kontrakty i płoty zadań |

<!-- SB-CANON-START -->
# Inwentarz skilli Second Brain

Każdy katalog `.claude/skills/<nazwa>/SKILL.md` ma tu wiersz i odwrotnie — sprawdza `selftest.sh`.

| Skill | Cel |
|---|---|
| `bsp-driver-rules` | Zasady pisania warstwy BSP i sterowników niskopoziomowych C/C++ (izolacja domenowa, nieblokujące I/O, atrapy na hosta) |
| `firmware-review` | wiedza do przeglądu firmware: checklista P0–P3 (volatile, sekcje krytyczne, ISR, RTOS, DMA/cache, stos, sterta, UB) |
| `hil-testing-rules` | Zasady budowy testów kontraktowych (pr-safe bez time.sleep) oraz testów sprzętowych HIL (live-bench, mutacja, wyrocznia) |
| `hw-pinout-rules` | Zasady projektowania schematów, PCB i kontraktu pinoutu (Pinout Gate, parzystość KiCad <-> BSP) |
| `kb-note-authoring` | Tworzenie i redagowanie notatek wiedzy AI-Ready (zasada 1 problem = 1 plik, 5 nagłówków H2, taksonomia, samowystarczalność sekcji) |
| `review-firmware` | `/review-firmware [ścieżki \| --diff]` — uruchamia przegląd w subagencie `firmware-reviewer` (`context: fork`) |
| `stm32cube-cli` | Obsługa STM32CubeCLI (`cube`, `cube bundle`, `cube cmake`, `cube mx` dla `.ioc2`) oraz STM32CubeMX CLI (`-q -s` dla `.ioc`) |
| `three-layers-planning` | planowanie w 3 warstwach (DLACZEGO -> CO -> JAK) generujące profil, kontrakty i płoty zadań |
<!-- SB-CANON-END -->
