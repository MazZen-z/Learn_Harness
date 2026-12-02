---
name: config_migration
description: Migrate legacy v1 JSON service config to strict v2 schema and verify with validator script.
triggers: config, migrate, migration, schema, legacy_config, v2
---

# SOP: Legacy v1 → Strict v2 Config Migration

## Schema Transformation Rules
When migrating a legacy v1 config JSON (`legacy_config.json`) into `config_v2.json`:

1. Set top-level `"schema_version": 2` (integer).
2. Rename `"svc_name"` → `"service": { "name": <svc_name>, "env": <env or "production"> }`.
3. Convert flat `"host"` + `"port"` + `"use_tls"` into:
   ```json
   "endpoint": {
     "url": "https://<host>:<port>" (if use_tls else "http://<host>:<port>"),
     "timeout_ms": <timeout_sec * 1000>
   }
   ```
4. Convert `"retry_max"` into `"retry_policy": { "max_attempts": <retry_max>, "backoff_ms": 200 }`.
   - Clamp `max_attempts` strictly into `[1, 5]`.
5. Drop deprecated keys: `"legacy_mode"`, `"debug_dump_secrets"`.
6. Keep `"features"` list sorted alphabetically with duplicates removed.

## Mandatory Deterministic Verification (Level 3)
After writing `config_v2.json`, **always** run:
`run_skill_script(skill_name="config_migration", script_name="validate_schema.py", args=["config_v2.json"])`
Do not claim migration succeeded until the validator prints `"valid": true`.
