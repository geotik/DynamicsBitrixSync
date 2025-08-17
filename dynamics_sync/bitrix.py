from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

import urllib.request
import urllib.error


class BitrixError(RuntimeError):
    pass


class BitrixClient:
    """Minimal Bitrix24 REST client using an incoming webhook URL or OAuth endpoint.

    Prefer setting BITRIX_WEBHOOK_URL env var, e.g.:
    https://<domain>.bitrix24.com/rest/<user_id>/<webhook_token>/
    """

    def __init__(self, base_url: Optional[str] = None):
        self.base_url = (base_url or os.getenv("BITRIX_WEBHOOK_URL") or "").rstrip("/") + "/"
        if not self.base_url.startswith("http"):
            raise ValueError("Configure BITRIX_WEBHOOK_URL with your incoming webhook base URL")
        # simple client-side rate limit: max ~2 req/sec => 600ms gap
        self._min_interval_sec = float(os.getenv("BITRIX_RATE_LIMIT_SEC", "0.6"))
        self._last_call_ts: float | None = None

    def call(self, method: str, params: Dict[str, Any] | None = None) -> Any:
        import time

        import time
        url = self.base_url + method
        data = json.dumps(params or {}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        attempts = 0
        while True:
            attempts += 1
            # rate limiting
            if self._last_call_ts is not None:
                delta = time.time() - self._last_call_ts
                if delta < self._min_interval_sec:
                    time.sleep(self._min_interval_sec - delta)
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    self._last_call_ts = time.time()
            except urllib.error.HTTPError as e:
                body = e.read().decode('utf-8', 'ignore')
                if e.code in (429, 401) and 'QUERY_LIMIT_EXCEEDED' in body and attempts < 5:
                    time.sleep(min(1.0 * attempts, 5.0))
                    continue
                raise BitrixError(f"HTTP {e.code} calling {method}: {body}") from e
            except urllib.error.URLError as e:
                if attempts < 3:
                    time.sleep(1.0 * attempts)
                    continue
                raise BitrixError(f"Network error calling {method}: {e}") from e

            if isinstance(payload, dict) and payload.get("error"):
                err = payload.get('error')
                if err == 'QUERY_LIMIT_EXCEEDED' and attempts < 5:
                    time.sleep(min(1.0 * attempts, 5.0))
                    continue
                raise BitrixError(f"Bitrix error {err}: {payload.get('error_description')}")
            return payload.get("result", payload)

    # ---------------- Batch support ----------------
    @staticmethod
    def _flatten_params(prefix: str, value: Any, out: Dict[str, str]):
        from urllib.parse import quote_plus
        if isinstance(value, dict):
            for k, v in value.items():
                BitrixClient._flatten_params(f"{prefix}[{k}]", v, out)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                BitrixClient._flatten_params(f"{prefix}[{i}]", v, out)
        elif value is None:
            out[prefix] = ""
        else:
            out[prefix] = str(value)

    @staticmethod
    def build_cmd(method: str, params: Dict[str, Any] | None = None) -> str:
        """Build a batch command string like 'crm.company.add?fields[NAME]=...'."""
        if not params:
            return method
        flat: Dict[str, str] = {}
        for k, v in params.items():
            BitrixClient._flatten_params(k, v, flat)
        from urllib.parse import quote_plus
        query = "&".join(f"{quote_plus(k)}={quote_plus(v)}" for k, v in flat.items())
        return f"{method}?{query}"

    def batch(self, commands: Dict[str, str], halt: int = 0) -> Any:
        """Execute a batch of up to 50 commands. Values must be method strings with query params."""
        import time
        import math
        # Split into chunks of 50 to respect Bitrix limits
        keys = list(commands.keys())
        results = {}
        for i in range(0, len(keys), 50):
            chunk_keys = keys[i : i + 50]
            chunk_cmd = {k: commands[k] for k in chunk_keys}
            payload = {"halt": halt, "cmd": chunk_cmd}
            # Use same backoff as call
            attempts = 0
            while True:
                attempts += 1
                try:
                    res = self.call("batch", payload)
                    break
                except BitrixError as e:
                    msg = str(e)
                    if "QUERY_LIMIT_EXCEEDED" in msg and attempts < 6:
                        time.sleep(min(1.0 * attempts, 5.0))
                        continue
                    raise
            # Merge results; self.call returns the 'result' object for batch
            if isinstance(res, dict) and res.get("result"):
                results.update(res["result"])  # map of key -> per-call result
        return results

    def batch_raw(self, commands: Dict[str, str], halt: int = 0) -> list[dict]:
        """Execute batch in chunks and return raw inner results per chunk with keys: result, result_error, result_total."""
        import time
        keys = list(commands.keys())
        chunks = []
        for i in range(0, len(keys), 50):
            chunk_keys = keys[i : i + 50]
            chunk_cmd = {k: commands[k] for k in chunk_keys}
            payload = {"halt": halt, "cmd": chunk_cmd}
            attempts = 0
            while True:
                attempts += 1
                try:
                    res = self.call("batch", payload)
                    break
                except BitrixError as e:
                    msg = str(e)
                    if "QUERY_LIMIT_EXCEEDED" in msg and attempts < 6:
                        time.sleep(min(1.0 * attempts, 5.0))
                        continue
                    raise
            if isinstance(res, dict):
                chunks.append(res)
        return chunks

    # -------- Utilities to ensure types/fields exist --------

    # Company/Contact custom fields (user fields)
    def ensure_company_userfield(self, field_code: str, field_name: str, field_type: str, settings: dict | None = None) -> dict:
        return self._ensure_userfield(entity="crm.company", field_code=field_code, field_name=field_name, field_type=field_type, settings=settings)

    def ensure_contact_userfield(self, field_code: str, field_name: str, field_type: str, settings: dict | None = None) -> dict:
        return self._ensure_userfield(entity="crm.contact", field_code=field_code, field_name=field_name, field_type=field_type, settings=settings)

    def _ensure_userfield(self, entity: str, field_code: str, field_name: str, field_type: str, settings: dict | None) -> dict:
        # field_code is the Bitrix code (e.g., UF_CRM_XXXXXX) if known; if not, we try to create by passing FIELD_NAME and CODE
        # In practice Bitrix generates codes like UF_CRM_xxxxxx if CODE missing.
        # Get list and find by CODE
        existing = self.call(f"{entity}.userfield.list", {})
        for f in existing:
            if f.get("FIELD_NAME") == field_code or f.get("FIELD_NAME") == field_name or f.get("CODE") == field_code:
                return f
        params = {
            "FIELD_NAME": field_code,  # machine code
            "EDIT_FORM_LABEL": {"en": field_name, "ru": field_name, "pl": field_name},
            "LIST_COLUMN_LABEL": {"en": field_name},
            "LIST_FILTER_LABEL": {"en": field_name},
            "USER_TYPE_ID": field_type,
        }
        if settings:
            params["SETTINGS"] = settings
        created = self.call(f"{entity}.userfield.add", {"fields": params})
        return created

    # Smart Process Automation (dynamic entities)
    def ensure_spa_type(self, code: str, title: str) -> dict:
        # Requires plan that supports SPA. Returns the created/existing type with typeId
        types = self.call("crm.type.list", {})
        for t in types.get("types", types):
            if t.get("code") == code:
                return t
        created = self.call("crm.type.add", {"fields": {"code": code, "title": title}})
        return created

    def ensure_spa_userfield(self, type_id: int, code: str, name: str, field_type: str, multiple: bool = False, settings: dict | None = None) -> dict:
        existing = self.call("crm.item.userfield.list", {"entityTypeId": type_id})
        for f in existing:
            if f.get("fieldName") == code or f.get("code") == code:
                return f
        fields = {
            "entityTypeId": type_id,
            "userField": {
                "fieldName": code,
                "userTypeId": field_type,
                "sort": 100,
                "isMultiple": multiple,
                "editFormLabel": {"en": name},
            },
        }
        if settings:
            fields["userField"]["settings"] = settings
        return self.call("crm.item.userfield.add", fields)
