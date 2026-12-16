"""Narrow HTTP gateway between the application and the Ollama server.

    python -m sus_explorer.model_gateway

The Ollama API has no authentication and also manages models (pull, push, create,
copy, delete). The application only needs chat, embeddings and the identity of two
models, so this gateway forwards exactly that:

* POST /api/chat and /api/embed, rebuilt from allowlisted fields, for the configured
  model of each operation only, with bounded sizes;
* GET /api/tags, reduced to the configured models;
* every request first checks that the upstream model digest equals the pinned one
  in models.lock.json; a replaced model is refused.

Anything else gets 403 or 404 and never reaches Ollama.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCK_FILE = Path(__file__).with_name("models.lock.json")
MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 2_000_000
MAX_MESSAGES = 20
MAX_MESSAGE_CHARS = 64_000
MAX_EMBED_ITEMS = 64
MAX_EMBED_CHARS = 8_000
DIGEST_TTL_SECONDS = 60


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def pinned_digests(path: Path = LOCK_FILE) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8"))["models"]


class Gateway:
    def __init__(self, upstream: str, chat_model: str, embedding_model: str,
                 pins: dict[str, str] | None = None, timeout: float = 300):
        self.upstream = upstream.rstrip("/")
        self.models = {"/api/chat": chat_model, "/api/embed": embedding_model}
        self.pins = pins if pins is not None else pinned_digests()
        for model in self.models.values():
            if model not in self.pins:
                raise ValueError(f"Modelo sem digest em models.lock.json: {model}")
        self.timeout = timeout
        self._digests: tuple[float, dict[str, str]] | None = None
        self._lock = threading.Lock()

    def _upstream(self, method: str, path: str, body: bytes | None = None, timeout: float = 10):
        request = urllib.request.Request(self.upstream + path, data=body, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            # Fixed http URL of the internal Ollama service, never user input.
            with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
                data = response.read(MAX_RESPONSE_BYTES + 1)
                status = response.status
        except urllib.error.HTTPError as exc:
            data, status = exc.read(MAX_RESPONSE_BYTES + 1), exc.code
        except (urllib.error.URLError, TimeoutError, OSError):
            raise Refused(502, "Servidor de modelos indisponível") from None
        if len(data) > MAX_RESPONSE_BYTES:
            raise Refused(502, "Resposta do servidor de modelos excedeu o limite")
        return status, data

    def upstream_digests(self) -> dict[str, str]:
        with self._lock:
            if self._digests and time.monotonic() - self._digests[0] < DIGEST_TTL_SECONDS:
                return self._digests[1]
        status, data = self._upstream("GET", "/api/tags")
        if status != 200:
            raise Refused(502, "Lista de modelos indisponível")
        digests = {item.get("name"): str(item.get("digest", "")).removeprefix("sha256:")
                   for item in json.loads(data).get("models", []) if isinstance(item, dict)}
        with self._lock:
            self._digests = (time.monotonic(), digests)
        return digests

    def verify_model(self, model: str) -> str:
        digest = self.upstream_digests().get(model)
        if digest is None:
            raise Refused(503, f"Modelo ausente no servidor: {model}")
        if digest != self.pins[model]:
            raise Refused(403, f"Digest do modelo {model} difere do fixado em models.lock.json")
        return digest

    def tags(self) -> bytes:
        models = [{"name": model, "model": model, "digest": self.verify_model(model)}
                  for model in sorted(set(self.models.values()))]
        return json.dumps({"models": models}).encode()

    def rebuild(self, path: str, payload) -> dict:
        """Only the fields the application uses, for the configured model only."""
        if not isinstance(payload, dict) or payload.get("model") != self.models[path]:
            raise Refused(403, "Modelo não permitido para esta operação")
        keep_alive = payload.get("keep_alive", "0")
        if not isinstance(keep_alive, (str, int)) or len(str(keep_alive)) > 8:
            raise Refused(400, "keep_alive inválido")
        if path == "/api/embed":
            items = payload.get("input")
            if (not isinstance(items, list) or not 1 <= len(items) <= MAX_EMBED_ITEMS
                    or any(not isinstance(item, str) or len(item) > MAX_EMBED_CHARS for item in items)):
                raise Refused(400, "Entrada de embeddings inválida")
            return {"model": payload["model"], "input": items, "truncate": False, "keep_alive": keep_alive}
        messages = payload.get("messages")
        if (not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES or any(
                not isinstance(item, dict) or item.get("role") not in {"system", "user", "assistant"}
                or not isinstance(item.get("content"), str) or len(item["content"]) > MAX_MESSAGE_CHARS
                for item in messages)):
            raise Refused(400, "Mensagens inválidas")
        options = payload.get("options") or {}
        if not isinstance(options, dict) or set(options) - {"temperature", "num_ctx", "num_predict"}:
            raise Refused(400, "Opções não permitidas")
        if not (0 <= float(options.get("temperature", 0)) <= 1 and 256 <= int(options.get("num_ctx", 4096)) <= 8192
                and 1 <= int(options.get("num_predict", 512)) <= 4096):
            raise Refused(400, "Opções fora dos limites")
        rebuilt = {"model": payload["model"], "stream": False, "keep_alive": keep_alive,
                   "messages": [{"role": item["role"], "content": item["content"]} for item in messages],
                   "options": {key: options[key] for key in ("temperature", "num_ctx", "num_predict") if key in options}}
        if "format" in payload:
            if not isinstance(payload["format"], (dict, str)) or len(json.dumps(payload["format"])) > 20_000:
                raise Refused(400, "Formato inválido")
            rebuilt["format"] = payload["format"]
        return rebuilt

    def forward(self, path: str, body: bytes) -> tuple[int, bytes]:
        try:
            payload = json.loads(body)
        except ValueError:
            raise Refused(400, "JSON inválido") from None
        rebuilt = self.rebuild(path, payload)
        self.verify_model(rebuilt["model"])
        return self._upstream("POST", path, json.dumps(rebuilt).encode(), timeout=self.timeout)


def handler_for(gateway: Gateway):
    class Handler(BaseHTTPRequestHandler):
        server_version = "sus-explorer-model-gateway"

        def _send(self, status: int, data: bytes):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _refuse(self, exc: Refused):
            self._send(exc.status, json.dumps({"error": str(exc)}).encode())

        def do_GET(self):
            if self.path != "/api/tags":
                return self._refuse(Refused(404, "Rota não disponível"))
            try:
                self._send(200, gateway.tags())
            except Refused as exc:
                self._refuse(exc)

        def do_POST(self):
            if self.path not in gateway.models:
                return self._refuse(Refused(403, "Operação não permitida pelo gateway"))
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_REQUEST_BYTES:
                return self._refuse(Refused(413, "Requisição vazia ou grande demais"))
            try:
                self._send(*gateway.forward(self.path, self.rfile.read(length)))
            except Refused as exc:
                self._refuse(exc)

        def _forbidden(self):
            self._refuse(Refused(403, "Operação não permitida pelo gateway"))

        do_PUT = do_DELETE = do_PATCH = do_HEAD = _forbidden

        def log_message(self, *args):  # no request bodies or questions in logs
            pass

    return Handler


def serve(gateway: Gateway, host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), handler_for(gateway))


def main() -> None:
    gateway = Gateway(os.environ.get("OLLAMA_UPSTREAM", "http://ollama:11434"),
                      os.environ.get("OLLAMA_CHAT_MODEL", "qwen3:4b-instruct-2507-q4_K_M"),
                      os.environ.get("OLLAMA_EMBEDDING_MODEL", "qwen3-embedding:0.6b"),
                      timeout=float(os.environ.get("GATEWAY_UPSTREAM_TIMEOUT", "300")))
    # Listens inside its container on an internal-only network.
    serve(gateway, os.environ.get("GATEWAY_BIND", "0.0.0.0"),  # nosec B104
          int(os.environ.get("GATEWAY_PORT", "11435"))).serve_forever()


if __name__ == "__main__":
    main()
