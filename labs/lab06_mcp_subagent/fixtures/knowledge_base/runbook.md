# Studio Incident Triage Runbook

## Standard Escalation Checklist
1. Check `incident_01_auth_log.txt`, `incident_02_cache_log.txt`, and `incident_03_db_pool.txt`.
2. Ignore repetitive `[HEARTBEAT]` / `[HEALTHCHECK]` noise lines.
3. Extract the exact `ROOT_CAUSE_CODE`, affected service, and failing threshold.
4. Compute exact SLA impact via MCP tool `calc_sla(error_count, total_requests)`.
5. Return a concise executive summary (< 800 chars) citing exact file & error code.
