"""Źródło strony `web/<plik>.html` razem z lokalnymi plikami CSS i JS (AGP-096).

Po podziale `web/terminal.html` (AGP-096) kod strony leży w plikach `terminal_*.css` i `terminal_*.js`
ładowanych tagami `<link rel="stylesheet">` i `<script src>`. Testy statyczne i kontraktowe sprawdzają
tekst całej strony, także asercjami negatywnymi (`"btnRestart" not in …`) — czytając sam HTML
przeszłyby na pusto. Ten moduł składa źródło strony z HTML i lokalnych plików w kolejności dokumentu.

AGP-117: `web/app.js` podzielony na `app.js` i moduły `app_*.js` ładowane z `index.html`. Konsument kontraktu
`pulse-api` i asercje o kodzie dashboardu dotyczą grupy skryptów `app`, nie całej strony — negatywne asercje
(`"STATUS_LABELS" not in …`) obaliłby fałszywie dołączony `qa_pipeline.js`. Grupę składa `script_group_source`.

AGP-118: `web/styles.css` podzielony na `styles.css` i arkusze `styles_*.css` wspólne dla `index.html`
i `terminal.html`. `DEFAULT_EXCLUDE` z wzorcami `fnmatch` wyklucza wspólną grupę z `local_assets` i `page_source`,
a grupę arkuszy lub skryptów składa `asset_group_source` (do której deleguje `script_group_source`).
"""
from __future__ import annotations

from fnmatch import fnmatch
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
VENDOR_PREFIX = "vendor/"
DEFAULT_EXCLUDE: tuple[str, ...] = ("styles.css", "styles_*.css")


class _AssetCollector(HTMLParser):
    """Zbiera adresy `<link rel="stylesheet" href>` i `<script src>` w kolejności dokumentu."""

    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "link" and values.get("rel", "").lower() == "stylesheet" and values.get("href"):
            self.refs.append(values["href"])
        elif tag == "script" and values.get("src"):
            self.refs.append(values["src"])


def _is_local(ref: str) -> bool:
    return "://" not in ref and not ref.startswith("//") and not ref.startswith(VENDOR_PREFIX)


def local_assets(html_name: str, exclude: tuple[str, ...] = DEFAULT_EXCLUDE) -> list[str]:
    """Lokalne pliki strony `web/<html_name>` w kolejności dokumentu, bez `vendor/`, adresów zewnętrznych i `exclude` (wzorce `fnmatch`)."""
    collector = _AssetCollector()
    collector.feed((WEB / html_name).read_text(encoding="utf-8"))
    collector.close()
    return [ref for ref in collector.refs if _is_local(ref) and not any(fnmatch(ref, pat) for pat in exclude)]


def page_source(html_name: str, exclude: tuple[str, ...] = DEFAULT_EXCLUDE) -> str:
    """Tekst HTML strony `web/<html_name>` i jej lokalnych plików (`local_assets`) złączony znakiem `\\n`."""
    parts = [(WEB / html_name).read_text(encoding="utf-8")]
    parts.extend((WEB / ref).read_text(encoding="utf-8") for ref in local_assets(html_name, exclude))
    return "\n".join(parts)


def asset_group_source(html_name: str, group: str, suffix: str) -> str:
    """Tekst plików `<group><suffix>` i `<group>_*<suffix>` z `local_assets(html_name, exclude=())` w kolejności dokumentu, złączony `\\n`."""
    members = [
        ref
        for ref in local_assets(html_name, exclude=())
        if ref == f"{group}{suffix}" or fnmatch(ref, f"{group}_*{suffix}")
    ]
    return "\n".join((WEB / ref).read_text(encoding="utf-8") for ref in members)


def script_group_source(html_name: str, group: str) -> str:
    """Tekst skryptu `<group>.js` i plików `<group>_*.js` z `local_assets(html_name)` w kolejności dokumentu, złączony `\\n`."""
    return asset_group_source(html_name, group, ".js")
