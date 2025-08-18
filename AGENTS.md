**Welcome, AI Agent**

This repo syncs Dynamics CRM data into Bitrix24. Read this first, then follow the links.

**Start Here**
- Read `docs/RESUME.md` for current status, schema, and commands.
- Track and update work in `docs/PLAN.md` (add tasks, mark done).

**Environment**
- Python 3.10+.
- SQLite DB at `./sync.db` by default (override with `DB_PATH`).
- Bitrix: set `BITRIX_WEBHOOK_URL` (incoming webhook base URL).

**Scripts**
- Import Dynamics JSON: `python app.py --json-dir <path> --db ./sync.db`.
- Setup Bitrix (SPA + fields): `python scripts/setup_bitrix.py`.
- Verify Incident setup: `python scripts/verify_incident_setup.py [--verify-bitrix]`.

**Data Model Essentials**
- `bitrix_field_map`: map Dynamics fields to Bitrix fields; store exact UF codes for SPA (`UF_CRM_<typeId>_FIELD`).
- `bitrix_enum_options`: map Dynamics enum values → Bitrix option IDs; includes `bitrix_field` UF code.
- `bitrix_types`: cache SPA `type_id` by logical name (e.g., `incident`).

**Implementation Rules**
- SPA fields: use `userfieldconfig.add/list` to create/read user fields and enum options.
- Store exact UF codes in mappings (never logical names for SPA fields).
- Update `docs/PLAN.md` when planning, starting, or completing tasks.
- Keep changes minimal and focused; prefer additive migrations to schema.
- Consider rate limits; avoid noisy network calls; batch where possible.

**Verification**
- Prefer DB-only verification first (inspect mappings/options), then remote Bitrix checks as needed.

**Contacts/Context**
- For missing context, query the DB:
  - SPA types: `SELECT logical, type_id FROM bitrix_types;`
  - Incident UF codes: `SELECT source_field, bitrix_field FROM bitrix_field_map WHERE our_entity='incident';`
  - Enum options: `SELECT * FROM bitrix_enum_options WHERE our_entity='incident';`

