"""Assisted acquisition of one official month (SW-01), against a local fake origin.

Nothing is downloaded from the internet: a local HTTP server plays the official
bucket, serving a small synthetic ZIP and misbehaving on purpose.
"""

import hashlib
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sus_explorer.data import acquire as acquisition
from sus_explorer.data.acquire import AcquisitionError, acquire, download, extract_csv
from sus_explorer.data.persistence.local_csv import import_local_csv
from sus_explorer.data.source_verification import OFFICIAL_METADATA
from sus_explorer.lexicon import UF_CODES

CSV = ("co_documento;sg_uf_estabelecimento;dt_vacina\n"
       + "".join(f"doc-{i};RS;2026-11-0{1 + i % 9}\n" for i in range(4000))).encode("latin-1")


def make_zip(members=(("vacinacao_nov_2026.csv", CSV),)) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


class Origin(BaseHTTPRequestHandler):
    body = b""
    honor_range = True
    status = 200
    truncate_at = None
    extra = b""
    requests: list = []

    def do_GET(self):  # noqa: N802 - http.server API
        type(self).requests.append(self.headers.get("Range"))
        if self.status != 200:
            self.send_response(self.status)
            self.send_header("Location", "https://example.invalid/outro.zip")
            self.end_headers()
            return
        body, start = self.body + self.extra, 0
        requested = self.headers.get("Range")
        if requested and self.honor_range:
            start = int(requested.removeprefix("bytes=").rstrip("-"))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
        else:
            self.send_response(200)
        payload = body[start:self.truncate_at] if self.truncate_at else body[start:]
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def origin():
    Origin.body, Origin.honor_range, Origin.status = make_zip(), True, 200
    Origin.truncate_at, Origin.extra, Origin.requests = None, b"", []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/ckan.saude.gov.br/PNI/csv/vacinacao_nov_2026_csv.zip"
    server.shutdown()


def catalog(tmp_path, url, body, **overrides):
    entry = {"year": 2026, "month": 11, "resource_id": "rid-nov-2026", "url": url,
             "content_length": len(body), "etag": f'"{hashlib.md5(body).hexdigest()}"',
             "state": "available"} | overrides
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"competences": [entry]}), encoding="utf-8")
    return path


def run(tmp_path, origin, **overrides):
    return acquire(catalog(tmp_path, origin, Origin.body, **overrides), 2026, 11,
                   raw_root=tmp_path / "raw", allowed_prefixes=(origin.rsplit("/csv/", 1)[0],))


def test_downloads_verifies_and_extracts_then_import_confirms_the_origin(tmp_path, origin):
    result = run(tmp_path, origin)
    zip_path, csv_path = tmp_path / "raw/vaccination/2026/11/2026-11.zip", tmp_path / "raw/vaccination/2026/11/2026-11.csv"
    assert (result["zip"], result["csv"]) == (str(zip_path), str(csv_path))
    assert zip_path.read_bytes() == Origin.body and csv_path.read_bytes() == CSV
    assert not list(zip_path.parent.glob("*.part"))

    received = {}
    import_local_csv(catalog=tmp_path / "catalog.json", year=2026, month=11, ufs=["todas"],
                     csv_path=csv_path, source_zip=zip_path,
                     importer=lambda source, **kwargs: received.update(kwargs, source=source) or {})
    assert received["ufs"] == sorted(UF_CODES)
    assert received["source_origin"] == OFFICIAL_METADATA
    assert received["source_sha256"] == hashlib.sha256(CSV).hexdigest()


def test_repeating_is_a_no_op(tmp_path, origin):
    run(tmp_path, origin)
    Origin.requests.clear()
    run(tmp_path, origin)
    assert Origin.requests == []


def test_interrupted_download_resumes_from_the_partial_file(tmp_path, origin):
    half = len(Origin.body) // 2
    Origin.truncate_at = half
    with pytest.raises(AcquisitionError, match="incompleto"):
        run(tmp_path, origin)
    partial = tmp_path / "raw/vaccination/2026/11/2026-11.zip.part"
    assert partial.stat().st_size == half
    Origin.truncate_at = None
    run(tmp_path, origin)
    assert Origin.requests[-1] == f"bytes={half}-"
    assert (tmp_path / "raw/vaccination/2026/11/2026-11.zip").read_bytes() == Origin.body


def test_dropped_connection_keeps_the_partial_file_and_says_to_retry(tmp_path, origin):
    import requests

    class Dropping:
        def get(self, *args, **kwargs):
            raise requests.ConnectionError("rede caiu")

    with pytest.raises(AcquisitionError, match="rode de novo"):
        acquire(catalog(tmp_path, origin, Origin.body), 2026, 11, raw_root=tmp_path / "raw",
                session=Dropping(), allowed_prefixes=(origin.rsplit("/csv/", 1)[0],))


def test_origin_without_range_support_restarts_cleanly(tmp_path, origin):
    folder = tmp_path / "raw/vaccination/2026/11"
    folder.mkdir(parents=True)
    (folder / "2026-11.zip.part").write_bytes(b"lixo de uma tentativa anterior")
    Origin.honor_range = False
    run(tmp_path, origin)
    assert (folder / "2026-11.zip").read_bytes() == Origin.body


def test_wrong_etag_is_refused_and_set_aside(tmp_path, origin):
    with pytest.raises(AcquisitionError, match="ETag"):
        run(tmp_path, origin, etag='"00000000000000000000000000000000"')
    folder = tmp_path / "raw/vaccination/2026/11"
    assert (folder / "2026-11.zip.rejeitado").exists()
    assert not (folder / "2026-11.zip").exists() and not (folder / "2026-11.csv").exists()


def test_more_bytes_than_the_catalogue_says_is_refused(tmp_path, origin):
    Origin.extra = b"x" * 10
    with pytest.raises(AcquisitionError, match="mais bytes"):
        run(tmp_path, origin)


def test_redirects_are_not_followed(tmp_path, origin):
    Origin.status = 302
    with pytest.raises(AcquisitionError, match="HTTP 302"):
        run(tmp_path, origin)


def test_only_the_official_origin_is_contacted(tmp_path, origin):
    with pytest.raises(AcquisitionError, match="origem oficial"):
        download(origin, tmp_path / "x.zip", 10)  # default allowlist: the official bucket only
    assert Origin.requests == []


def test_competence_not_available_in_the_catalogue(tmp_path, origin):
    with pytest.raises(AcquisitionError, match="não está disponível"):
        run(tmp_path, origin, state="missing")


def test_insufficient_space_stops_before_downloading(tmp_path, origin, monkeypatch):
    monkeypatch.setattr(acquisition.shutil, "disk_usage", lambda path: type("U", (), {"free": 10})())
    with pytest.raises(AcquisitionError, match="Espaço insuficiente"):
        run(tmp_path, origin)
    assert Origin.requests == []


def test_zip_must_hold_exactly_one_csv(tmp_path):
    path = tmp_path / "two.zip"
    path.write_bytes(make_zip((("a.csv", b"x"), ("b.csv", b"y"))))
    with pytest.raises(AcquisitionError, match="exatamente um CSV"):
        extract_csv(path, tmp_path / "out.csv")
