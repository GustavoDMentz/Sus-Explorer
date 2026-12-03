from sus_explorer.acquisition import estimate_acquisition
from sus_explorer.acquisition_jobs import request_key


def test_acquisition_request_key_is_order_independent():
    first = ["ano=2026/mes=05/uf=RS", "ano=2026/mes=05/uf=SC"]
    assert request_key(first) == request_key(list(reversed(first)))


def test_estimate_counts_national_zip_once_for_multiple_ufs(monkeypatch):
    def catalog(_years, *, check_files):
        assert check_files is True
        return {"errors": [], "competences": [{
            "year": 2026, "month": 5, "state": "available",
            "content_length": 100, "url": "https://example.invalid/pni.zip",
        }]}

    monkeypatch.setattr("sus_explorer.acquisition.discover", catalog)
    estimate = estimate_acquisition([
        "ano=2026/mes=05/uf=RS", "ano=2026/mes=05/uf=SC",
    ])
    assert estimate["known_compressed_bytes"] == 100
    assert estimate["max_single_compressed_bytes"] == 100
    assert estimate["source_storage_bytes"] == 100
    assert estimate["minimum_staging_bytes"] == 100 + 8 * 1024 ** 3
