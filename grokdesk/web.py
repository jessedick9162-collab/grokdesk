"""Live web dashboard for the desk. Standard library only.

    python -m grokdesk.web [--host 127.0.0.1] [--port 8000]

Serves a single page plus a tiny JSON API. A run executes in a background
thread and the page polls /api/state while it goes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .runtime import run

INDEX = Path(__file__).with_name("static") / "index.html"
LIMITS = {"hours": (1, 720), "tph": (1, 200), "start": (0.1, 1000.0), "seed": (0, 2**31 - 1),
          "delay": (0.0, 2.0)}


class Session:
    """Holds the state of the current (or last) run."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.status = "idle"            # idle | running | done | error
        self.params: dict = {}
        self.history: list[dict] = []
        self.roster: list[dict] = []
        self.firings: list[dict] = []
        self.matrix: dict = {}
        self.summary: dict | None = None
        self.error: str | None = None
        self.run_id = 0

    def start(self, params: dict) -> bool:
        with self.lock:
            if self.status == "running":
                return False
            run_id = self.run_id + 1
            self.reset()
            self.run_id = run_id
            self.status = "running"
            self.params = params
        threading.Thread(target=self._worker, args=(run_id, params), daemon=True).start()
        return True

    def _worker(self, run_id: int, p: dict) -> None:
        def on_hour(hour, s, counters, note, swept):
            led, audit, matrix, head = s["ledger"], s["audit"], s["matrix"], s["head"]
            snap = {
                "hour": hour, "scanned": counters["scanned"], "passed": counters["passed"],
                "entries": counters["entries"], "grads": counters["grads"],
                "wins": led.wins, "losses": led.losses,
                "wallet": round(led.wallet_sol, 2), "vault": round(led.vault_sol, 2),
                "net": round(led.net_sol, 2), "frozen": led.wallet_sol < led.start_sol,
                "swept": round(swept or 0, 2), "note": note,
            }
            roster = [{"name": a.name, "desk": a.desk, "score": round(a.score, 2),
                       "budget": a.budget, "rev": a.prompt_rev, "fired": a.name in head.fired}
                      for d in s["desks"] for a in d.agents.values()]
            with self.lock:
                if self.run_id != run_id:
                    return
                self.history.append(snap)
                self.roster = roster
                self.firings = [{"agent": n, "reason": r, "rev": v} for n, r, v in audit.log]
                self.matrix = {"revisions": matrix.revisions,
                               "min_narrative": matrix.min_narrative,
                               "max_cluster_overlap": matrix.max_cluster_overlap,
                               "pass_threshold": matrix.pass_threshold}

        try:
            res = asyncio.run(run(hours=p["hours"], tph=p["tph"], start_sol=p["start"], seed=p["seed"],
                                  live=False, delay=p["delay"], on_hour=on_hour, summary=False))
            led = res["state"]["ledger"]
            summary = {"start": led.start_sol, "net": round(led.net_sol, 2),
                       "loss_cost": led.loss_cost, "firings": res["state"]["head"].firings}
            with self.lock:
                if self.run_id == run_id:
                    self.summary, self.status = summary, "done"
        except Exception as exc:  # surfaced to the page instead of dying silently
            with self.lock:
                if self.run_id == run_id:
                    self.error, self.status = f"{type(exc).__name__}: {exc}", "error"

    def snapshot(self, since: int = 0) -> dict:
        with self.lock:
            return {"status": self.status, "run_id": self.run_id, "params": self.params,
                    "history": self.history[since:], "total": len(self.history),
                    "roster": self.roster, "firings": self.firings, "matrix": self.matrix,
                    "summary": self.summary, "error": self.error}


SESSION = Session()


def parse_params(raw: dict) -> dict:
    defaults = {"hours": 72, "tph": 40, "start": 5.0, "seed": 0, "delay": 0.02}
    out = {}
    for key, default in defaults.items():
        val = raw.get(key, default)
        lo, hi = LIMITS[key]
        val = float(val) if key in ("start", "delay") else int(val)
        if not lo <= val <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        out[key] = val
    return out


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if path == "/":
            self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/state":
            since = 0
            for part in query.split("&"):
                if part.startswith("since="):
                    since = max(0, int(part[6:] or 0)) if part[6:].isdigit() else 0
            self._json(200, SESSION.snapshot(since))
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        if self.path != "/api/start":
            return self._send(404, b"not found", "text/plain")
        try:
            length = max(0, min(int(self.headers.get("Content-Length") or 0), 4096))
            raw = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(raw, dict):
                raise ValueError("body must be a JSON object")
            params = parse_params(raw)
        except (ValueError, TypeError) as exc:
            return self._json(400, {"error": str(exc)})
        if not SESSION.start(params):
            return self._json(409, {"error": "a run is already in progress"})
        self._json(200, {"started": True, "params": params})

    def log_message(self, *_args) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(prog="grokdesk.web", description="GROK DESK dashboard for the offline simulation.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"GROK DESK dashboard on http://{args.host}:{args.port}  (ctrl-c to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
