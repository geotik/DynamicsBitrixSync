**Dynamics → Bitrix Sync Workspace**

- Start here: see docs/RESUME.md for full status, data model, scripts, and step-by-step usage.
- Quick links:
  - Operations & current status: `docs/RESUME.md`
  - Work plan & progress: `docs/PLAN.md`
  - Agents guide: `AGENTS.md`
  - Setup Bitrix (fields/types) and mappings: `scripts/setup_bitrix.py`
  - Targeted setup scripts for faster runs:
    - SPA types only: `python scripts/setup_spa_types.py`
    - Company/Contact fields: `python scripts/setup_company_contact_fields.py`
    - Incident core fields + enums: `python scripts/setup_incident_fields.py`
    - Incident relation fields only: `python scripts/setup_incident_relations.py`
    - Device fields + relations: `python scripts/setup_device_fields.py`
    - Vehicle→Device relation: `python scripts/setup_vehicle_relations.py`
    - Vehicle fields: `python scripts/setup_vehicle_fields.py`
    - Model fields: `python scripts/setup_model_fields.py`
    - Serviceman fields: `python scripts/setup_serviceman_fields.py`
    - SIM Contract fields: `python scripts/setup_sim_contract_fields.py`
    - Monitoring Contract fields: `python scripts/setup_monitoring_contract_fields.py`
    - Service Order fields: `python scripts/setup_service_order_fields.py`
    - Application fields: `python scripts/setup_application_fields.py`
    - Orchestrated run with timing: `python scripts/setup_all.py --parts spa,incident_core,incident_relations`
  - Verify Incident setup in DB/Bitrix: `scripts/verify_incident_setup.py`

Quick start
- Import Dynamics JSON:
  - `python app.py --json-dir /path/to/output --db ./sync.db`
- Ensure Bitrix SPA and fields (requires `BITRIX_WEBHOOK_URL`):
  - `python scripts/setup_bitrix.py` (or run targeted scripts above)
- Verify Incident mappings/enums:
  - `python scripts/verify_incident_setup.py --db ./sync.db`
  - `BITRIX_WEBHOOK_URL=... python scripts/verify_incident_setup.py --verify-bitrix`

More details are in docs/RESUME.md.
