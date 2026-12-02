"""Level-3 Deterministic Script: Exact Decimal CSV Ledger Auditor (Zero LLM Math Hallucination)."""

from __future__ import annotations

import csv
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path


def audit_csv(csv_path: Path) -> dict:
    if not csv_path.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    seen_ids: set[str] = set()
    credits = Decimal("0.00")
    debits = Decimal("0.00")
    anomalies: list[dict] = []
    valid_rows = 0
    total_rows = 0

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row_num, row in enumerate(reader, start=2):
            total_rows += 1
            tx_id = (row.get("tx_id") or "").strip()
            kind = (row.get("kind") or "").strip().lower()
            raw_amt = (row.get("amount") or "").strip()

            row_issues: list[str] = []
            if not tx_id:
                row_issues.append("missing_tx_id")
            elif tx_id in seen_ids:
                row_issues.append(f"duplicate_tx_id:{tx_id}")
            else:
                seen_ids.add(tx_id)

            amt: Decimal | None = None
            try:
                amt = Decimal(raw_amt)
                if amt <= 0:
                    row_issues.append(f"non_positive_amount:{raw_amt}")
            except InvalidOperation:
                row_issues.append(f"invalid_decimal:{raw_amt}")

            if kind not in ("credit", "debit"):
                row_issues.append(f"unknown_kind:{kind}")

            if row_issues:
                anomalies.append({"line": row_num, "tx_id": tx_id, "issues": row_issues})
                continue

            assert amt is not None
            valid_rows += 1
            if kind == "credit":
                credits += amt
            else:
                debits += amt

    net = credits - debits
    return {
        "file": csv_path.name,
        "total_rows": total_rows,
        "valid_rows": valid_rows,
        "anomaly_count": len(anomalies),
        "total_credits": f"{credits:.2f}",
        "total_debits": f"{debits:.2f}",
        "net_balance": f"{net:.2f}",
        "anomalies": anomalies,
    }


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: audit_ledger.py <csv_path>", file=sys.stderr)
        sys.exit(2)
    result = audit_csv(Path(sys.argv[1]))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
