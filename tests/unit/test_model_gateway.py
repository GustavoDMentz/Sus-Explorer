"""SUS-11: the application reaches only chat and embeddings of the pinned models."""
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sus_explorer.model_gateway import Gateway, pinned_digests, serve

CHAT, EMBED = "qwen3:4b-instruct-2507-q4_K_M", "qwen3-embedding:0.6b"


class FakeOllama(BaseHTTPRequestHandler):
    received: list = []
    digests = {}

    def _json(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        FakeOllama.received.append(("GET", self.path, None))
        self._json(200, {"models": [{"name": name, "digest": digest} for name, digest in self.digests.items()]
                         + [{"name": "other:latest", "digest": "f" * 64}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOllama.received.append(("POST", self.path, body))
        self._json(200, {"message": {"content": "ok"}} if self.path == "/api/chat" else {"embeddings": [[0.0]]})

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway_url():
    FakeOllama.received = []
    FakeOllama.digests = dict(pinned_digests())
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    gateway = serve(Gateway(f"http://127.0.0.1:{upstream.server_port}", CHAT, EMBED), "127.0.0.1", 0)
    threading.Thread(target=gateway.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{gateway.server_port}"
    gateway.shutdown()
    upstream.shutdown()


def call(url, path, method="POST", payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/pull"), ("POST", "/api/push"), ("POST", "/api/create"), ("POST", "/api/copy"),
    ("DELETE", "/api/delete"), ("POST", "/api/generate"), ("GET", "/api/ps"), ("GET", "/api/version"),
    ("POST", "/api/show"),
])
def test_administrative_and_other_endpoints_never_reach_ollama(gateway_url, method, path):
    status, _ = call(gateway_url, path, method, {"model": CHAT, "name": CHAT})
    assert status in (403, 404)
    assert all(item[1] != path for item in FakeOllama.received)


def test_chat_is_rebuilt_from_allowed_fields_only(gateway_url):
    status, body = call(gateway_url, "/api/chat", payload={
        "model": CHAT, "messages": [{"role": "user", "content": "oi", "images": ["x"]}],
        "stream": True, "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 64},
        "keep_alive": "0", "raw": True, "template": "{{ .Prompt }}"})
    assert status == 200 and body["message"]["content"] == "ok"
    sent = [item for item in FakeOllama.received if item[1] == "/api/chat"][0][2]
    assert sent == {"model": CHAT, "stream": False, "keep_alive": "0",
                    "messages": [{"role": "user", "content": "oi"}],
                    "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 64}}


@pytest.mark.parametrize("path,payload", [
    ("/api/chat", {"model": "other:latest", "messages": [{"role": "user", "content": "x"}]}),
    ("/api/embed", {"model": CHAT, "input": ["x"]}),
    ("/api/chat", {"model": CHAT, "messages": [{"role": "user", "content": "x"}], "options": {"num_gpu": 99}}),
    ("/api/chat", {"model": CHAT, "messages": [{"role": "user", "content": "x"}], "options": {"num_ctx": 999999}}),
    ("/api/embed", {"model": EMBED, "input": ["x"] * 65}),
])
def test_other_models_options_and_sizes_are_refused(gateway_url, path, payload):
    status, _ = call(gateway_url, path, payload=payload)
    assert status in (400, 403)
    assert not [item for item in FakeOllama.received if item[0] == "POST"]


def test_replaced_model_is_refused(gateway_url):
    FakeOllama.digests[CHAT] = "0" * 64  # someone pulled another blob under the same tag
    status, body = call(gateway_url, "/api/chat", payload={
        "model": CHAT, "messages": [{"role": "user", "content": "x"}]})
    assert status == 403 and "digest" in body["error"].casefold()
    assert not [item for item in FakeOllama.received if item[0] == "POST"]


def test_tags_list_only_the_pinned_models(gateway_url):
    status, body = call(gateway_url, "/api/tags", "GET")
    assert status == 200
    assert {item["name"] for item in body["models"]} == {CHAT, EMBED}


def test_oversized_request_is_refused_before_parsing(gateway_url):
    # The gateway answers 413 and closes without reading the body; a client still
    # sending may see the closed connection instead of the status. Both are refusals.
    try:
        status, _ = call(gateway_url, "/api/chat", payload={"model": CHAT, "messages": [
            {"role": "user", "content": "x" * 1_100_000}]})
    except (urllib.error.URLError, ConnectionError) as exc:
        status = 413 if "pipe" in str(exc).casefold() or "reset" in str(exc).casefold() else exc
    assert status == 413
    assert not [item for item in FakeOllama.received if item[0] == "POST"]


def test_gateway_refuses_to_start_without_pinned_digest():
    with pytest.raises(ValueError, match="models.lock.json"):
        Gateway("http://127.0.0.1:1", "unpinned:latest", EMBED)
