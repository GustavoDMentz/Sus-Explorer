"""Refresh the versioned compact municipality catalogue from the official IBGE API."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

TARGET = Path(__file__).resolve().parents[1] / "sus_explorer" / "municipalities_ibge.json"
IBGE_MUNICIPALITIES_URL = "https://servicodados.ibge.gov.br/api/v1/localidades/municipios"


def main() -> None:
    with urlopen(IBGE_MUNICIPALITIES_URL, timeout=30) as response:  # nosec B310: fixed official HTTPS endpoint
        source = json.load(response)
    municipalities = []
    for row in source:
        micro = row.get("microrregiao") or {}
        immediate = row.get("regiao-imediata") or {}
        uf = ((micro.get("mesorregiao") or {}).get("UF") or
              ((immediate.get("regiao-intermediaria") or {}).get("UF")))
        if not uf or not uf.get("sigla"):
            raise ValueError(f"UF ausente para município {row.get('id')}")
        municipalities.append({"id": str(row["id"]), "nome": row["nome"],
                               "uf": uf["sigla"]})
    payload = {"source": IBGE_MUNICIPALITIES_URL,
               "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "municipalities": municipalities}
    TARGET.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {len(municipalities)} municipalities to {TARGET}")


if __name__ == "__main__":
    main()
