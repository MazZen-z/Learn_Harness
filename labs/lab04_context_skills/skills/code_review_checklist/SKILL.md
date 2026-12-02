---
name: code_review_checklist
description: Structured Python security & reliability review checklist with automated anti-pattern scanner.
triggers: review, audit code, security, antipattern, static check, PR
---

# SOP: Structured Python Code Review

## Review Dimensions
1. **Security**: Never hardcode API keys/tokens, avoid `eval()`/`exec()`, avoid `shell=True` with untrusted inputs.
2. **Error Handling**: Never swallow exceptions with bare `except: pass`; log or surface actionable errors.
3. **Resource & Concurrency Safety**: Always use `with` context managers for files/sockets and explicit timeouts on network calls.
4. **Determinism & Testability**: Avoid global mutable state and unseeded randomness inside core business logic.

## Deterministic Pre-Scan (Level 3)
Before writing review commentary, invoke:
`run_skill_script(skill_name="code_review_checklist", script_name="scan_antipatterns.py", args=["<target_file>"])`
Combine automated findings with manual architectural critique; classify issues as `P0 (Blocker)`, `P1 (Major)`, or `P2 (Nit)`.
