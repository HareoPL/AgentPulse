"""Wczytanie paczki skilla do pamięci: katalog na dysku albo archiwum ``.zip`` bez rozpakowania na dysk.

Archiwum: każdy ``ZipInfo`` jest sprawdzany przed odczytem (Zip Slip: ``..``, wiodący ``/``, litera dysku, ``\\``,
dowiązanie symboliczne; łączny rozmiar po dekompresji ponad 5 MiB; jeden katalog główny ``<nazwa>/``; binaria tylko
w ``assets/``). Wpis odrzucony nie jest czytany. Katalog: dowiązania symboliczne nie są śledzone ani czytane.
"""

from __future__ import annotations

import os
import re
import stat
import zipfile
from typing import List, Optional, Tuple

from .model import SkillPackage, block, decode_text

MAX_UNPACKED = 5 * 1024 * 1024
DRIVE_RE = re.compile(r"^[A-Za-z]:")
ASSETS_PREFIX = "assets/"


def load_directory(path: str) -> SkillPackage:
    root = os.path.abspath(path)
    package = SkillPackage(name=os.path.basename(root.rstrip(os.sep)), label=path.rstrip("/\\") or path)
    for current, dirs, files in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(current, root).replace(os.sep, "/")
        prefix = "" if rel_dir == "." else rel_dir + "/"
        for name in sorted(dirs + files):
            _add_entry(package, os.path.join(current, name), prefix + name)
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(current, d))]
    return package


def _add_entry(package: SkillPackage, full: str, rel: str) -> None:
    if os.path.islink(full):
        package.symlinks.append(rel)
        package.findings.append(block(rel, "dowiązanie symboliczne w paczce skilla (niedozwolone)"))
    elif os.path.isfile(full):
        with open(full, "rb") as handle:
            package.files[rel] = handle.read()


def entry_problem(info: zipfile.ZipInfo) -> Optional[str]:
    """Powód odrzucenia wpisu archiwum przed odczytem albo ``None`` dla wpisu bezpiecznego."""
    name = info.filename
    if "\\" in name:
        return "znak '\\' w nazwie wpisu"
    if name.startswith("/"):
        return "wiodący '/' w nazwie wpisu (ścieżka bezwzględna)"
    if DRIVE_RE.match(name):
        return "litera dysku w nazwie wpisu"
    if ".." in name.split("/"):
        return "segment '..' w nazwie wpisu (Zip Slip)"
    if stat.S_ISLNK(info.external_attr >> 16):
        return "wpis jest dowiązaniem symbolicznym"
    return None


def _top_level(names: List[str]) -> Tuple[Optional[str], List[str]]:
    """Nazwa jedynego katalogu głównego i lista wpisów leżących poza nim."""
    roots = sorted({name.split("/", 1)[0] for name in names})
    if len(roots) != 1:
        return None, names
    root = roots[0]
    return root, [name for name in names if not name.startswith(root + "/")]


def load_zip(path: str) -> SkillPackage:
    package = SkillPackage(name="", label=path, from_zip=True)
    with zipfile.ZipFile(path) as archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        _screen_entries(package, infos)
        if package.findings:
            return package
        root, outside = _top_level([info.filename for info in infos])
        if root is None or outside:
            package.findings.append(block(".", "archiwum musi mieć jeden katalog główny <nazwa>/ z plikiem SKILL.md"))
            return package
        package.name = root
        for info in infos:
            _read_entry(package, archive, info, root)
    return package


def _screen_entries(package: SkillPackage, infos: List[zipfile.ZipInfo]) -> None:
    total = 0
    for info in infos:
        problem = entry_problem(info)
        if problem:
            package.findings.append(block(info.filename, f"wpis archiwum odrzucony: {problem}"))
        total += info.file_size
    if total > MAX_UNPACKED:
        package.findings.append(block(".", f"łączny rozmiar po dekompresji {total} B > {MAX_UNPACKED} B (5 MiB)"))


def _read_entry(package: SkillPackage, archive: zipfile.ZipFile, info: zipfile.ZipInfo, root: str) -> None:
    rel = info.filename[len(root) + 1:]
    with archive.open(info) as handle:
        data = handle.read(info.file_size + 1)
    if len(data) != info.file_size:
        package.findings.append(block(rel, "rozmiar po dekompresji różny od deklarowanego w archiwum"))
        return
    if decode_text(data) is None and not rel.startswith(ASSETS_PREFIX):
        package.findings.append(block(rel, "plik binarny poza assets/ w archiwum skilla"))
        return
    package.files[rel] = data


def load_package(path: str) -> SkillPackage:
    """Paczka z katalogu albo z archiwum ``.zip`` (wywołujący sprawdza wcześniej istnienie ścieżki)."""
    if os.path.isdir(path):
        return load_directory(path)
    try:
        return load_zip(path)
    except (zipfile.BadZipFile, OSError) as exc:
        package = SkillPackage(name="", label=path, from_zip=True)
        package.findings.append(block(".", f"nieczytelne archiwum .zip: {exc}"))
        return package
