"""SI-PNI row validation for local CSV ingestion."""
from __future__ import annotations
import re
import json
from datetime import date, datetime
from .repositories import ImmunizationProjection
from .payload_policy import allowed_columns, filter_row
from .validation import PAYLOAD_MAX_BYTES, validate_json_object

DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}(?:$|[T ])")

def _text(value, name: str, *, max_length: int = 256) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"Invalid {name}")
    result = str(value).strip()
    if not result or len(result) > max_length or "\x00" in result:
        raise ValueError(f"Invalid {name}")
    return result


def _date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and DATE_PREFIX.match(value):
        try:
            if len(value) > 10:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    raise ValueError("Invalid dt_vacina")


def _validate_flat_csv_payload(payload: dict) -> dict:
    """The CSV reader yields only strings/None and allowlisted, constant keys.

    For this flat shape the generic depth/node walk cannot reject a row: there
    are at most 25 nodes at depth two. Keep the exact JSON byte-size check.
    """
    if any(value is not None and not isinstance(value, str) for value in payload.values()):
        return validate_json_object("payload", payload, max_bytes=PAYLOAD_MAX_BYTES)
    # JSON escaping expands an ASCII character to at most six bytes. With at
    # most the fixed allowlist of 24 keys and <=1024 chars per value, the
    # encoded object is far below 4 MiB. ASCII strings are always JSON-safe;
    # longer or non-ASCII values take the exact generic byte-size path.
    if all(value is None or (len(value) <= 1024 and value.isascii())
           for value in payload.values()):
        return payload
    try:
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("payload must contain valid JSON values") from exc
    if len(encoded) > PAYLOAD_MAX_BYTES:
        raise ValueError("payload exceeds its allowed size")
    return payload


def project(row: dict, uf: str, *, csv_source: bool = False) -> tuple[str, dict, ImmunizationProjection]:
    key = _text(row.get("co_documento"), "co_documento", max_length=1024)
    vaccine = _text(row.get("co_vacina"), "co_vacina")
    municipality = _text(
        row.get("co_municipio_estabelecimento"), "co_municipio_estabelecimento",
        max_length=16,
    )
    if not re.fullmatch(r"[0-9]{1,8}", vaccine):
        raise ValueError("Invalid co_vacina")
    if not re.fullmatch(r"[0-9]{6,7}", municipality):
        raise ValueError("Invalid co_municipio_estabelecimento")
    row_uf = _text(row.get("sg_uf_estabelecimento"), "sg_uf_estabelecimento", max_length=2)
    if row_uf != uf:
        raise ValueError("Source UF differs from selected partition")
    # The first field that is actually filled: in the CSV an empty field is "", not None,
    # and an empty ds_tipo_dose used to reject a row whose co_dose_vacina was valid (SW-21).
    dose = next((row[name] for name in ("ds_tipo_dose", "ds_dose_vacina", "co_dose_vacina", "co_dose")
                 if isinstance(row.get(name), str) and row[name].strip()
                 or row.get(name) is not None and not isinstance(row.get(name), str)), None)
    dose = _text(dose, "dose") if dose is not None else None
    vaccination_date = _date(row.get("dt_vacina"))
    payload = {}
    # Minimization: only allowlisted columns are persisted (see payload_policy).
    kept = {name: value for name, value in row.items() if name in allowed_columns()} if csv_source else filter_row(row)[0]
    # An empty field is missing, not a category: stored as NULL so fallbacks work (SW-22).
    kept = {name: None if isinstance(value, str) and not value.strip() else value
            for name, value in kept.items()}
    for name, value in kept.items():
        if isinstance(value, (date, datetime)):
            value = value.isoformat()
        if value is not None and not isinstance(value, (str, int, float, bool, list, dict)):
            raise ValueError("Unsupported source value type")
        payload[name] = value
    payload = _validate_flat_csv_payload(payload) if csv_source else validate_json_object(
        "payload", payload, max_bytes=PAYLOAD_MAX_BYTES)
    return key, payload, ImmunizationProjection(
        vaccine_code=vaccine, dose_code=dose, application_date=vaccination_date,
        establishment_municipality_code=municipality, establishment_uf=row_uf,
    )


