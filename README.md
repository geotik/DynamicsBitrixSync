**Dynamics → Bitrix Sync Workspace**

- Start here: see docs/RESUME.md for full status, data model, scripts, and step-by-step usage.
- Quick links:
  - Operations & current status: `docs/RESUME.md`
  - Work plan & progress: `docs/PLAN.md`
  - Agents guide: `AGENTS.md`
  - Setup Bitrix (fields/types) and mappings: `scripts/setup_bitrix.py`
  - Verify Incident setup in DB/Bitrix: `scripts/verify_incident_setup.py`

Quick start
- Import Dynamics JSON:
  - `python app.py --json-dir /path/to/output --db ./sync.db`
- Ensure Bitrix SPA and fields (requires `BITRIX_WEBHOOK_URL`):
  - `python scripts/setup_bitrix.py`
- Verify Incident mappings/enums:
  - `python scripts/verify_incident_setup.py --db ./sync.db`
  - `BITRIX_WEBHOOK_URL=... python scripts/verify_incident_setup.py --verify-bitrix`

More details are in docs/RESUME.md.
