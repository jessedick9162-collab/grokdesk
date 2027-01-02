"""Wallet-approved live SOL/USDC swaps through Jupiter. DISABLED BY DEFAULT.

Flow, one transaction at a time:

1. ``prepare``  -- risk checks against reconciled balances, then GET /order
   with `taker`. The unsigned transaction is saved and an approval record is
   created that binds the exact message bytes (sha256), side, pair, amounts,
   fee, slippage, requestId and expiry. A confirmation code derived from that
   binding is shown to the human.
2. The human signs the unsigned transaction in their own wallet, outside this
   app. The app never sees a private key.
3. ``submit``   -- requires the approval id, the typed confirmation code and
   the signed transaction. The signed message must be byte-identical to the
   approved one and carry a valid ed25519 signature from the configured wallet.
   The approval is marked ``submitting`` durably *before* POST /execute, so a
   crash or timeout can never lead to a blind resubmission.
4. ``reconcile`` -- resolves ambiguous submissions via RPC and compares wallet
   balances with the expected ledger. Every order requires a fresh, clean
   reconciliation; any mismatch blocks trading until a human accepts it.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

from . import ed25519, solana_tx
from .base58 import b58decode, b58encode
from .config import Limits, Settings
from .http import HTTPStatusError, TransportError
from .jupiter import JupiterClient, Quote, RouteError
from .killswitch import KillSwitch
from .risk import RiskError, check_order
from .rpc import SolanaRpc
from .store import AuditLog, StateError, StateStore
from .units import LAMPORTS_PER_SOL, SOL_MINT, USDC_MINT, lamports_to_micro_usdc

AMBIGUOUS_CODES = {-1000, -1001, -2000, -2001}      # failed to land / unknown error
PENDING = ("submitting", "ambiguous")


class LiveBlocked(Exception):
    pass


class SigningRejected(Exception):
    pass


class DuplicateSubmission(Exception):
    pass


class AmbiguousSubmission(Exception):
    pass


def new_live_state(wallet: str | None) -> dict:
    return {"version": 1, "mode": "live", "wallet": wallet, "expected_usdc": None, "expected_sol": None,
            "position_sol": 0, "cost_basis_usdc": 0, "realized_pnl_usdc": 0,
            "last_reconcile_ts": None, "reconcile_ok": False, "block_reason": "never_reconciled",
            "day": None, "day_start_equity_usdc": None, "approvals": {},
            "used_request_ids": [], "used_message_hashes": []}


def _amount(d: dict, key: str) -> int:
    v = d.get(key)
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"execute response missing {key}") from None
    if n < 0:
        raise ValueError(f"execute response {key} negative")
    return n


class LiveEngine:
    def __init__(self, settings: Settings, limits: Limits, client: JupiterClient, rpc: SolanaRpc | None,
                 store: StateStore, audit: AuditLog, kill: KillSwitch, clock=time.time) -> None:
        self.s, self.limits, self.client, self.rpc = settings, limits, client, rpc
        self.store, self.audit, self.kill, self.clock = store, audit, kill, clock

    # -- gates -------------------------------------------------------------
    def blockers(self, st: dict | None = None) -> list[str]:
        out = []
        if not self.s.live_enabled:
            out.append("live trading not enabled (GROKDESK_LIVE_TRADING != enabled)")
        if not self.s.wallet_pubkey:
            out.append("GROKDESK_WALLET_PUBKEY not set")
        else:
            try:
                if len(b58decode(self.s.wallet_pubkey)) != 32:
                    raise ValueError
            except ValueError:
                out.append("GROKDESK_WALLET_PUBKEY is not a valid public key")
        if not self.s.rpc_url or self.rpc is None:
            out.append("SOLANA_RPC_URL not set (needed for reconciliation)")
        if self.kill.engaged():
            out.append("kill switch engaged")
        try:
            st = st if st is not None else self.store.load()
        except StateError as exc:
            return out + [str(exc)]
        if st.get("wallet") not in (None, self.s.wallet_pubkey):
            out.append("state belongs to a different wallet; use a separate GROKDESK_DATA_DIR")
        if any(a["status"] in PENDING for a in st["approvals"].values()):
            out.append("a submission is unresolved (run: live reconcile)")
        if st.get("block_reason"):
            out.append(f"blocked: {st['block_reason']}")
        if not st.get("reconcile_ok"):
            out.append("balances not reconciled")
        elif self.clock() - (st.get("last_reconcile_ts") or 0) > self.limits.reconcile_max_age_s:
            out.append("reconciliation is stale (run: live reconcile)")
        return out

    def _require(self, st: dict) -> None:
        b = self.blockers(st)
        if b:
            raise LiveBlocked("; ".join(b))

    def _expire(self, st: dict, now: float) -> None:
        for a in st["approvals"].values():
            if a["status"] == "awaiting_signature" and now > a["expires_at"]:
                a["status"] = "expired"

    def _fresh(self, q: Quote) -> None:
        age = self.clock() - q.fetched_at
        if age < 0 or age > self.limits.max_quote_age_s:
            raise RouteError("stale quote")

    # -- prepare -----------------------------------------------------------
    def prepare(self, side: str, amount: int) -> dict:
        try:
            return self._prepare(side, amount)
        except (LiveBlocked, RiskError, RouteError, StateError, solana_tx.TxError) as exc:
            self.audit.append("live_prepare_rejected", side=side, amount=amount,
                              reason=type(exc).__name__, detail=str(exc))
            raise

    def _prepare(self, side: str, amount: int) -> dict:
        st = self.store.load()
        now = self.clock()
        self._expire(st, now)
        self._require(st)
        if any(a["status"] == "awaiting_signature" for a in st["approvals"].values()):
            raise LiveBlocked("another approval is awaiting signature; submit it or let it expire")
        wallet, lim = self.s.wallet_pubkey, self.limits
        if side == "sell" and amount > st["position_sol"]:
            raise RiskError("insufficient_position", "can only sell SOL bought through grokdesk")
        mark_value, mark_q = 0, None
        if st["position_sol"]:
            mark_q = self.client.order(SOL_MINT, USDC_MINT, st["position_sol"], lim.max_slippage_bps)
            mark_value = mark_q.out_amount
        if side == "buy":
            q = self.client.order(USDC_MINT, SOL_MINT, amount, lim.max_slippage_bps, taker=wallet)
            price, notional = q.in_amount * LAMPORTS_PER_SOL // q.out_amount, q.in_amount
        elif side == "sell":
            q = self.client.order(SOL_MINT, USDC_MINT, amount, lim.max_slippage_bps, taker=wallet)
            price, notional = q.out_amount * LAMPORTS_PER_SOL // q.in_amount, q.out_amount
        else:
            raise RiskError("bad_side", side)
        for quote in (q, mark_q):
            if quote is not None:
                self._fresh(quote)
        tx = solana_tx.parse(q.transaction)
        idx = tx.signer_index(wallet)
        if q.request_id in st["used_request_ids"] or tx.message_sha256 in st["used_message_hashes"]:
            raise RouteError("quote or transaction already used (replay)")
        net_fee = max(1, lamports_to_micro_usdc(lim.est_network_fee_lamports, price))
        if side == "sell" and st["expected_sol"] < amount + lim.est_network_fee_lamports:
            raise RiskError("insufficient_funds", "wallet SOL below sell amount plus network fee")
        metrics = check_order(st, lim, side=side, notional=notional, mark_value=mark_value,
                              cash_usdc=st["expected_usdc"], fee_bps=q.fee_bps,
                              slippage_bps=q.slippage_bps, network_fee_usdc=net_fee, now=now)
        binding = {"side": side, "pair": "SOL/USDC", "input_mint": q.input_mint, "output_mint": q.output_mint,
                   "in_amount": q.in_amount, "expected_out": q.out_amount, "min_out": q.min_out_amount,
                   "fee_bps": q.fee_bps, "fee_mint": q.fee_mint, "slippage_bps": q.slippage_bps,
                   "request_id": q.request_id, "message_sha256": tx.message_sha256, "wallet": wallet,
                   "last_valid_block_height": q.last_valid_block_height, "rfq_expire_at": q.expire_at,
                   "approval_expires_at": round(now + lim.approval_ttl_s, 3)}
        bhash = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
        aid = secrets.token_hex(8)
        st["approvals"][aid] = {"status": "awaiting_signature", "created_at": now,
                                "expires_at": binding["approval_expires_at"], "binding": binding,
                                "binding_sha256": bhash, "confirm_code": bhash[:10], "signer_index": idx,
                                "fee_payer": tx.fee_payer, "signature": None, "metrics": metrics,
                                "est_network_fee_usdc": net_fee}
        self.store.save(st)
        unsigned = self.s.data_dir / "approvals" / f"{aid}.unsigned.b64"
        unsigned.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        unsigned.write_text(q.transaction)
        self.audit.append("live_prepared", approval_id=aid, binding=binding, binding_sha256=bhash, **metrics)
        return {"approval_id": aid, "confirm_code": bhash[:10], "unsigned_tx_file": str(unsigned),
                "binding": binding, **metrics}

    # -- submit ------------------------------------------------------------
    def submit(self, approval_id: str, signed_tx_b64: str, confirm_code: str) -> dict:
        try:
            return self._submit(approval_id, signed_tx_b64.strip(), confirm_code.strip())
        except (LiveBlocked, SigningRejected, DuplicateSubmission, RouteError, StateError,
                solana_tx.TxError, KeyError) as exc:
            self.audit.append("live_submit_rejected", approval_id=approval_id,
                              reason=type(exc).__name__, detail=str(exc))
            raise

    def _submit(self, aid: str, signed_b64: str, code: str) -> dict:
        st = self.store.load()
        now = self.clock()
        ap = st["approvals"].get(aid)
        if ap is None:
            raise KeyError("unknown approval id")
        if ap["status"] != "awaiting_signature":
            raise DuplicateSubmission(f"approval is {ap['status']}; it cannot be submitted again")
        if now > ap["expires_at"]:
            ap["status"] = "expired"
            self.store.save(st)
            raise RouteError("approval expired; prepare a fresh order")
        self._require(st)
        if not hmac.compare_digest(code, ap["confirm_code"]):
            raise SigningRejected("confirmation code does not match the approved transaction")
        b = ap["binding"]
        try:
            tx = solana_tx.parse(signed_b64)
        except solana_tx.TxError:
            ap["status"] = "rejected"
            self.store.save(st)
            raise
        if tx.message_sha256 != b["message_sha256"]:
            ap["status"] = "rejected"
            self.store.save(st)
            raise SigningRejected("signed transaction differs from the approved transaction")
        sig = tx.signatures[ap["signer_index"]]
        if sig == bytes(64) or not ed25519.verify(b58decode(b["wallet"]), tx.message, sig):
            ap["status"] = "rejected"
            self.store.save(st)
            raise SigningRejected("missing or invalid wallet signature")
        if b["request_id"] in st["used_request_ids"] or b["message_sha256"] in st["used_message_hashes"]:
            raise DuplicateSubmission("transaction already submitted")
        # Durable before any network call: a crash here leaves a 'submitting'
        # record that blocks trading until reconciled, never a silent retry.
        ap["status"] = "submitting"
        ap["submitted_at"] = now
        if tx.fee_payer == b["wallet"]:
            ap["signature"] = b58encode(tx.signatures[0])
        st["used_request_ids"] = (st["used_request_ids"] + [b["request_id"]])[-1000:]
        st["used_message_hashes"] = (st["used_message_hashes"] + [b["message_sha256"]])[-1000:]
        st["reconcile_ok"] = False
        self.store.save(st)
        self.audit.append("live_submitting", approval_id=aid, signature=ap["signature"],
                          message_sha256=b["message_sha256"])
        try:
            res = self.client.execute(signed_b64, b["request_id"])
        except HTTPStatusError as exc:
            outcome = "ambiguous" if exc.status >= 500 else "failed"
            return self._finish(st, aid, outcome, {"http_status": exc.status})
        except (TransportError, ValueError) as exc:
            return self._finish(st, aid, "ambiguous", {"error": type(exc).__name__})
        if res.get("signature"):
            ap["signature"] = str(res["signature"])
        code_ = res.get("code")
        if res.get("status") == "Success" and code_ == 0:
            try:
                amounts = {k: _amount(res, k) for k in ("totalInputAmount", "totalOutputAmount")}
            except ValueError as exc:
                return self._finish(st, aid, "ambiguous", {"error": str(exc)})
            self._apply_fill(st, b["side"], amounts["totalInputAmount"], amounts["totalOutputAmount"])
            return self._finish(st, aid, "confirmed", {"code": 0, **amounts})
        outcome = "ambiguous" if code_ in AMBIGUOUS_CODES or not isinstance(code_, int) else "failed"
        return self._finish(st, aid, outcome, {"code": code_, "error": str(res.get("error") or "")[:200]})

    def _apply_fill(self, st: dict, side: str, total_in: int, total_out: int) -> None:
        if side == "buy":
            st["expected_usdc"] -= total_in
            st["expected_sol"] += total_out
            st["position_sol"] += total_out
            st["cost_basis_usdc"] += total_in
        else:
            removed = st["cost_basis_usdc"] * min(total_in, st["position_sol"]) // max(1, st["position_sol"])
            st["expected_sol"] -= total_in
            st["expected_usdc"] += total_out
            st["position_sol"] = max(0, st["position_sol"] - total_in)
            st["cost_basis_usdc"] = 0 if st["position_sol"] == 0 else st["cost_basis_usdc"] - removed
            st["realized_pnl_usdc"] += total_out - removed

    def _finish(self, st: dict, aid: str, outcome: str, detail: dict) -> dict:
        ap = st["approvals"][aid]
        ap["status"] = outcome
        ap["result"] = detail
        st["reconcile_ok"] = False               # every submission needs a fresh reconcile
        if outcome == "ambiguous":
            st["block_reason"] = "ambiguous_submission"
        self.store.save(st)
        self.audit.append(f"live_{outcome}", approval_id=aid, signature=ap["signature"], **detail)
        out = {"approval_id": aid, "status": outcome, "signature": ap["signature"], **detail}
        if outcome == "ambiguous":
            raise AmbiguousSubmission(json.dumps(out))
        return out

    # -- reconcile ---------------------------------------------------------
    def reconcile(self, accept_onchain: bool = False) -> dict:
        if self.rpc is None or not self.s.wallet_pubkey:
            raise LiveBlocked("reconcile needs SOLANA_RPC_URL and GROKDESK_WALLET_PUBKEY")
        st = self.store.load()
        if st.get("wallet") is None:
            st["wallet"] = self.s.wallet_pubkey
        elif st["wallet"] != self.s.wallet_pubkey:
            raise LiveBlocked("state belongs to a different wallet")
        now = self.clock()
        self._expire(st, now)
        unresolved, unverified = [], []
        height = None
        for aid, ap in st["approvals"].items():
            if ap["status"] not in PENDING:
                continue
            status = self.rpc.signature_status(ap["signature"]) if ap.get("signature") else None
            if status and status.get("confirmationStatus") in ("confirmed", "finalized"):
                ap["status"] = "landed_unverified" if status.get("err") is None else "failed"
                if ap["status"] == "landed_unverified":
                    unverified.append(aid)
                continue
            lvbh = ap["binding"].get("last_valid_block_height")
            if height is None:
                height = self.rpc.block_height()
            if lvbh is not None and height > lvbh:
                ap["status"] = "expired_unlanded"      # can no longer land; balances decide the rest
            else:
                unresolved.append(aid)
        result = {"unresolved": unresolved, "landed_unverified": unverified}
        if unresolved:
            st["reconcile_ok"], st["block_reason"] = False, "ambiguous_submission"
            self.store.save(st)
            self.audit.append("live_reconcile_pending", **result)
            result["ok"] = False
            return result
        usdc_on = self.rpc.token_balance(self.s.wallet_pubkey, USDC_MINT)
        sol_on = self.rpc.sol_balance(self.s.wallet_pubkey)
        result.update(onchain_usdc=usdc_on, onchain_sol=sol_on,
                      expected_usdc=st["expected_usdc"], expected_sol=st["expected_sol"])
        first = st["expected_usdc"] is None
        ok = (not unverified and not first and usdc_on == st["expected_usdc"]
              and abs(sol_on - st["expected_sol"]) <= self.limits.sol_fee_tolerance_lamports
              and st["position_sol"] <= sol_on)
        if ok or accept_onchain or (first and not unverified):
            if not ok:
                for aid in unverified:
                    st["approvals"][aid]["status"] = "accepted_onchain"
            st["expected_usdc"], st["expected_sol"] = usdc_on, sol_on
            if st["position_sol"] > sol_on:
                # SOL left the wallet outside grokdesk: shrink the tracked position
                st["cost_basis_usdc"] = st["cost_basis_usdc"] * sol_on // st["position_sol"]
                st["position_sol"] = sol_on
            st.update(reconcile_ok=True, block_reason=None, last_reconcile_ts=now)
            event = "live_reconciled" if ok else ("live_baseline" if first else "live_accepted_onchain")
        else:
            st.update(reconcile_ok=False, block_reason="balance_mismatch")
            event = "live_reconcile_mismatch"
        self.store.save(st)
        self.audit.append(event, **result)
        result.update(ok=st["reconcile_ok"], event=event)
        return result

    def status(self) -> dict:
        st = self.store.load()
        return {"mode": "live", "blockers": self.blockers(st), "wallet": st.get("wallet"),
                "expected_usdc": st["expected_usdc"], "expected_sol": st["expected_sol"],
                "position_sol": st["position_sol"], "cost_basis_usdc": st["cost_basis_usdc"],
                "realized_pnl_usdc": st["realized_pnl_usdc"], "reconcile_ok": st["reconcile_ok"],
                "last_reconcile_ts": st["last_reconcile_ts"], "block_reason": st["block_reason"],
                "approvals": {k: {"status": v["status"], "side": v["binding"]["side"],
                                  "signature": v.get("signature")} for k, v in st["approvals"].items()}}


def read_signed(path: Path) -> str:
    text = Path(path).read_text().strip()
    base64.b64decode(text, validate=True)
    return text
