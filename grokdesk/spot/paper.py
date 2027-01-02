"""Real-quote paper trading. Uses live Jupiter prices, never signs or submits.

Every fill is HYPOTHETICAL: it assumes you received the quoted `outAmount`.
Real swaps can fill anywhere down to the quote's minimum (`min_out_amount`),
or fail; the paper ledger records both so the gap is visible.
"""
from __future__ import annotations

import time

from .config import Limits
from .jupiter import JupiterClient, Quote, RouteError
from .killswitch import KillSwitch
from .risk import RiskError, check_order
from .store import AuditLog, StateError, StateStore
from .units import LAMPORTS_PER_SOL, SOL_MINT, USDC_MINT, lamports_to_micro_usdc

LABEL = "HYPOTHETICAL (real-quote paper, no transaction signed or sent)"


class KillSwitchEngaged(Exception):
    pass


def new_paper_state(limits: Limits) -> dict:
    return {"version": 1, "mode": "paper", "usdc": limits.paper_start_usdc, "sol": 0,
            "cost_basis_usdc": 0, "realized_pnl_usdc": 0, "fees_usdc": 0, "fills": 0,
            "day": None, "day_start_equity_usdc": None, "seen_request_ids": []}


def check_invariants(state: dict) -> None:
    for k in ("usdc", "sol", "cost_basis_usdc"):
        if not isinstance(state.get(k), int) or state[k] < 0:
            raise StateError(f"inconsistent balances: {k}={state.get(k)!r}")
    if state["sol"] == 0 and state["cost_basis_usdc"] != 0:
        raise StateError("inconsistent balances: cost basis without a position")


class PaperEngine:
    def __init__(self, client: JupiterClient, store: StateStore, audit: AuditLog,
                 kill: KillSwitch, limits: Limits, clock=time.time) -> None:
        self.client, self.store, self.audit, self.kill = client, store, audit, kill
        self.limits, self.clock = limits, clock

    # -- helpers -----------------------------------------------------------
    def _fresh(self, q: Quote) -> None:
        age = self.clock() - q.fetched_at
        if age < 0 or age > self.limits.max_quote_age_s:
            raise RouteError(f"stale quote ({age:.1f}s old, max {self.limits.max_quote_age_s}s)")

    def mark(self, sol_lamports: int) -> tuple[int, Quote | None]:
        if sol_lamports == 0:
            return 0, None
        q = self.client.order(SOL_MINT, USDC_MINT, sol_lamports, self.limits.max_slippage_bps)
        return q.out_amount, q

    def status(self) -> dict:
        st = self.store.load()
        check_invariants(st)
        out = {"mode": "paper", "label": LABEL, "usdc": st["usdc"], "sol": st["sol"],
               "cost_basis_usdc": st["cost_basis_usdc"], "realized_pnl_usdc": st["realized_pnl_usdc"],
               "fees_usdc": st["fees_usdc"], "fills": st["fills"], "kill_switch": self.kill.status()}
        try:
            mv, _ = self.mark(st["sol"])
            out.update(mark_value_usdc=mv, equity_usdc=st["usdc"] + mv,
                       unrealized_pnl_usdc=mv - st["cost_basis_usdc"])
        except Exception as exc:   # status still useful offline
            out["mark_error"] = f"{type(exc).__name__}: {exc}"
        return out

    # -- orders ------------------------------------------------------------
    def order(self, side: str, amount: int) -> dict:
        """side=buy: spend `amount` micro-USDC. side=sell: sell `amount` lamports."""
        try:
            return self._order(side, amount)
        except (RiskError, RouteError, KillSwitchEngaged, StateError) as exc:
            self.audit.append("paper_order_rejected", side=side, amount=amount,
                              reason=type(exc).__name__, detail=str(exc))
            raise

    def _order(self, side: str, amount: int) -> dict:
        if self.kill.engaged():
            raise KillSwitchEngaged("kill switch engaged: new orders blocked (no liquidation performed)")
        st = self.store.load()
        check_invariants(st)
        lim = self.limits
        if side == "sell" and amount > st["sol"]:
            raise RiskError("insufficient_position", "cannot sell more SOL than the paper position")
        mark_value, mark_q = self.mark(st["sol"])
        if side == "buy":
            q = self.client.order(USDC_MINT, SOL_MINT, amount, lim.max_slippage_bps)
            price = q.in_amount * LAMPORTS_PER_SOL // q.out_amount      # micro-USDC per SOL
            notional = q.in_amount
        elif side == "sell":
            q = self.client.order(SOL_MINT, USDC_MINT, amount, lim.max_slippage_bps)
            price = q.out_amount * LAMPORTS_PER_SOL // q.in_amount
            notional = q.out_amount
        else:
            raise RiskError("bad_side", side)
        for quote in (q, mark_q):
            if quote is not None:
                self._fresh(quote)
        if q.request_id in st["seen_request_ids"]:
            raise RouteError("quote already used (replay)")
        net_fee = max(1, lamports_to_micro_usdc(lim.est_network_fee_lamports, price))
        metrics = check_order(st, lim, side=side, notional=notional, mark_value=mark_value,
                              cash_usdc=st["usdc"], fee_bps=q.fee_bps, slippage_bps=q.slippage_bps,
                              network_fee_usdc=net_fee, now=self.clock())
        jup_fee = -(-notional * q.fee_bps // 10_000)   # already inside the quote; tracked for reporting
        if side == "buy":
            st["usdc"] -= q.in_amount + net_fee
            st["sol"] += q.out_amount
            st["cost_basis_usdc"] += q.in_amount + net_fee
            realized = 0
        else:
            removed = st["cost_basis_usdc"] * amount // st["sol"]
            proceeds = q.out_amount - net_fee
            st["usdc"] += proceeds
            st["sol"] -= amount
            st["cost_basis_usdc"] -= removed
            if st["sol"] == 0:
                st["cost_basis_usdc"] = 0
            realized = proceeds - removed
            st["realized_pnl_usdc"] += realized
        st["fees_usdc"] += jup_fee + net_fee
        st["fills"] += 1
        st["seen_request_ids"] = (st["seen_request_ids"] + [q.request_id])[-500:]
        check_invariants(st)
        self.store.save(st)
        fill = {"label": LABEL, "hypothetical": True, "side": side, "pair": "SOL/USDC",
                "in_amount": q.in_amount, "expected_out": q.out_amount, "worst_case_out": q.min_out_amount,
                "price_micro_usdc_per_sol": price, "jupiter_fee_bps": q.fee_bps,
                "est_jupiter_fee_usdc": jup_fee, "est_network_fee_usdc": net_fee,
                "slippage_bps": q.slippage_bps, "router": q.router, "request_id": q.request_id,
                "realized_pnl_usdc": realized, **metrics}
        self.audit.append("paper_fill", **fill)
        return fill
