"""Walidator paczek Agent Skills (``validate_skill.py``, standard 1.9.2, SB-065).

Moduły: ``model`` (ustalenia i węzły frontmattera), ``frontmatter`` (podzbiór YAML bez zależności), ``package``
(katalog skilla albo archiwum ``.zip`` czytane w pamięci), ``spec_checks`` (specyfikacja agentskills.io i budżety),
``content_checks`` (Unicode, sekrety, ścieżki osobowe, placeholdery, tryb publiczny), ``link_checks`` (linki
względne), ``script_checks`` (audyt ``scripts/``), ``ssot`` (skrót pliku źródłowego) i ``cli`` (wiersz poleceń).
Wyłącznie biblioteka standardowa Pythona 3.9+; badany katalog nie musi być repozytorium gita.
"""
