"""python -m grokdesk.spot -- SOL/USDC via Jupiter: quotes, paper, live (gated).

Live commands additionally require GROKDESK_LIVE_TRADING=enabled and the
--i-understand-real-funds flag. Nothing here asks for or stores a private key.
"""
from __future__ import annotations

import argparse
import json
import sys

from .config import limits_from_env, settings_from_env
from .jupiter import JupiterClient
from .killswitch import KillSwitch
from .live import LiveEngine, new_live_state, read_signed
from .paper import PaperEngine, new_paper_state
from .rpc import SolanaRpc
from .store import AuditLog, StateStore
from .units import SOL_DECIMALS, SOL_MINT, USDC_DECIMALS, USDC_MINT, to_base

UNVERIFIED = [
    "no end-to-end live swap has been run by this project; the live path is tested only against mocks",
    "external signing handoff (sign a raw base64 v0 transaction in your wallet) is not provided or verified here",
    "network fee is a fixed estimate (GROKDESK est_network_fee_lamports), not read from the transaction",
    "no strategy: grokdesk does not decide when to trade SOL/USDC; paper results are not evidence of profit",
    "the 72h pump.fun desk remains an offline simulation and is not connected to this module",
]


def _build(env=None):
    s, lim = settings_from_env(env), limits_from_env(env)
    client = JupiterClient(api_key=s.jupiter_api_key)
    kill = KillSwitch(s.data_dir / "kill_switch.json")
    audit = AuditLog(s.data_dir / "audit.jsonl")
    paper = PaperEngine(client, StateStore(s.data_dir / "paper_state.json", lambda: new_paper_state(lim)),
                        audit, kill, lim)
    rpc = SolanaRpc(s.rpc_url) if s.rpc_url else None
    live = LiveEngine(s, lim, client, rpc,
                      StateStore(s.data_dir / "live_state.json", lambda: new_live_state(s.wallet_pubkey)),
                      audit, kill)
    return s, lim, client, kill, paper, live


def _amount(side: str, raw: str) -> int:
    return to_base(raw, USDC_DECIMALS if side == "buy" else SOL_DECIMALS)


def readiness(paper: PaperEngine, live: LiveEngine) -> dict:
    blockers = live.blockers()
    return {"offline_simulation": "available (python -m grokdesk), synthetic market only",
            "real_quote_paper": "available; fills are hypothetical",
            "live_execution": "BLOCKED" if blockers else "ENABLED BY CONFIG (not production ready)",
            "live_blockers": blockers, "kill_switch": paper.kill.status(),
            "limits_micro_usdc": vars(paper.limits) if hasattr(paper.limits, "__dict__") else str(paper.limits),
            "unverified": UNVERIFIED}


def main(argv=None, env=None) -> int:
    ap = argparse.ArgumentParser(prog="grokdesk.spot", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("quote", help="real Jupiter quote, no wallet")
    q.add_argument("side", choices=["buy", "sell"])
    q.add_argument("amount", help="buy: USDC to spend, sell: SOL to sell")
    p = sub.add_parser("paper", help="real-quote paper trading (hypothetical fills)")
    psub = p.add_subparsers(dest="action", required=True)
    psub.add_parser("status")
    for side in ("buy", "sell"):
        x = psub.add_parser(side)
        x.add_argument("amount")
    k = sub.add_parser("kill", help="block (on) or allow (off) new orders; never liquidates")
    k.add_argument("state", choices=["on", "off", "status"])
    k.add_argument("--reason", default="")
    lv = sub.add_parser("live", help="wallet-approved live swaps (disabled by default)")
    lsub = lv.add_subparsers(dest="action", required=True)
    lsub.add_parser("status")
    r = lsub.add_parser("reconcile")
    r.add_argument("--accept-onchain", action="store_true",
                   help="adopt on-chain balances after a human has investigated a mismatch")
    for side in ("buy", "sell"):
        x = lsub.add_parser(side)
        x.add_argument("amount")
        x.add_argument("--i-understand-real-funds", action="store_true", required=True)
    sb = lsub.add_parser("submit")
    sb.add_argument("approval_id")
    sb.add_argument("--signed-tx-file", required=True)
    sb.add_argument("--confirm", required=True, help="confirmation code shown by prepare")
    sb.add_argument("--i-understand-real-funds", action="store_true", required=True)
    sub.add_parser("readiness", help="what works, what is blocked, what is unverified")
    a = ap.parse_args(argv)

    s, lim, client, kill, paper, live = _build(env)
    try:
        if a.cmd == "quote":
            amt = _amount(a.side, a.amount)
            pair = (USDC_MINT, SOL_MINT) if a.side == "buy" else (SOL_MINT, USDC_MINT)
            qt = client.order(*pair, amt, lim.max_slippage_bps)
            out = {k: v for k, v in vars(qt).items() if k not in ("raw", "transaction")}
        elif a.cmd == "paper":
            out = paper.status() if a.action == "status" else paper.order(a.action, _amount(a.action, a.amount))
        elif a.cmd == "kill":
            out = kill.status() if a.state == "status" else kill.set(a.state == "on", a.reason)
            AuditLog(s.data_dir / "audit.jsonl").append("kill_switch", **out) if a.state != "status" else None
        elif a.cmd == "live":
            if a.action == "status":
                out = live.status()
            elif a.action == "reconcile":
                out = live.reconcile(a.accept_onchain)
            elif a.action == "submit":
                out = live.submit(a.approval_id, read_signed(a.signed_tx_file), a.confirm)
            else:
                out = live.prepare(a.action, _amount(a.action, a.amount))
                out["next"] = ("Sign the unsigned transaction file in YOUR wallet, verify the amounts, "
                               "then run: python -m grokdesk.spot live submit "
                               f"{out['approval_id']} --signed-tx-file FILE --confirm {out['confirm_code']} "
                               "--i-understand-real-funds")
        else:
            out = readiness(paper, live)
    except Exception as exc:   # print a reason, exit non-zero, never a traceback with secrets
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)}, indent=1), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1, default=str))
    return 0
