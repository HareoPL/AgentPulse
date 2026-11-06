"""Bezpieczne operacje wejścia/wyjścia (Atomic File I/O) oraz semantyczne scalanie Markdown.

Wzorzec zapisu atomowego przez plik tymczasowy (.tmp) oraz os.replace zapobiega
uszkodzeniu stanu (ang. bricking / file corruption) w razie awarii, braku prądu
lub nagłego przerwania procesu w środowiskach Windows i POSIX.
Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md).
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.io_utils")


def atomic_write_text(
    path: Path | str,
    content: str,
    encoding: str = "utf-8",
) -> None:
    """Atomowo zapisuje tekst do pliku przy użyciu pliku tymczasowego (.tmp) i os.replace.

    Wymusza fizyczny zrzut bufora na dysk (os.fsync) przed atomową zamianą.
    """
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(f"{target.name}.tmp")

    try:
        with open(temp_path, "w", encoding=encoding) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, target)
    except Exception as e:
        logger.error("Błąd atomowego zapisu pliku %s: %s", target, e)
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_json(
    path: Path | str,
    data: Any,
    indent: int = 2,
    ensure_ascii: bool = False,
    encoding: str = "utf-8",
) -> None:
    """Atomowo serializuje i zapisuje strukturę danych do pliku JSON."""
    content = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii) + "\n"
    atomic_write_text(path, content, encoding=encoding)


def atomic_read_json(path: Path | str, default: Any = None) -> Any:
    """Bezpiecznie odczytuje i parsuje plik JSON, zwracając default w przypadku braku pliku lub błędu."""
    target = Path(path).resolve()
    if not target.is_file():
        return default
    try:
        content = target.read_text(encoding="utf-8")
        return json.loads(content)
    except Exception as e:
        logger.warning("Błąd odczytu pliku JSON %s: %s", target, e)
        return default


def parse_changelog(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Parsuje zawartość pliku CHANGELOG.md na preambułę oraz listę sekcji wersji i wpisów."""
    lines = text.splitlines()
    preamble_lines: list[str] = []
    versions: list[dict[str, Any]] = []
    current_version: dict[str, Any] | None = None
    current_category: dict[str, Any] | None = None
    current_entry_lines: list[str] = []

    def flush_entry() -> None:
        nonlocal current_entry_lines
        if current_entry_lines and current_category is not None:
            entry_text = "\n".join(current_entry_lines).strip()
            if entry_text:
                current_category["entries"].append(entry_text)
            current_entry_lines = []

    def flush_category() -> None:
        nonlocal current_category
        flush_entry()
        if current_category is not None and current_version is not None:
            current_version["categories"].append(current_category)
            current_category = None

    def flush_version() -> None:
        nonlocal current_version
        flush_category()
        if current_version is not None:
            versions.append(current_version)
            current_version = None

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("## "):
            break
        preamble_lines.append(line)
        idx += 1

    while idx < len(lines):
        line = lines[idx]
        if line.startswith("## "):
            flush_version()
            header = line.strip()
            m = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", header)
            v_key = m.group(1) if m else header
            current_version = {"header": header, "version_key": v_key, "intro": [], "categories": []}
            idx += 1
            continue

        if line.startswith("### "):
            flush_category()
            cat_name = line[4:].strip()
            current_category = {"name": cat_name, "header": line.strip(), "entries": []}
            idx += 1
            continue

        if line.startswith("- "):
            flush_entry()
            current_entry_lines.append(line)
            idx += 1
            continue

        if current_entry_lines:
            current_entry_lines.append(line)
            idx += 1
            continue

        if current_version is not None and current_category is None:
            if line.strip():
                current_version["intro"].append(line)
            idx += 1
            continue
        idx += 1

    flush_version()
    return "\n".join(preamble_lines).rstrip(), versions


def render_changelog(preamble: str, versions: list[dict[str, Any]]) -> str:
    """Formatuje strukturę changeloga do tekstu Markdown z zachowaniem dokładnie 1 newline na EOF."""
    blocks: list[str] = []
    if preamble.strip():
        blocks.append(preamble.strip())

    for ver in versions:
        v_lines: list[str] = [ver["header"]]
        if ver.get("intro"):
            v_lines.append("\n".join(ver["intro"]).strip())

        for cat in ver.get("categories", []):
            c_header = cat.get("header") or f"### {cat['name']}"
            cat_block: list[str] = [c_header]
            for entry in cat.get("entries", []):
                cat_block.append(entry.strip())
            v_lines.append("\n".join(cat_block))

        blocks.append("\n\n".join(v_lines))

    return "\n\n".join(blocks).rstrip() + "\n"


def merge_changelog_contents(base_text: str, task_text: str) -> str:
    """Deterministycznie i semantycznie łączy dwa pliki CHANGELOG.md bez utraty wpisów (AGP-017)."""
    base_preamble, base_versions = parse_changelog(base_text)
    task_preamble, task_versions = parse_changelog(task_text)
    preamble = base_preamble or task_preamble

    base_v_map = {v["version_key"]: v for v in base_versions}
    task_v_map = {v["version_key"]: v for v in task_versions}

    all_keys: list[str] = []
    for v in task_versions:
        if v["version_key"] not in all_keys:
            all_keys.append(v["version_key"])
    for v in base_versions:
        if v["version_key"] not in all_keys:
            all_keys.append(v["version_key"])

    if all(re.match(r"^\d+(\.\d+)*$", k) for k in all_keys):
        all_keys.sort(key=lambda k: tuple(int(p) for p in re.findall(r"\d+", k)), reverse=True)

    standard_cat_order = ["Dodano", "Zmieniono", "Naprawiono", "Usunięto"]
    merged_versions: list[dict[str, Any]] = []

    for k in all_keys:
        b_ver = base_v_map.get(k)
        t_ver = task_v_map.get(k)
        if b_ver and not t_ver:
            merged_versions.append(b_ver)
            continue
        if t_ver and not b_ver:
            merged_versions.append(t_ver)
            continue
        assert b_ver is not None and t_ver is not None

        header = b_ver["header"] if b_ver["header"] == t_ver["header"] else t_ver["header"]
        merged_intro = b_ver.get("intro", []) or t_ver.get("intro", [])

        b_cats = {c["name"]: c for c in b_ver["categories"]}
        t_cats = {c["name"]: c for c in t_ver["categories"]}

        all_cat_names: list[str] = [name for name in standard_cat_order if name in b_cats or name in t_cats]
        for name in list(b_cats.keys()) + list(t_cats.keys()):
            if name not in all_cat_names:
                all_cat_names.append(name)

        merged_categories: list[dict[str, Any]] = []
        for cat_name in all_cat_names:
            b_c = b_cats.get(cat_name)
            t_c = t_cats.get(cat_name)
            header_cat = (b_c or t_c).get("header", f"### {cat_name}")

            entries: list[str] = []
            seen: set[str] = set()
            candidate_entries = (b_c.get("entries", []) if b_c else []) + (t_c.get("entries", []) if t_c else [])

            for ent in candidate_entries:
                normalized = ent.strip()
                if normalized not in seen:
                    seen.add(normalized)
                    entries.append(ent)

            if entries:
                merged_categories.append({"name": cat_name, "header": header_cat, "entries": entries})

        merged_versions.append({"header": header, "version_key": k, "intro": merged_intro, "categories": merged_categories})

    return render_changelog(preamble, merged_versions)


def resolve_apcfg_path(repo_root: Path | None, filename: str) -> Path:
    """Rozwiązuje ścieżkę pliku konfiguracyjnego/stanu w ukrytym katalogu .apcfg (lub repo_root w testach)."""
    root = (repo_root or Path.cwd()).resolve()
    apcfg_dir = root / ".apcfg"
    use_apcfg = (
        apcfg_dir.is_dir()
        or str(root).replace("\\", "/") == "/workspace"
        or ("PYTEST_CURRENT_TEST" not in os.environ and not (root / "src" / "server.py").is_file())
    )
    if use_apcfg:
        try:
            apcfg_dir.mkdir(parents=True, exist_ok=True)
            legacy_file = root / filename
            target_file = apcfg_dir / filename
            if legacy_file.is_file() and not target_file.is_file():
                legacy_file.replace(target_file)
            elif legacy_file.is_file() and target_file.is_file():
                legacy_file.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm"):
                leg_s = root / f"{filename}{suffix}"
                tgt_s = apcfg_dir / f"{filename}{suffix}"
                if leg_s.is_file() and not tgt_s.is_file():
                    leg_s.replace(tgt_s)
                elif leg_s.is_file():
                    leg_s.unlink(missing_ok=True)
            stray_tmux = root / "tmux"
            if stray_tmux.is_file():
                stray_tmux.unlink(missing_ok=True)
        except Exception as e:
            logger.debug("Błąd migracji do .apcfg (%s): %s", filename, e)
        return apcfg_dir / filename
    return root / filename
