"""Fetch the small, explicitly curated official source set with integrity metadata."""
from __future__ import annotations
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

SOURCES = {
    "constituicao-1988.html": "https://www.planalto.gov.br/ccivil_03/constituicao/constituicao.htm",
    "lei-8080-1990.html": "https://www.planalto.gov.br/ccivil_03/leis/l8080.htm",
    "lei-8142-1990.html": "https://www.planalto.gov.br/ccivil_03/leis/l8142.htm",
}
ROOT = Path(__file__).resolve().parents[1] / "data" / "knowledge" / "legislation" / "originals"

def main():
    downloaded = []
    for name, url in SOURCES.items():
        error = None
        for attempt in range(3):
            try:
                request = Request(url, headers={"User-Agent": "SUS-Explorer/1.0 (+document-verification)"})
                with urlopen(request, timeout=30) as response:  # nosec B310: fixed official HTTPS URLs
                    content = response.read()
                if not content:
                    raise RuntimeError("resposta oficial vazia")
                downloaded.append((name, url, content))
                break
            except Exception as exc:  # preserve the last network failure for the operator
                error = exc
                if attempt == 2:
                    raise RuntimeError(f"Não foi possível obter {url}: {type(exc).__name__}") from exc
                time.sleep(1 + attempt)
    ROOT.mkdir(parents=True, exist_ok=True)
    manifest = []
    for name, url, content in downloaded:
        target = ROOT / name
        temporary = target.with_suffix(target.suffix + ".part")
        temporary.write_bytes(content)
        temporary.replace(target)
        manifest.append({"file": name, "url": url, "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sha256": hashlib.sha256(content).hexdigest()})
    (ROOT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

if __name__ == "__main__":
    main()
