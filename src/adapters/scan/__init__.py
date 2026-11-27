"""Podpakiet warstwy adapterów I/O dla odczytów gita i plików skanera (AGP-174).

Moduły podpakietu (`git_reads`, `files`) nie importują warstw `src.domain.*` ani `src.api.*`,
a wszystkie odczyty Git przechodzą przez `run_git_read` w `git_reads.py`.
"""
