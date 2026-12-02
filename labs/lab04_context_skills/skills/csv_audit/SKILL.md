---
name: csv_audit
description: Exact decimal reconciliation and anomaly detection for CSV financial ledgers.
triggers: ledger, csv, audit, balance, reconciliation, transactions
---

# SOP: CSV Financial Ledger Audit

## Core Principle (Why Level-3 Offloading Matters)
Never attempt to sum dozens of floating-point CSV rows mentally in the LLM context window—decimal rounding and skipped rows cause silent hallucinations.

## Required Procedure
1. Inspect the workspace file path first (`ledger.csv` or target CSV).
2. **Always** invoke the bundled deterministic Level-3 script:
   `run_skill_script(skill_name="csv_audit", script_name="audit_ledger.py", args=["ledger.csv"])`
3. Read the JSON returned by the script and verify:
   - `row_count`: total data rows parsed
   - `total_credits` & `total_debits`: exact `Decimal` sums (2 decimal places)
   - `net_balance`: `total_credits - total_debits`
   - `anomalies`: duplicate `tx_id`, negative/zero amounts, or unknown `kind` values
4. Persist key verified numbers into external notes via `update_work_notes` before moving to the next task so figures survive context compaction.
5. Report exact figures verbatim from the script output; never round or recompute manually.
