---
name: agentpulse-manual-qa
description: >-
  Zastępcza weryfikacja QA karty <TICKET>-qa w AgentPulse (np. limit konta).
  Aktywuj gdy: Właściciel prosi o ręczny audyt QA, zapis werdyktu PASS/FAIL i zamknięcie karty
  <TICKET>-qa. NIE aktywuj gdy: implementujesz kod, planujesz płoty ani przy odbiorze właściciela.
metadata:
  version: "1.0.0"
  last-reviewed: "2026-12-06"
  source: "Second Brain (potok QA AgentPulse, D-09, D-15, D-16)"
---
# Zastępcza weryfikacja QA (`agentpulse-manual-qa`)

Runbook (`claude`/`agy`) zastępujący recenzenta karty `<TICKET>-qa`.

## Zasady bezwzględne
- W kontenerze tylko `docker exec -u agent agentpulse-appliance ...` (reguła 18).
- Tylko do odczytu: bez edycji worktree i bez uruchamiania testów.
- Zakaz edycji `docs/plans/backlog.md` i `## Odbiór (po zmianie, pisze człowiek)` (reguła 8).
- Zakaz stopek współautora (`Co-Authored-By`/narzędzi) i ręcznego pisania do workera.

## Krok 1 — Zrzut stanu (1 polecenie)
Zbierz `qa_dispatch.json` (`nonce`, `reviewed_head`, `state`, `pane_id`), karty Herdr i worktree:

```bash
docker exec -i -u agent -w /workspace/AgentPulse agentpulse-appliance python3 - <<'PY'
import json, subprocess; from pathlib import Path; from src.herdr_client import HerdrClient
wt = Path("/workspace/.worktrees/<REPO>-<TICKET>")
print("DISP:", json.loads(Path("/workspace/.apcfg/qa_dispatch.json").read_text()).get("<REPO>::<TICKET>"))
s = HerdrClient().get_snapshot() or {}
print("TABS:", [(t["tab_id"], t.get("label")) for t in s.get("tabs", [])])
print("PANES:", [(p["pane_id"], p.get("tab_id")) for p in s.get("panes", [])])
for c in (["status","--porcelain"],["rev-parse","HEAD"],["rev-parse","--abbrev-ref","HEAD"],["diff","--name-only","main...HEAD"]):
    print(c[0], subprocess.check_output(["git","-C",str(wt),*c], text=True).strip())
PY
```

Read: `.agentpulse/prompts/<TICKET>-qa.md` (diff > 40 000 zn. ⇒ doczytaj obcięte pliki) i profil z `> **Rola:**`.

## Krok 2 — Audyt 4 kryteriów (D-09)
Oceń (`P0`/`P1` ⇒ `FAIL`):
1. **Płot:** diff w `## Dozwolone ścieżki`, czyste worktree, `HEAD == reviewed_head`, nietknięte `## Odbiór` i `backlog.md`, zgodność z `## Decyzje, których asystent nie podejmuje`.
2. **Wyrocznia:** stopka `Wyrocznia:` + testy w diffie.
3. **Mutacja:** stopka `Mutacja:` + pokrycie mutacji.
4. **Standard architektoniczny:** limit 400 linii, warstwy `kb_layer_packages.md`, bez surowych `print`, atomowy zapis, bez wycieków D-12.

Wynik: `Poza zakresem — do skrzynki:`, `Werdykt: ...`, ostatnia linia `WERDYKT-<nonce>: PASS|FAIL`.

## Krok 3 — Utrwalenie werdyktu i zamknięcie karty `<TICKET>-qa`
Zapisz commit (czyste worktree, `HEAD == reviewed_head`) i zamknij kartę (`close_tab(tab_id)` dla 1 panelu, inaczej `close_pane(pane_id)`):

```bash
docker exec -i -u agent -w /workspace/AgentPulse agentpulse-appliance python3 - <<'PY'
import subprocess; from pathlib import Path
from src.domain.qa_head import with_reviewed_head
from src.domain.qa_report import build_verdict_commit_message
from src.herdr_client import HerdrClient
from src.qa_handoff import HerdrTabPort, default_git_commit
wt, t, role, v, head, pane = Path("/workspace/.worktrees/<REPO>-<TICKET>"), "<TICKET>", "<ROLA>", "PASS", "<HEAD>", "<PANE_ID>"
report = "<raport z kroku 2 z WERDYKT-<nonce>: PASS|FAIL>"
g = lambda *a: subprocess.check_output(["git","-C",str(wt),*a], text=True).strip()
assert not g("status","--porcelain") and g("rev-parse","HEAD") == head
print("COMMIT:", default_git_commit(wt, with_reviewed_head(build_verdict_commit_message(t, v, role, report), head)))
tabs = HerdrTabPort(HerdrClient())
panes = [p for p in (tabs.snapshot() or {}).get("panes", []) if isinstance(p, dict)]
mine = next((p for p in panes if str(p.get("pane_id")) == pane), None)
if mine:
    tid = str(mine["tab_id"])
    print("CLOSED:", tabs.close_tab(tid) if sum(str(p.get("tab_id")) == tid for p in panes) == 1 else tabs.close_pane(pane))
PY
```

Reakcja demona:
- **PASS:** `READY_FOR_REVIEW`, czyszczenie `qa_dispatch.json`.
- **FAIL (r. 1):** `QA_FAILED`/`awaiting_fix` — `QASupervisor` tworzy `.agentpulse/prompts/<TICKET>-fix-r1.md` i zleca poprawkę na `<TICKET>` (bez pisania ręcznie).
- **FAIL (r. ≥ 2):** `escalated` — wymaga Właściciela.

## Krok 4 — Weryfikacja demona
Po 5–15 s: `docker exec -u agent agentpulse-appliance sh -c 'cat /workspace/.apcfg/qa_dispatch.json && /workspace/AgentPulse/scripts/ap-read overview'`
Oczekiwany stan: `DO ODBIORU` (`PASS`) albo `awaiting_fix`/`escalated` (`FAIL`).
