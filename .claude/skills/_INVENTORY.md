# Inwentarz skilli Second Brain

Każdy katalog `.claude/skills/<nazwa>/SKILL.md` ma tu wiersz i odwrotnie — sprawdza `selftest.sh`.

| Skill | Cel |
|---|---|
| `firmware-review` | wiedza do przeglądu firmware: checklista P0–P3 (volatile, sekcje krytyczne, ISR, RTOS, DMA/cache, stos, sterta, UB) |
| `review-firmware` | `/review-firmware [ścieżki \| --diff]` — uruchamia przegląd w subagencie `firmware-reviewer` (`context: fork`) |
| `stm32cube-cli` | Obsługa STM32CubeCLI (`cube`, `cube bundle`, `cube cmake`, `cube mx` dla `.ioc2`) oraz STM32CubeMX CLI (`-q -s` dla `.ioc`) |
| `three-layers-planning` | planowanie w 3 warstwach (DLACZEGO -> CO -> JAK) generujące profil, kontrakty i płoty zadań |
