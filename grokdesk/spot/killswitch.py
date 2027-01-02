"""Global kill switch. Engaged = no new orders in any mode.

It does NOT liquidate, cancel or move funds. Open positions stay as they are;
to exit, disengage it deliberately and place reduce-only sells.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


class KillSwitch:
    def __init__(self, path: Path, clock=time.time) -> None:
        self.path = Path(path)
        self.clock = clock

    def status(self) -> dict:
        if not self.path.exists():
            return {"engaged": False}
        try:
            data = json.loads(self.path.read_text())
            if not isinstance(data, dict) or not isinstance(data.get("engaged"), bool):
                raise ValueError
            return data
        except (OSError, ValueError):
            return {"engaged": True, "reason": "kill switch file unreadable (fail closed)"}

    def engaged(self) -> bool:
        return self.status()["engaged"]

    def set(self, engaged: bool, reason: str = "") -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = {"engaged": engaged, "reason": reason, "ts": self.clock()}
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        return data
