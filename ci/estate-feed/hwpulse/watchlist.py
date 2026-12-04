"""hwpulse watchlist: reads inventory file, builds target list, re-reads on change."""
from __future__ import annotations
from pathlib import Path
import time

from hw.inventory import load_inventory, watched_targets, inventory_paths
from hw.election import verify_election

class Watchlist:
    def __init__(self, inventory_root: Path | None = None, chat_history_path: Path | None = None, allow_plaintext: bool = False):
        self.inventory_root = inventory_root
        self.chat_history_path = chat_history_path
        self.allow_plaintext = allow_plaintext
        self._mtime: float | None = None
        self._targets: list[dict] = []
        self._unverified: list[str] = []

    def refresh(self) -> list[dict]:
        hw_path, _ = inventory_paths(self.inventory_root)
        try:
            mtime = hw_path.stat().st_mtime if hw_path.exists() else 0
        except Exception:
            mtime = 0
        if self._mtime is not None and mtime == self._mtime:
            return self._targets
        self._mtime = mtime
        data = load_inventory(self.inventory_root)
        cands = watched_targets(data)
        verified = []
        unverified = []
        for m in cands:
            el = m.get("election") or {}
            where = el.get("where") or ""
            words = el.get("words") or ""
            # lock gate check
            lock = m.get("lock", "none")
            if lock in ("production","frozen") and not m.get("gate"):
                unverified.append(m["id"])
                continue
            # election verification — fail CLOSED (no bypass when chat_history_path is None)
            if not verify_election(where, words, self.chat_history_path, allow_plaintext=self.allow_plaintext):
                unverified.append(m["id"])
                continue
            verified.append(m)
        self._targets = verified
        self._unverified = unverified
        return self._targets

    @property
    def unverified_ids(self) -> list[str]:
        return list(self._unverified)
