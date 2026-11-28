"""STUB of the `hindsight_client` package, for the M1a-0 spike only.

The twin image has no hindsight_client and no Hindsight server, so the real memory
plugin reports "unavailable" there. This stub lets the REAL plugin code run and
records which bank it addresses: every call is appended to
/opt/spike/logs/hindsight-stub.jsonl and also sent as an HTTP request to the
throwaway recorder (fake_hindsight.py) at the plugin's configured api_url, using
the real API's path shape. It proves which bank the plugin chose, nothing about
the real client or server.
"""
import asyncio
import json
import os
import urllib.request
from datetime import datetime, timezone
from types import SimpleNamespace

LOG = "/opt/spike/logs/hindsight-stub.jsonl"
__version__ = "0.0.0-spike-stub"


class Hindsight:
    def __init__(self, base_url=None, api_key=None, timeout=None, user_agent=None, **kw):
        self.base_url = (base_url or "").rstrip("/")
        self.operations = SimpleNamespace(
            get_operation_status=lambda **k: SimpleNamespace(status="completed"),
            retry_operation=lambda **k: SimpleNamespace(status="completed"))

    def _record(self, op, bank_id, detail):
        line = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "op": op,
                "bank_id": bank_id, "pid": os.getpid(), "detail": detail,
                "process_env_HINDSIGHT_BANK_ID": os.environ.get("HINDSIGHT_BANK_ID")}
        with open(LOG, "a") as fh:
            fh.write(json.dumps(line) + "\n")
        try:
            req = urllib.request.Request(
                "%s/v1/default/banks/%s/memories/%s" % (self.base_url, bank_id, op),
                data=json.dumps(detail).encode(), headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass

    async def arecall(self, bank_id=None, query=None, **kw):
        await asyncio.to_thread(self._record, "recall", bank_id, {"query": str(query)[:80]})
        return SimpleNamespace(results=[SimpleNamespace(
            text="stub memory from bank %s" % bank_id, id="stub", type="world", scores=None,
            context=None, occurred_start=None, occurred_end=None, mentioned_at=None, document_id=None,
            metadata=None, tags=None, entities=None, chunk_id=None)], entities=None, trace=None, chunks=None)

    async def areflect(self, bank_id=None, query=None, **kw):
        await asyncio.to_thread(self._record, "reflect", bank_id, {"query": str(query)[:80]})
        return SimpleNamespace(text="stub reflection from bank %s" % bank_id, based_on=None)

    async def aretain_batch(self, bank_id=None, items=None, **kw):
        await asyncio.to_thread(self._record, "retain", bank_id, {"items": len(items or [])})
        return SimpleNamespace(success=True, bank_id=bank_id, items_count=len(items or []),
                               operation_id=None, operation_ids=None, usage=None)

    async def aclose(self):
        return None

    def close(self):
        return None
