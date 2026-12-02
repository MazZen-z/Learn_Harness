"""Level-3 Deterministic Script: Strict v2 Config Schema Validator."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def validate_v2(path: Path) -> dict:
    errors: list[str] = []
    if not path.is_file():
        return {"valid": False, "errors": [f"File not found: {path}"]}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {"valid": False, "errors": [f"Invalid JSON: {e}"]}

    if not isinstance(data, dict):
        return {"valid": False, "errors": ["Root must be a JSON object"]}

    if data.get("schema_version") != 2:
        errors.append("schema_version must be integer 2")

    for forbidden in ("legacy_mode", "debug_dump_secrets", "svc_name", "host", "port", "retry_max"):
        if forbidden in data:
            errors.append(f"deprecated v1 key still present: '{forbidden}'")

    svc = data.get("service")
    if not isinstance(svc, dict) or not svc.get("name") or not svc.get("env"):
        errors.append("service must be object with non-empty 'name' and 'env'")

    ep = data.get("endpoint")
    if not isinstance(ep, dict):
        errors.append("endpoint must be an object")
    else:
        url = str(ep.get("url", ""))
        if not (url.startswith("http://") or url.startswith("https://")):
            errors.append("endpoint.url must start with http:// or https://")
        if not isinstance(ep.get("timeout_ms"), int) or ep["timeout_ms"] <= 0:
            errors.append("endpoint.timeout_ms must be a positive integer")

    rp = data.get("retry_policy")
    if not isinstance(rp, dict):
        errors.append("retry_policy must be an object")
    else:
        ma = rp.get("max_attempts")
        if not isinstance(ma, int) or not (1 <= ma <= 5):
            errors.append("retry_policy.max_attempts must be integer in [1, 5]")
        if rp.get("backoff_ms") != 200:
            errors.append("retry_policy.backoff_ms must be 200")

    feats = data.get("features")
    if not isinstance(feats, list) or feats != sorted(set(feats)):
        errors.append("features must be a sorted deduplicated list")

    return {"valid": len(errors) == 0, "file": path.name, "errors": errors}


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: validate_schema.py <config_v2.json>", file=sys.stderr)
        sys.exit(2)
    res = validate_v2(Path(sys.argv[1]))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if not res["valid"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
