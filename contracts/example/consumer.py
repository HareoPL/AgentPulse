"""PRZYKŁAD konsumenta (dekoder po stronie serwera) dla contracts/example-fields.json — usuń po zbudowaniu własnych.

Test parzystości importuje ten moduł i porównuje DECODERS z kontraktem: identyfikator → (atrybut, skala).
Pole 84 celowo ma skalę 1 zamiast 0.1 — to zarejestrowane odstępstwo (AGP-001 w kontrakcie), które
pokazuje, jak wygląda rozjazd ujęty w `deviations` zamiast cichego wyjątku w teście.
"""

DECODERS = {
    66: ("power", 0.001),
    84: ("fuel", 1),
    30001: ("doors", 1),
}


def decode(field_id, raw):
    """Zwraca (atrybut, wartość) albo None dla nieznanego pola."""
    entry = DECODERS.get(field_id)
    if entry is None:
        return None
    attribute, scale = entry
    return attribute, raw * scale
