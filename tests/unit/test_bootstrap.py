import pytest

from sus_explorer.bootstrap import bootstrap_jobs


def test_bootstrap_creates_one_sequential_resource_job_for_all_ufs():
    jobs = bootstrap_jobs(start_year=2026, start_month=5, end_year=2026,
                          end_month=6, ufs=["RS", "SC"], max_resources=2)
    assert jobs == [
        ["ano=2026/mes=05/uf=RS", "ano=2026/mes=05/uf=SC"],
        ["ano=2026/mes=06/uf=RS", "ano=2026/mes=06/uf=SC"],
    ]


def test_bootstrap_requires_explicit_bounded_interval():
    with pytest.raises(ValueError, match="excede"):
        bootstrap_jobs(start_year=2026, start_month=1, end_year=2026,
                       end_month=2, max_resources=1)
