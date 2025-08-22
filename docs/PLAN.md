**Purpose**
- Living task list and progress log for Dynamics → Bitrix sync work.
- Update this file whenever planning or completing tasks.

**How To Use**
- When you start a new task, add it under Open Tasks with a short description.
- When you finish a task, move it to Completed with a brief note/date.
- If you discover new work, add it to Backlog or Open Tasks.

**Open Tasks**
- Implement Incident create/update sync:
  - Build payloads using exact UF codes from `bitrix_field_map`.
  - Convert Dynamics enum values via `bitrix_enum_options` to Bitrix option IDs.
  - Map core attributes: title, description, ticketnumber, created/modified (to OLD_*), and state.
 - Map relationships/lookups:
  - Company/Contact client binding via Bitrix core fields (`companyId`, `contactId`).
  - SPA↔SPA links using `crm.item.link.add`/`list` (no integer UF fields).
  - Owner/responsible user mapping (Bitrix `assignedById` or dedicated mapping).
- Delta sync strategy using `entities.local_modifiedon` and `bitrix_last_sync`.
- Field coverage for Incident:
  - Review remaining attributes (e.g., `ownerid`) and add fields or mapping strategy as needed.
- Reconcile existing enums if Bitrix differs (add/update missing options).
- Add optional sample-creation step in verification to create a test Incident (guarded flag).

**Completed**
- Ensure Incident SPA exists and cache `type_id` in `bitrix_types`.
- Create Company/Contact old_* user fields.
- Create Incident SPA fields: `TICKETNUMBER`, `DESCRIPTION`.
- Create Incident enumerations: `STATECODE`, `CASETYPECODE`, `INCIDENTSTAGECODE` with options.
- Store exact UF codes in `bitrix_field_map` for SPA fields.
- Persist enum option IDs in `bitrix_enum_options`.
- Add verification helper `scripts/verify_incident_setup.py`.
- Restructure docs: `README.md` links to `docs/RESUME.md`.
 - Enable SPA type flags (`isUseInUserfieldEnabled`, categories/stages) and map core bindings (`companyId`, `contactId`).
 - Fix Incident relationship fields: set correct CRM entity settings (CONTACT and DYNAMIC_<typeId>), not default LEAD.

**Backlog / Ideas**
- Support additional SPA entities beyond Incident (e.g., devices, SIMs, service orders).
- Error handling/logging improvements and retry/backoff tuning.
- Small CLI to dump mappings and generate Bitrix payloads from a sample entity.
- Unit tests for mapping utilities (where feasible without network).

**Conventions**
- Always store exact UF codes in mappings (e.g., `UF_CRM_<typeId>_FIELD`).
- For SPA fields, use `userfieldconfig.add/list` to create and read fields/options.
- Keep DB changes minimal and consistent; prefer additive migrations.
- Update this PLAN.md when work begins/ends; keep a clear history.
