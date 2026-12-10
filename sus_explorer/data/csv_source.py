"""Bounded reader and fingerprint for an already extracted SI-PNI CSV."""
from __future__ import annotations

import csv
import hashlib
from contextlib import contextmanager
from pathlib import Path


REQUIRED = {"co_documento", "co_vacina", "dt_vacina",
            "co_municipio_estabelecimento", "sg_uf_estabelecimento"}
UFS = set("AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split())


@contextmanager
def open_reader(path: Path):
    with path.open("r", encoding="latin-1", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";")
        fields = reader.fieldnames
        if not fields or len(fields) != len(set(fields)) or REQUIRED - set(fields):
            raise ValueError("CSV sem colunas obrigatórias ou com cabeçalhos duplicados")
        yield reader


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()
