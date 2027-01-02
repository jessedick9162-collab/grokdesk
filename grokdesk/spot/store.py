"""Durable JSON state (atomic, fsync'd, owner-only) and an append-only audit log."""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path

_SECRET_HINTS = ("key", "secret", "private", "seed", "mnemonic", "password", "token", "rpc_url",
                 "signed_transaction")


class StateError(Exception):
    """State is missing, corrupt or inconsistent. Callers must fail closed."""


class StateStore:
    def __init__(self, path: Path, default) -> None:
        self.path = Path(path)
        self._default = default

    def load(self) -> dict:
        if not self.path.exists():
            return copy.deepcopy(self._default())
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError) as exc:
            raise StateError(f"cannot read state {self.path.name}: refusing to trade") from exc
        if not isinstance(data, dict) or data.get("version") != 1:
            raise StateError(f"unrecognised state in {self.path.name}: refusing to trade")
        return data

    def save(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(state, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)


def redact(obj):
    if isinstance(obj, dict):
        return {k: ("[redacted]" if any(h in k.lower() for h in _SECRET_HINTS) else redact(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


class AuditLog:
    def __init__(self, path: Path, clock=time.time) -> None:
        self.path = Path(path)
        self.clock = clock

    def append(self, event: str, **fields) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        rec = {"ts": self.clock(), "event": event, **redact(fields)}
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]
