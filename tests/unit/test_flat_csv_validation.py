"""The CSV fast path must preserve the generic validation contract."""
from __future__ import annotations

import pytest

from sus_explorer.data.persistence.immunization_transform import project


BASE = {"co_documento": "001", "co_vacina": "9", "dt_vacina": "2026-05-01",
        "co_municipio_estabelecimento": "1200401", "sg_uf_estabelecimento": "AC",
        "ds_tipo_dose": "1", "co_paciente": "private-value"}


@pytest.mark.parametrize("change", [
    {},
    {"ds_vacina": "influenza; \"\n\t é"},
    {"ds_vacina": "\x00\x01\\"},
    {"ds_vacina": None},
    {"co_documento": "  001  "},
    {"co_documento": ""},
    {"co_vacina": "ABC"},
    {"dt_vacina": "2026-05-99"},
    {"dt_vacina": "2026-05-01T12:23:34Z"},
    {"co_municipio_estabelecimento": "123"},
    {"ds_tipo_dose": ""},
    {"ds_vacina": "x" * (4 * 1024 * 1024)},
    {"ds_vacina": {"nested": [1, 2]}},
])
def test_fast_csv_projection_matches_generic(change):
    row = BASE | change
    outcomes = []
    for fast in (False, True):
        try:
            outcomes.append(("ok", project(row, "AC", csv_source=fast)))
        except Exception as exc:
            outcomes.append((type(exc), str(exc)))
    assert outcomes[0] == outcomes[1]
    if outcomes[0][0] == "ok":
        assert "co_paciente" not in outcomes[0][1][1]
