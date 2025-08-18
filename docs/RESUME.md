**Purpose**
- Document the current Bitrix24 setup, local database schema, where mappings are stored, how to query for context, and the plan to continue work.

**Status Summary**
- SPA created: Incident (logical `incident`).
- Company/Contact custom fields created: `UF_CRM_OLD_ID`, `UF_CRM_OLD_CREATEDON`, `UF_CRM_OLD_MODIFIEDON`, `UF_CRM_OLD_CREATEDBY_NAME`, `UF_CRM_OLD_MODIFIEDBY_NAME`.
- Incident custom fields created (SPA):
  - Text: `TICKETNUMBER`, `DESCRIPTION` (UF codes prefixed with `UF_CRM_<typeId>_`).
  - Enumerations: `STATECODE`, `CASETYPECODE`, `INCIDENTSTAGECODE` (all options created and stored).
- Mappings stored with exact UF codes in SQLite (`bitrix_field_map`).
- Enum option IDs cached in SQLite (`bitrix_enum_options`).

**Environment Setup**
- Python 3.10+ recommended.
- Required env vars:
  - `BITRIX_WEBHOOK_URL`: incoming webhook base URL, e.g. `https://<domain>.bitrix24.eu/rest/<user>/<token>/`.
  - Optional: `DB_PATH` (defaults to `./sync.db`).
- Initialize/ensure DB and Bitrix fields:
  - From repo root: `python scripts/setup_bitrix.py`
  - Or absolute path: `python C:\Users\...\DynamicsBitrixSync\scripts\setup_bitrix.py`

**Key Files**
- `scripts/setup_bitrix.py`: ensures SPA types, creates user fields (company/contact + SPA), creates Incident enums, and upserts mappings into DB.
- `dynamics_sync/db.py`: SQLite schema and lightweight migrations.
- `dynamics_sync/bitrix.py`: minimal Bitrix REST client (rate-limited), batch helpers.
- `app.py`: JSON importer CLI to load Dynamics exports into SQLite.

**Database Schema (SQLite)**
- `entities`:
  - id, entity, data (JSON string), crm_createdon, crm_modifiedon, local_modifiedon.
  - bitrix_id, bitrix_last_sync, bitrix_entity, bitrix_type_id, bitrix_url.
- `entity_references`:
  - Extracted references: from_entity, from_id, field, to_entity, to_id, to_name, local_modifiedon.
- `notes`:
  - id, parent_entity, parent_id, subject, text, crm_createdon, crm_modifiedon, local_modifiedon.
- `bitrix_field_map`:
  - our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field, bitrix_field_type, created_utc, updated_utc.
  - Stores exact UF codes for SPA fields, e.g., `UF_CRM_16_OLD_ID`, `UF_CRM_16_STATECODE`.
- `bitrix_types`:
  - logical, code, title, type_id, created_utc, updated_utc (SPA catalog and IDs).
- `bitrix_enum_options`:
  - our_entity, source_field, bitrix_entity, bitrix_type_id, bitrix_field, crm_value, label, bitrix_enum_id, created_utc, updated_utc.
  - Maps Dynamics numeric enum values to Bitrix enum option IDs.

**Data Model Details**
- `entities`**: one row per CRM record, across all entity types.
  - `id`: CRM GUID (primary key).
  - `entity`: logical name (e.g., `account`, `contact`, `incident`, `new_urzdzenie`).
  - `data`: original JSON for the row (flattened as a string).
  - `crm_createdon` / `crm_modifiedon`: timestamps from the source JSON.
  - `local_modifiedon`: timestamp when the DB row was last changed.
  - `bitrix_id` / `bitrix_last_sync`: placeholders for Bitrix mapping (unused yet).
- `entity_references`**: flexible link table for any `*id` field where the JSON value is an object with `{id, logicalName, name}`.
  - One row per reference field, unique by `(from_entity, from_id, field)`.
- `notes`**: notes attached to parent records.
  - Supports files like `notes_account_*.json`, `notes_incident_*.json`, etc.
- `bitrix_field_map`:
  - Purpose: central map for translating Dynamics attributes to Bitrix fields.
  - Keys: `our_entity` + `source_field` (unique).
  - Important: `bitrix_field` stores the exact Bitrix UF code for SPA (e.g., `UF_CRM_<typeId>_DESCRIPTION`). For Company/Contact it stores the user field code (e.g., `UF_CRM_OLD_ID`).
  - Usage: build Bitrix payloads by looking up each Dynamics field’s UF code and field type.
- `bitrix_types`:
  - Purpose: cache SPA metadata to avoid listing types repeatedly.
  - Fields: `logical` (e.g., `incident`), `code` (Bitrix symbolic code), `type_id` (Bitrix SPA id), `title` (Bitrix name).
  - Usage: `type_id` is required to compute SPA UF codes (`UF_CRM_<typeId>_*`) and to call SPA item APIs.
- `bitrix_enum_options`:
  - Purpose: translate Dynamics integer codes to Bitrix enum option IDs for SPA list fields.
  - Keys: `our_entity`, `source_field`, `crm_value` (unique).
  - Fields: `label` (human label in Bitrix), `bitrix_enum_id` (the option id to send in payloads), `bitrix_field` (exact UF code).
  - Usage: when syncing, convert a Dynamics enum value (e.g., `statecode=1`) using a lookup into this table, then set `fields[UF_CODE] = bitrix_enum_id` in Bitrix.

**Where Mappings Live**
- SPA Incident fields:
  - Old ID/time fields: `bitrix_field_map.bitrix_field` = `UF_CRM_<incidentTypeId>_OLD_*`.
  - Text: `UF_CRM_<incidentTypeId>_TICKETNUMBER`, `UF_CRM_<incidentTypeId>_DESCRIPTION`.
  - Enums: `UF_CRM_<incidentTypeId>_STATECODE`, `UF_CRM_<incidentTypeId>_CASETYPECODE`, `UF_CRM_<incidentTypeId>_INCIDENTSTAGECODE`.
- Company/Contact old_* fields: `UF_CRM_OLD_*` on those entities.

**Bitrix API Methods Used**
- SPA types:
  - `crm.type.list` — list SPA types; used to find `id`/`entityTypeId` by `code`.
  - `crm.type.add` — create SPA type if missing.
- SPA user fields (recommended path):
  - `userfieldconfig.list` — list fields for `moduleId: 'crm'` and `entityId: 'CRM_<typeId>'`.
  - `userfieldconfig.add` — create fields; for enumerations, pass `field.enum` array.
- Company/Contact user fields:
  - `crm.company.userfield.list` / `crm.company.userfield.add`.
  - `crm.contact.userfield.list` / `crm.contact.userfield.add`.

**How To Query for Context (SQLite)**
- Find SPA type IDs:
  - `SELECT logical, type_id FROM bitrix_types ORDER BY logical;`
- Find Incident UF codes for fields:
  - `SELECT source_field, bitrix_field FROM bitrix_field_map WHERE our_entity='incident' ORDER BY source_field;`
- Map a Dynamics enum value to Bitrix option ID (example: Incident statecode = 1):
  - `SELECT bitrix_enum_id FROM bitrix_enum_options WHERE our_entity='incident' AND source_field='statecode' AND crm_value='1';`
- Inspect raw Incident rows loaded from Dynamics:
  - `SELECT id, json_extract(data, '$.title') AS title, json_extract(data, '$.ticketnumber') AS ticket, crm_createdon FROM entities WHERE entity='incident' LIMIT 50;`
- See which entities are mapped to SPA vs core CRM:
  - `SELECT entity, bitrix_entity, bitrix_type_id, COUNT(*) FROM entities GROUP BY 1,2,3 ORDER BY 1;`

**Incident Enumerations (Dynamics → Bitrix)**
- `statecode`: 0 Active, 1 Inactive
- `casetypecode`: 1 Question, 2 Problem, 3 Request, 200000 Waranty, 200001 Paid repair, 200002 RMA, 200003 Return from lease
- `incidentstagecode`: 1 Waiting for accounting, 100000003 waiting for shipment (client), 100000010 waiting for shipment (provider), 100000011 Waiting fo Customer Office, 100000001 device repair (client), 100000013 Preparing device (client), 100000009 remote repair (client), 100000008 Waiting for shipment send (provider), 100000007 Waiting for repair (provider), 100000000 sent back (closing), 100000002 RMA: return from provider, 100000004 Repaired (don't need shipment), 100000006 to storage (closing), 100000012 Resolved (closing), 100000005 Needs decision

**What’s Already Done**
- Created/ensured Incident SPA and cached its `type_id` in `bitrix_types`.
- Created user fields for Company/Contact and Incident (ticketnumber, description) and all Incident enumerations.
- Stored full UF codes in `bitrix_field_map` (SPA fields).
- Cached enum option IDs in `bitrix_enum_options` for all Incident enumerations.

**Next Steps**
- Incident sync (create/update):
  - Use `bitrix_field_map` to construct payloads with exact UF codes.
  - Convert Dynamics enum values using `bitrix_enum_options` to Bitrix option IDs.
  - Map core attributes: title, description, ticketnumber, created/modified timestamps (to OLD_* fields), and state.
  - Handle client binding (Company/Contact) using existing entities and Bitrix IDs; create missing companies/contacts if needed.
- Relationships and lookups:
  - Finalize how to represent Dynamics links (e.g., `customerid`, `accountid`, `contactid`, `responsiblecontactid`) in Bitrix (use native client binding where possible; otherwise additional fields or references).
- Idempotency and delta sync:
  - Respect `bitrix_id` and `bitrix_last_sync`; update only changed items based on timestamps.
- Field coverage:
  - Review remaining Incident attributes (e.g., ownerid) and add fields or mapping strategy as needed.
- Verification tools:
  - Add a small `scripts/verify_incident_setup.py` to print SPA type, UF codes, and enum options; optionally sample-create one Incident for validation.

**Gotchas / Tips**
- Bitrix rate limits: the client applies a ~0.6s gap; batch when possible.
- UF code format: `UF_CRM_<typeId>_<UPPERCASE_CODE>`, <= 50 chars.
- For SPA fields, prefer `userfieldconfig.add/list` as per Bitrix docs.
- Enumeration multiplicity cannot be changed after creation.
- Store timestamps in UTC ISO (`YYYY-MM-DDTHH:MM:SSZ`).

**Importer behavior**
- Reads all `*.json` in `--json-dir`.
- For entity files, uses `logicalName` from payload (or filename prefix) for `entity`.
- Upserts rows:
  - Inserts when `id` not present.
  - Updates only if incoming `crm_modifiedon` is newer than stored, or payload differs when no `modifiedon` is provided.
  - Always updates references for fields whose JSON values look like lookup objects.
- Notes are upserted by `NoteId` with the same newer-modified rule.
- Handles UTF-8 and UTF-8 with BOM JSON files.

**Scripts & Commands**
- Ensure setup and mappings:
  - `BITRIX_WEBHOOK_URL=... python scripts/setup_bitrix.py`
  - What it does: ensures SPA types exist; adds Company/Contact user fields; adds Incident SPA fields including enumerations; upserts `bitrix_field_map`; caches enum option IDs in `bitrix_enum_options`; caches SPA types in `bitrix_types`.
- Import Dynamics JSON into SQLite:
  - Example (Linux/WSL): `python app.py --json-dir /mnt/c/Users/.../output --db ./sync.db`
  - Example (Windows): `python app.py --json-dir C:\\Users\\...\\output --db .\\sync.db`
  - Behavior: upserts by ID, compares `crm_modifiedon` and payload to decide updates; extracts `*id` lookups into `entity_references`; handles notes via `notes_*` JSON files.
- Inspect mappings:
  - `sqlite3 sync.db "SELECT * FROM bitrix_field_map WHERE our_entity='incident'"`
- Inspect enum options:
  - `sqlite3 sync.db "SELECT source_field, crm_value, label, bitrix_enum_id FROM bitrix_enum_options WHERE our_entity='incident' ORDER BY source_field, crm_value"`
- Verify Incident setup (DB-only or with Bitrix):
  - DB only: `python scripts/verify_incident_setup.py --db ./sync.db`
  - DB + remote: `BITRIX_WEBHOOK_URL=... python scripts/verify_incident_setup.py --verify-bitrix`
  - What it does: prints UF codes mapped for Incident, prints enum mappings from DB, and optionally confirms presence/type/options via `userfieldconfig.list` in Bitrix.
