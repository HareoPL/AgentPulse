---
name: bsp-driver-rules
description: >-
  Zasady pisania warstwy BSP (Board Support Package) i sterowników niskopoziomowych C/C++.
  Aktywuj przy pracy w katalogach bsp/, drivers/, hal/.
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-24
  triggers: bsp, driver, hal, gpio, uart, spi, i2c, can, dma
  role: specialist
  scope: implementation
---
# Zasady Warstwy BSP i Sterowników

1. **Izolacja od logiki biznesowej:** Warstwa BSP nie zna pojęć domenowych aplikacji. Udostępnia wyłącznie czyste interfejsy sprzętowe zgodne z nagłówkami i kontraktami w `contracts/`.
2. **Nieblokujące I/O i limity czasu:** Żadna funkcja BSP nie może wisieć w nieskończonej pętli `while (1)` oczekując na flagę sprzętową. Każde oczekiwanie posiada jawny timeout i zwraca kod błędu.
3. **Atrapy (Stubs/Shims) na hosta:** Każdy moduł BSP musi dać się skompilować w teście jednostkowym na hoście (`pr-safe`, np. Unity + FFF) poprzez warstwę atrap rejestrów/HAL bez modyfikowania kodu produkcyjnego pod test.
