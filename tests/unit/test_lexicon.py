"""States and months are defined once (SW-09); every reader uses the same vocabulary."""

import re
from pathlib import Path

import pytest

from sus_explorer import answer_format, deterministic_planner, planner_coverage, schemas
from sus_explorer.data import csv_source
from sus_explorer.lexicon import MONTH_NAMES, MONTH_NUMBERS, UF_ALIASES, UF_CODES, UF_NAMES, fold

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [path for path in (ROOT / "sus_explorer").rglob("*.py") if path.name != "lexicon.py"]
SOURCES.append(ROOT / "app.py")


@pytest.mark.parametrize("pattern, what", [
    (r"fevereiro", "a list of month names"),
    (r"\bAC\W{1,4}AL\W{1,4}AP\b", "a list of UF codes"),
    (r"(?i)[\"']minas gerais[\"']", "a table of state names"),
    (r"unicodedata\.normalize\(\s*[\"']NFKD[\"']\s*,\s*\w+\.casefold\(\)", "a copy of lexicon.fold"),
])
def test_vocabulary_is_not_redefined_outside_lexicon(pattern, what):
    offenders = [str(path.relative_to(ROOT)) for path in SOURCES
                 if re.search(pattern, path.read_text(encoding="utf-8"))]
    assert not offenders, f"{what} redefined in {offenders}; import it from sus_explorer.lexicon"


def test_every_reader_shares_the_same_objects():
    assert schemas.VALID_UFS == set(UF_CODES) == csv_source.UFS
    assert deterministic_planner.UF_ALIASES is UF_ALIASES
    assert planner_coverage.UF_ALIASES is UF_ALIASES
    assert deterministic_planner.MONTHS is MONTH_NUMBERS is planner_coverage._MONTHS
    assert answer_format.MONTHS is MONTH_NAMES and answer_format.UF_NAMES is UF_NAMES


def test_vocabulary_content():
    assert len(UF_CODES) == 27 and UF_ALIASES["sao paulo"] == "SP" and UF_ALIASES["para"] == "PA"
    assert UF_ALIASES["gaucho"] == "RS"
    assert MONTH_NUMBERS["marco"] == 3 and MONTH_NAMES[2] == "março"
    assert fold("São Paulo em Março") == "sao paulo em marco"


def test_group_dimensions_agree_between_contract_executor_and_question_reading():
    # SW-12: the dimensions are domain vocabulary (schemas); the executor only maps them to SQL.
    from sus_explorer.duckdb_executor import GROUP
    from sus_explorer.planner_coverage import GROUP_DIMENSIONS
    from sus_explorer.schemas import GROUP_BY_VALUES

    assert set(GROUP) == set(GROUP_BY_VALUES) == set(GROUP_DIMENSIONS)
