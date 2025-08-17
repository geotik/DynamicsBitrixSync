**Overview**

- **Goal:** Import Dynamics CRM 2011 JSON exports into a local SQLite database, preserving original (CRM) modified timestamps and modeling inter-entity references. This prepares the data for incremental sync to Bitrix24.

**Data Model**

- **`entities`**: one row per CRM record, across all entity types.
  - `id`: CRM GUID (primary key).
  - `entity`: logical name (e.g., `account`, `contact`, `incident`, `new_urzdzenie`).
  - `data`: original JSON for the row (flattened as a string).
  - `crm_createdon` / `crm_modifiedon`: timestamps from the source JSON.
  - `local_modifiedon`: timestamp when the DB row was last changed.
  - `bitrix_id` / `bitrix_last_sync`: placeholders for Bitrix mapping (unused yet).
- **`entity_references`**: flexible link table for any `*id` field where the JSON value is an object with `{id, logicalName, name}`.
  - One row per reference field, unique by `(from_entity, from_id, field)`.
- **`notes`**: notes attached to parent records.
  - Supports files like `notes_account_*.json`, `notes_incident_*.json`, etc.

This structure lets us avoid guessing per-entity schemas while enabling reference traversal and future Bitrix mapping.

**Importer behavior**

- Reads all `*.json` in `--json-dir`.
- For entity files, uses `logicalName` from payload (or filename prefix) for `entity`.
- Upserts rows:
  - Inserts when `id` not present.
  - Updates only if incoming `crm_modifiedon` is newer than stored, or payload differs when no `modifiedon` is provided.
  - Always updates references for fields whose JSON values look like lookup objects.
- Notes are upserted by `NoteId` with the same newer-modified rule.
- Handles UTF-8 and UTF-8 with BOM JSON files.

**Usage**

- Example path to your exports (Windows):
  - `C:\\Users\\RafalAleksandrzak\\Projects\\Geotik\\Playground\\Dynamics2011Connector\\bin\\Debug\\output`
  - Under WSL/Linux: `/mnt/c/Users/RafalAleksandrzak/Projects/Geotik/Playground/Dynamics2011Connector/bin/Debug/output`

- Run importer:
  - `python app.py --json-dir /mnt/c/.../output --db ./sync.db`

**Next steps**

- Add Bitrix24 sync routines using `bitrix_id` and `local_modifiedon` for deltas.
- Provide simple queries/reporting helpers (e.g., list unsynced entities by type).

**Bitrix24 Modeling**

- Core CRM entity types (Company, Contact, Deal, Lead, etc.) cannot be created arbitrarily via API. To model custom entities (e.g., `incident`, `new_urzdzenie`), use Smart Process Automation (SPA, aka dynamic entities). The REST API supports creating SPA types via `crm.type.add` and operating on records via `crm.item.*`.
- For Company/Contact, add custom fields (user fields) via `crm.company.userfield.add` and `crm.contact.userfield.add`. Bitrix user field codes are of the form `UF_CRM_XXXXXX` (Bitrix generates a code if none is supplied). These are what we store to map our old fields to Bitrix fields.
- This repo includes a minimal REST client in `dynamics_sync/bitrix.py` that can:
  - Ensure SPA types exist (`ensure_spa_type`).
  - Ensure user fields exist on SPA types (`ensure_spa_userfield`).
  - Ensure user fields exist on Company/Contact (`ensure_company_userfield`, `ensure_contact_userfield`).

**DB fields for Bitrix mapping**

- `entities.bitrix_entity`: target Bitrix entity code (`company`, `contact`, or `dynamic` for SPA).
- `entities.bitrix_type_id`: SPA typeId when using dynamic entities.
- `entities.bitrix_id`: Bitrix item ID for the created/linked record.
- `bitrix_field_map` table: maps our logical fields to Bitrix user fields:
  - `our_entity`, `source_field` → `bitrix_entity`, `bitrix_type_id`, `bitrix_field` (e.g., `UF_CRM_ABC123`), `bitrix_field_type`.

Configure an incoming webhook via `BITRIX_WEBHOOK_URL` to use the client.
