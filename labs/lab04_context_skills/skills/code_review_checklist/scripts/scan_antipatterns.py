"""Level-3 Deterministic Script: Lightweight Python Anti-Pattern Scanner."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PATTERNS = [
    ("P0_EVAL_EXEC", re.compile(r"\b(eval|exec)\s*\("), "Avoid dynamic eval/exec on untrusted input."),
    ("P0_SHELL_TRUE", re.compile(r"shell\s*=\s*True"), "Avoid subprocess shell=True; pass argv list."),
    ("P1_BARE_EXCEPT", re.compile(r"^\s*except\s*:\s*$"), "Avoid bare except; catch specific exception types."),
    ("P1_HARDCODED_KEY", re.compile(r"sk-[a-zA-Z0-9]{16,}"), "Potential hardcoded API key detected."),
]


def scan_file(path: Path) -> dict:
    if not path.is_file():
        return {"file": str(path), "error": "File not found", "findings": []}
    findings = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        for code, regex, msg in PATTERNS:
            if regex.search(line):
                findings.append({"line": lineno, "code": code, "message": msg, "snippet": line.strip()[:100]})
    return {"file": path.name, "finding_count": len(findings), "findings": findings}


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: scan_antipatterns.py <py_file>", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(scan_file(Path(sys.argv[1])), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
