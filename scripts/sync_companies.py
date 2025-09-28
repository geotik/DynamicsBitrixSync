from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Dict, Any, Optional, Tuple, List

# Ensure project root on sys.path when running this script directly
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dynamics_sync.db import get_connection, init_schema
from dynamics_sync.bitrix import BitrixClient, BitrixError


def now_iso() -> str:
    import datetime

    return (
        datetime.datetime.utcnow()
        .replace(tzinfo=datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def load_company_uf_map(conn: sqlite3.Connection) -> Dict[str, str]:
    """Return mapping for company old_* fields from bitrix_field_map.

    Keys expected: id, createdon, modifiedon (as stored for 'account').
    Values are exact UF codes like UF_CRM_OLD_ID.
    """
    rows = conn.execute(
        """
        SELECT source_field, bitrix_field
          FROM bitrix_field_map
         WHERE our_entity='account'
        """
    ).fetchall()
    return {src: uf for (src, uf) in rows}


def fetch_refs(conn: sqlite3.Connection, from_id: str) -> Dict[str, Tuple[str, str]]:
    refs: Dict[str, Tuple[str, str]] = {}
    rows = conn.execute(
        """
        SELECT field, to_entity, to_id
          FROM entity_references
         WHERE from_entity='account' AND from_id=?
        """,
        (from_id,),
    ).fetchall()
    for field, to_entity, to_id in rows:
        refs[field] = (to_entity, to_id)
    return refs


def get_company_title(data: Dict[str, Any]) -> Optional[str]:
    # Prefer 'name' as seen in Dynamics payloads for account
    for k in ("name", "Name", "accountname", "AccountName"):
        if k in data and isinstance(data[k], str) and data[k].strip():
            return data[k].strip()
    # Try generic top-level label if present
    for k in data:
        if k.lower() in ("name", "accountname") and isinstance(data[k], str):
            return data[k].strip()
    return None


def find_company_by_old_id(bx: BitrixClient, uf_old_id: str, old_id: str) -> Optional[int]:
    try:
        res = bx.call(
            "crm.company.list",
            {
                "filter": {uf_old_id: old_id},
                "select": ["ID", uf_old_id, "TITLE"],
                "start": 0,
            },
        )
        if isinstance(res, dict):
            items = res.get("items") or res.get("result") or []
        else:
            items = res or []
        if items:
            it0 = items[0]
            cid = it0.get("ID") or it0.get("id")
            return int(cid) if cid is not None else None
    except BitrixError:
        return None
    return None


def add_or_update_company(
    bx: BitrixClient,
    *,
    title: str,
    old_id: str,
    uf_map: Dict[str, str],
    createdon: Optional[str],
    modifiedon: Optional[str],
    builtins: Dict[str, Any],
    existing_id: Optional[int],
) -> int:
    fields: Dict[str, Any] = {"TITLE": title}
    # Map old_* UFs
    if uf_map.get("id"):
        fields[uf_map["id"]] = old_id
    if createdon and uf_map.get("createdon"):
        fields[uf_map["createdon"]] = createdon
    if modifiedon and uf_map.get("modifiedon"):
        fields[uf_map["modifiedon"]] = modifiedon
    # Built-in fields
    fields.update(builtins)

    if existing_id:
        bx.call("crm.company.update", {"id": int(existing_id), "fields": fields})
        return int(existing_id)
    company_id = bx.call("crm.company.add", {"fields": fields, "params": {"REGISTER_SONET_EVENT": "N"}})
    # Response may be {"result": <id>} via wrapper
    if isinstance(company_id, dict):
        company_id = company_id.get("result") or company_id.get("ID") or company_id.get("id")
    return int(company_id)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync Accounts (Companies) from SQLite to Bitrix")
    ap.add_argument("--db", default=os.getenv("DB_PATH", "./sync.db"), help="SQLite DB path")
    ap.add_argument("--limit", type=int, default=500, help="Max companies to process this run")
    ap.add_argument("--skip", type=int, default=0, help="Skip this many rows (use with ORDER BY id to resume)")
    ap.add_argument("--name", help="Case-insensitive substring to match company name from export (filters candidates)")
    ap.add_argument("--only-missing", action="store_true", help="Only create records with no bitrix_id (default)")
    ap.add_argument("--include-updates", action="store_true", help="Also update records that already have bitrix_id")
    ap.add_argument("--dry-run", action="store_true", help="Do not write to Bitrix, just print actions")
    args = ap.parse_args(argv)

    webhook = os.getenv("BITRIX_WEBHOOK_URL")
    if not webhook:
        print("Set BITRIX_WEBHOOK_URL to your Bitrix incoming webhook base URL")
        return 2

    conn = get_connection(Path(args.db))
    init_schema(conn)
    bx = BitrixClient(webhook)

    # Cache for Bitrix crm.status items: maps entity ('INDUSTRY'/'COMPANY_TYPE')
    # numeric ID (as string) -> STATUS_ID (code expected by CRM)
    status_id_to_code: Dict[str, Dict[str, str]] = {"INDUSTRY": {}, "COMPANY_TYPE": {}, "CONTACT_TYPE": {}}

    def load_status_cache(entity_id: str) -> None:
        try:
            res = bx.call("crm.status.list", {"filter": {"ENTITY_ID": entity_id}})
            items = res.get("result") if isinstance(res, dict) else res
            if isinstance(items, list):
                status_id_to_code[entity_id] = {str(it.get("ID")): str(it.get("STATUS_ID")) for it in items if it.get("ID") and it.get("STATUS_ID")}
        except Exception:
            # Leave empty; mappings below will be skipped if cache missing
            status_id_to_code[entity_id] = {}

    # Preload caches once per run (cheap and avoids per-row calls)
    load_status_cache("INDUSTRY")
    load_status_cache("COMPANY_TYPE")
    load_status_cache("CONTACT_TYPE")

    uf_map = load_company_uf_map(conn)
    if not uf_map:
        print("[warn] No company UF mappings found in bitrix_field_map; trying default UF codes (UF_CRM_OLD_*)")
        # Fallback to common default codes if operator created them with standard names
        uf_map = {
            "id": "UF_CRM_OLD_ID",
            "createdon": "UF_CRM_OLD_CREATEDON",
            "modifiedon": "UF_CRM_OLD_MODIFIEDON",
        }

    # Build query
    where = ["entity='account'"]
    if args.only_missing and not args.include_updates:
        where.append("(bitrix_id IS NULL OR bitrix_id='')")
    params = []
    if args.name:
        where.append("data LIKE ?")
        params.append(f"%{args.name}%")
    sql = f"SELECT id, data, crm_createdon, crm_modifiedon, bitrix_id FROM entities WHERE {' AND '.join(where)} ORDER BY id LIMIT ? OFFSET ?"
    params.extend([args.limit, args.skip])
    rows = conn.execute(sql, tuple(params)).fetchall()
    print(f"[info] Loaded {len(rows)} account rows to process")

    # Owner GUID -> Bitrix user id mapping (fallback to 1)
    OWNER_MAP: Dict[str, int] = {
        "673CECAE-E04D-E811-962B-00155D02140B": 4,
        "78414356-99E0-EB11-9F03-00155DB26A0C": 22,
        "2D2D54C8-18C6-E811-B90D-00155DB2200A": 42,
        "C298A1E9-71E7-E511-9358-00155DB23A09": 44,
        "EB75A02D-3325-ED11-AA18-00155DB26A0C": 50,
        "95BF7D7D-70E2-EC11-AA18-00155DB26A0C": 56,
        "766CCD6E-BFE8-ED11-8277-00155DB26A0C": 98,
        "0CF3B369-7720-EF11-89E1-00155DB26A0C": 100,
        "B581BBD9-7CCC-EF11-9E41-00155DB26A0C": 108,
        "5B74C34E-483D-F011-9E41-00155DB26A0C": 110,
        "B241A093-8EE0-EB11-9F03-00155DB26A0C": 38,
        "83A190C3-3317-E811-B504-00155D02140B": 112,
    }
    # Industry mapping CRM id -> Bitrix status numeric ID (will convert to STATUS_ID via cache)
    INDUSTRY_MAP: Dict[str, int] = {
        "100000002": 79,
        "100000001": 206,
        "1": 69,
        "7": 69,
        "20": 226,
        "24": 232,
        "30": 75,
        "49": 73,
        "50": 510,
        "53": 89,
        "74": 81,
        "100000000": 208,
        "78": 208,
        "100000003": 83,
    }

    processed = created = updated = 0
    for rid, data_json, crm_createdon, crm_modifiedon, bitrix_id in rows:
        processed += 1
        try:
            data = json.loads(data_json)
        except Exception:
            data = {}
        title = get_company_title(data) or f"Account {rid}"
        if args.name:
            tcmp = title.lower()
            if args.name.lower() not in tcmp:
                # Skip non-matching rows when name filter is set
                continue
        existing_id = int(bitrix_id) if bitrix_id and str(bitrix_id).isdigit() else None
        # If no existing id, try find by UF old_id if available
        if existing_id is None and uf_map.get("id"):
            try:
                found = find_company_by_old_id(bx, uf_map["id"], rid)
            except Exception:
                found = None
            if found:
                existing_id = found

        # Build built-in fields
        builtins: Dict[str, Any] = {}
        # Emails (primary + additional) with validation
        def is_valid_email(val: str) -> bool:
            import re
            pat = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
            return bool(pat.match(val))

        emails: List[Dict[str, str]] = []
        for k in ("emailaddress1", "emailaddress2", "emailaddress3"):
            ev = data.get(k)
            if isinstance(ev, str) and ev.strip():
                v = ev.strip()
                if is_valid_email(v):
                    emails.append({"VALUE": v, "VALUE_TYPE": "WORK"})
                else:
                    # Skip invalid email; Bitrix rejects bad addresses in EMAIL collection
                    pass
        if emails:
            builtins["EMAIL"] = emails
        # Phones
        phone = data.get("telephone1")
        if isinstance(phone, str) and phone.strip():
            builtins["PHONE"] = [{"VALUE": phone.strip(), "VALUE_TYPE": "WORK"}]
        # Owner -> ASSIGNED_BY_ID
        owner = data.get("ownerid")
        if isinstance(owner, dict):
            og = owner.get("id")
        else:
            og = owner
        if isinstance(og, str) and og:
            builtins["ASSIGNED_BY_ID"] = int(OWNER_MAP.get(og.upper(), 1))
        else:
            builtins["ASSIGNED_BY_ID"] = 1
        # Industry (Dynamics industrycode -> Bitrix INDUSTRY). Map to Bitrix STATUS_ID via cache
        ic = data.get("industrycode")
        if ic is not None:
            key = str(ic).replace(" ", "")
            if key in INDUSTRY_MAP:
                bx_numeric_id = str(INDUSTRY_MAP[key])
                bx_status_code = status_id_to_code.get("INDUSTRY", {}).get(bx_numeric_id)
                # Prefer STATUS_ID if available; otherwise fall back to numeric id string
                builtins["INDUSTRY"] = bx_status_code or bx_numeric_id
        # Relation type (customertypecode) -> UF_CRM_1679656033 using CONTACT_TYPE crm status list
        # Map Dynamics customertypecode -> Bitrix CONTACT_TYPE numeric ID, then resolve to STATUS_ID
        RELTYPE_MAP: Dict[str, str] = {
            "12": "536",
            "100000006": "272",
            "5": "524",
            "100000004": "526",
            "200000": "528",
            "1": "530",
            "7": "532",
            "10": "534",
        }
        ct = data.get("customertypecode")
        if ct is not None:
            key = str(ct).replace(" ", "")
            if key in RELTYPE_MAP:
                bx_numeric_id = RELTYPE_MAP[key]
                bx_status_code = status_id_to_code.get("CONTACT_TYPE", {}).get(str(bx_numeric_id))
                # Will set as custom UF below (UF_CRM_1679656033)
                builtins["__RELTYPE_STATUS_CODE__"] = bx_status_code or str(bx_numeric_id)
        # Address
        if isinstance(data.get("address1_line1"), str) and data.get("address1_line1").strip():
            builtins["ADDRESS"] = data.get("address1_line1").strip()
        if isinstance(data.get("address1_line2"), str) and data.get("address1_line2").strip():
            builtins["ADDRESS_2"] = data.get("address1_line2").strip()
        if isinstance(data.get("address1_line3"), str) and data.get("address1_line3").strip():
            # append to ADDRESS_2 if present
            builtins["ADDRESS_2"] = (
                (builtins.get("ADDRESS_2") + "\n" if builtins.get("ADDRESS_2") else "")
                + data.get("address1_line3").strip()
            )
        if isinstance(data.get("address1_city"), str) and data.get("address1_city").strip():
            builtins["ADDRESS_CITY"] = data.get("address1_city").strip()
        if isinstance(data.get("address1_stateorprovince"), str) and data.get("address1_stateorprovince").strip():
            builtins["ADDRESS_REGION"] = data.get("address1_stateorprovince").strip()
        if isinstance(data.get("address1_country"), str) and data.get("address1_country").strip():
            builtins["ADDRESS_COUNTRY"] = data.get("address1_country").strip()
        if isinstance(data.get("address1_postalcode"), str) and data.get("address1_postalcode").strip():
            builtins["ADDRESS_POSTAL_CODE"] = data.get("address1_postalcode").strip()

        if args.dry_run:
            print(f"[dry] {'update' if existing_id else 'create'} Company title='{title}' old_id={rid} builtins={list(builtins.keys())}")
            # Still preview UFs planned below
            # Skip write
            continue

        try:
            new_id = add_or_update_company(
                bx,
                title=title,
                old_id=rid,
                uf_map=uf_map,
                createdon=crm_createdon,
                modifiedon=crm_modifiedon,
                builtins=builtins,
                existing_id=existing_id,
            )
        except BitrixError as e:
            # Include context so operator can resume with --skip
            em_vals = [it["VALUE"] for it in builtins.get("EMAIL", [])] if isinstance(builtins.get("EMAIL"), list) else []
            print(f"[error] Company add/update failed: old_id={rid} title='{title}' emails={em_vals} err={e}")
            continue
        if existing_id:
            updated += 1
        else:
            created += 1
        # Persist mapping back into DB
        conn.execute(
            """
            UPDATE entities
               SET bitrix_id=?, bitrix_entity='company', bitrix_type_id=NULL, bitrix_last_sync=?
             WHERE id=?
            """,
            (str(new_id), now_iso(), rid),
        )

        # After create/update, handle primary contact link and custom UFs requiring resolved references
        refs = fetch_refs(conn, rid)
        # Primary contact link (best effort)
        if "primarycontactid" in refs:
            to_entity, to_id = refs["primarycontactid"]
            if to_entity == "contact":
                row = conn.execute(
                    "SELECT bitrix_id FROM entities WHERE entity='contact' AND id=? AND bitrix_id IS NOT NULL",
                    (to_id,),
                ).fetchone()
                if row and row[0]:
                    try:
                        try:
                            bx.call(
                                "crm.company.contact.add",
                                {
                                    "fields": {
                                        "COMPANY_ID": int(new_id),
                                        "CONTACT_ID": int(row[0]),
                                        "IS_PRIMARY": "Y",
                                    }
                                },
                            )
                        except BitrixError:
                            # Fallback without IS_PRIMARY if API version doesn't support it
                            bx.call(
                                "crm.company.contact.add",
                                {
                                    "fields": {
                                        "COMPANY_ID": int(new_id),
                                        "CONTACT_ID": int(row[0]),
                                    }
                                },
                            )
                    except BitrixError:
                        pass

        # Custom UFs by fixed codes provided
        uf_values: Dict[str, Any] = {}
        # State boolean mapping: statecode 0->Y, 1->N
        if data.get("statecode") is not None:
            try:
                sc = int(str(data.get("statecode")).strip())
            except Exception:
                sc = None
            if sc is not None:
                uf_values["UF_CRM_1751282317"] = "Y" if sc == 0 else "N"
        # Created/Modified by (names) -> OLD_* name UFs
        createdby = data.get("createdby")
        if isinstance(createdby, dict):
            name = createdby.get("name")
            if isinstance(name, str) and name.strip():
                uf_values["UF_CRM_OLD_CREATEDBY_NAME"] = name.strip()
        modifiedby = data.get("modifiedby")
        if isinstance(modifiedby, dict):
            name = modifiedby.get("name")
            if isinstance(name, str) and name.strip():
                uf_values["UF_CRM_OLD_MODIFIEDBY_NAME"] = name.strip()
        # Relation type mapped via CONTACT_TYPE status list into custom UF
        rel_status_code = builtins.pop("__RELTYPE_STATUS_CODE__", None)
        if rel_status_code:
            uf_values["UF_CRM_1679656033"] = rel_status_code
        # Parent account UF relation (company)
        if "parentaccountid" in refs:
            to_entity, to_id = refs["parentaccountid"]
            if to_entity in ("account", "company"):
                prow = conn.execute(
                    "SELECT bitrix_id FROM entities WHERE entity='account' AND id=? AND bitrix_id IS NOT NULL",
                    (to_id,),
                ).fetchone()
                if prow and prow[0]:
                    uf_values["UF_CRM_1751278862"] = f"CO_{int(prow[0])}"
        # Representatives UF (multiple contacts) new_reprezentant_1/2 share same UF
        rep_codes = []
        for k in ("new_reprezentant_1", "new_reprezentant_2"):
            if k in refs and refs[k][0] == "contact":
                crow = conn.execute(
                    "SELECT bitrix_id FROM entities WHERE entity='contact' AND id=? AND bitrix_id IS NOT NULL",
                    (refs[k][1],),
                ).fetchone()
                if crow and crow[0]:
                    rep_codes.append(f"C_{int(crow[0])}")
        if rep_codes:
            uf_values["UF_CRM_1751281842"] = rep_codes
        # Subiekt symbol
        if isinstance(data.get("new_subiekt_symbol"), str) and data.get("new_subiekt_symbol").strip():
            uf_values["UF_CRM_1751281677"] = data.get("new_subiekt_symbol").strip()
        # Pesel (string UF per spec)
        if isinstance(data.get("new_pesel"), (str, int)) and str(data.get("new_pesel")).strip():
            uf_values["UF_CRM_1758879594"] = str(data.get("new_pesel")).strip()
        # Identification number
        if isinstance(data.get("new_nrdowodu"), str) and data.get("new_nrdowodu").strip():
            uf_values["UF_CRM_1758879606"] = data.get("new_nrdowodu").strip()
        # Authorized person
        if isinstance(data.get("new_imiinazwiskoosobyupowanionejumowa"), str) and data.get("new_imiinazwiskoosobyupowanionejumowa").strip():
            uf_values["UF_CRM_1758879637"] = data.get("new_imiinazwiskoosobyupowanionejumowa").strip()
        # Email for invoices
        if isinstance(data.get("new_email_do_faktur"), str) and data.get("new_email_do_faktur").strip():
            uf_values["UF_CRM_1758879649"] = data.get("new_email_do_faktur").strip()
        # REGON
        if data.get("new_regon") is not None:
            try:
                uf_values["UF_CRM_1751281612"] = int(data.get("new_regon"))
            except Exception:
                pass
        # NIP (number in Bitrix). Preserve digits as string without casting to float to avoid formatting
        if data.get("new_nrnip") is not None:
            val = str(data.get("new_nrnip")).strip()
            if val:
                uf_values["UF_CRM_1758281597"] = val
        # Bank account (enum-like numeric from Dynamics -> label string in Bitrix UF)
        bank_raw = data.get("new_konto_bankowe")
        if bank_raw is not None:
            bank_key = str(bank_raw).replace(" ", "").strip()
            BANK_MAP = {
                "100000000": "mBank",
                "100000001": "PKO",
            }
            if bank_key in BANK_MAP:
                uf_values["UF_CRM_1751281716"] = BANK_MAP[bank_key]
            elif isinstance(bank_raw, str) and bank_raw.strip():
                # If already string, pass it through
                uf_values["UF_CRM_1751281716"] = bank_raw.strip()
        # Invoice sending prefs
        if data.get("new_fakturamailem") is not None:
            uf_values["UF_CRM_1751281647"] = "Y" if str(data.get("new_fakturamailem")).strip().lower() in ("1","y","yes","true","t") else "N"
        if data.get("new_fakturalistempoleconym") is not None:
            uf_values["UF_CRM_1751281658"] = "Y" if str(data.get("new_fakturalistempoleconym")).strip().lower() in ("1","y","yes","true","t") else "N"

        if uf_values:
            try:
                bx.call("crm.company.update", {"id": int(new_id), "fields": uf_values})
            except BitrixError as e:
                print(f"[warn] Failed to set custom UFs for company {new_id}: {e}")

    conn.commit()
    print(f"[done] Companies processed={processed}, created={created}, updated={updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
