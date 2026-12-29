"""Local TwinSync journal operations for a user-initiated phone session."""

from qingli_calendar import CalendarStore
from qingli_store import CHANGED, Store, _encode, _exclusive, _read, _safe, require, stamp_for


class PhoneStore:
    def __init__(self, root):
        self.root = root
        self.stores = {"Calendar": CalendarStore(root), "Cycles": Store(root)}

    def _cycles_enabled(self):
        path = self.root / "cycle-options.json"
        _safe(path)
        options = _read(path) if path.is_file() else {}
        require(isinstance(options, dict))
        return options.get("Enabled") is True

    def read(self, requested):
        _safe(self.root)
        result = {"Calendar": None, "Cycles": None}
        stamps = result.copy()
        with _exclusive(self.root / "cycle-write.lock"):
            for key, store in self.stores.items():
                if key == "Cycles" and (requested[key] is None or not self._cycles_enabled()):
                    continue
                rows, hashes = store._load()
                stamps[key] = stamp_for(hashes)
                if stamps[key] != requested[key]:
                    result[key] = rows
        return {"Status": "ok", "Stamp": stamps, "Changes": result}

    def write(self, observed, changes, active):
        """Preflight both sections before committing. Never replace newer local edits."""
        require(isinstance(changes, dict) and changes.keys() == self.stores.keys())
        _safe(self.root)
        pending = []
        with _exclusive(self.root / "cycle-write.lock"):
            for key, store in self.stores.items():
                supplied = changes[key]
                if supplied is None:
                    continue
                require(observed[key] is not None and isinstance(supplied, list))
                before, hashes = store._load()
                require(stamp_for(hashes) == observed[key], CHANGED)
                after = store.build_index(supplied)
                require(all(after.get(k) == value for k, value in hashes.items()))
                additions = [x for x in supplied if x["Revision"].lower() not in hashes]
                if not additions:
                    continue
                rows = before + additions
                require(store.build_index(rows) == after)
                pending.append((store, _encode(rows)))
            # No network I/O under the lock. A retry after a partial write uses
            # immutable revision IDs, so it cannot duplicate an existing item.
            for store, payload in pending:
                require(active(), CHANGED)
                store.save_locked(payload)
        return {"Status": "ok"}
