"""Model danych walidatora: poziomy ustaleń, ustalenie, węzły frontmattera i paczka skilla."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Union

BLOCK = "BLOCK"
WARN = "WARN"

# Rodzaje skalarów frontmattera: tylko "str" jest napisem w sensie YAML 1.1 (cytowany, blokowy albo zwykły tekst).
KIND_STR = "str"
KIND_DATE = "date"
KIND_NUMBER = "number"
KIND_BOOL = "bool"
KIND_NULL = "null"
KIND_FLOW = "flow"


@dataclass(frozen=True)
class Finding:
    """Jedno ustalenie: poziom, miejsce (``plik`` albo ``plik:linia`` względem korzenia skilla) i opis."""

    level: str
    where: str
    message: str

    def render(self, label: str) -> str:
        return f"{self.level} {label}/{self.where}: {self.message}"


@dataclass(frozen=True)
class Scalar:
    """Skalar frontmattera z rodzajem nadanym tak, jak zinterpretowałby go parser YAML 1.1."""

    text: str
    kind: str = KIND_STR


Node = Union[Scalar, Dict[str, "Node"], List["Node"]]


@dataclass
class FrontMatter:
    """Wynik parsowania: pola najwyższego poziomu, numer pierwszej linii treści i błędy składni."""

    fields: Dict[str, Node] = field(default_factory=dict)
    body_line: int = 1
    errors: List[str] = field(default_factory=list)


@dataclass
class SkillPackage:
    """Zawartość paczki skilla w pamięci: ścieżki względne (``/``) do bajtów i lista dowiązań symbolicznych."""

    name: str
    label: str
    files: Dict[str, bytes] = field(default_factory=dict)
    symlinks: List[str] = field(default_factory=list)
    findings: List[Finding] = field(default_factory=list)
    from_zip: bool = False

    def text(self, rel: str) -> Optional[str]:
        """Treść pliku jako UTF-8 albo ``None`` dla pliku binarnego (bajt NUL lub niepoprawny UTF-8)."""
        data = self.files.get(rel)
        return None if data is None else decode_text(data)

    def text_files(self) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for rel in sorted(self.files):
            content = self.text(rel)
            if content is not None:
                result[rel] = content
        return result


def decode_text(data: bytes) -> Optional[str]:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def block(where: str, message: str) -> Finding:
    return Finding(BLOCK, where, message)


def warn(where: str, message: str) -> Finding:
    return Finding(WARN, where, message)
