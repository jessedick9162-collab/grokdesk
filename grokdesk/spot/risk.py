"""Pre-trade risk checks shared by paper and live. All amounts in micro-USDC.

Definitions (also in README):

* mark value      -- what the tracked SOL position would sell for right now:
                     `outAmount` of a fresh SOL->USDC Jupiter quote for the
                     whole position, so price impact and Jupiter fees are in it.
                     A position with no fresh mark blocks trading (fail closed).
* open exposure   -- mark value of the SOL position. A buy is rejected if
                     mark value + buy notional > max_open_usdc.
* trade notional  -- buy: USDC spent (quote inAmount). sell: expected USDC
                     received (quote outAmount).
* equity          -- USDC balance + mark value (fees already paid are gone
                     from USDC, unrealised losses are in mark value).
* daily loss      -- max(0, equity at first check of the UTC day - equity now).
                     Includes realised and unrealised P&L and all fees. A buy
                     is rejected if daily loss + its worst-case cost
                     (notional x (feeBps + slippageBps) + network fee) would
                     exceed daily_loss_usdc. Reduce-only sells stay allowed.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .config import Limits


class RiskError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def roll_day(state: dict, equity: int, now: float) -> None:
    today = utc_day(now)
    if state.get("day") != today or state.get("day_start_equity_usdc") is None:
        state["day"] = today
        state["day_start_equity_usdc"] = equity


def daily_loss(state: dict, equity: int) -> int:
    return max(0, int(state["day_start_equity_usdc"]) - equity)


def check_order(state: dict, limits: Limits, *, side: str, notional: int, mark_value: int,
                cash_usdc: int, fee_bps: int, slippage_bps: int, network_fee_usdc: int,
                now: float) -> dict:
    if side not in ("buy", "sell"):
        raise RiskError("bad_side", side)
    if mark_value < 0 or cash_usdc < 0 or notional <= 0:
        raise RiskError("inconsistent_balances", "negative balance or empty order")
    if slippage_bps > limits.max_slippage_bps:
        raise RiskError("max_slippage", f"{slippage_bps} bps > {limits.max_slippage_bps} bps")
    equity = cash_usdc + mark_value
    roll_day(state, equity, now)
    loss = daily_loss(state, equity)
    if notional > limits.max_trade_usdc:
        raise RiskError("max_trade", f"notional {notional} > {limits.max_trade_usdc} micro-USDC")
    worst_cost = -(-notional * (fee_bps + slippage_bps) // 10_000) + network_fee_usdc
    exposure_after = mark_value + notional if side == "buy" else max(0, mark_value - notional)
    if side == "buy":
        if notional + network_fee_usdc > cash_usdc:
            raise RiskError("insufficient_funds", "not enough USDC for notional plus fees")
        if exposure_after > limits.max_open_usdc:
            raise RiskError("max_open", f"exposure after {exposure_after} > {limits.max_open_usdc}")
        if loss >= limits.daily_loss_usdc:
            raise RiskError("daily_loss_stop", f"daily loss {loss} reached stop {limits.daily_loss_usdc}")
        if loss + worst_cost > limits.daily_loss_usdc:
            raise RiskError("daily_loss", f"daily loss {loss} + worst case {worst_cost} > stop")
    return {"equity_usdc": equity, "daily_loss_usdc": loss, "worst_case_cost_usdc": worst_cost,
            "exposure_before_usdc": mark_value, "exposure_after_usdc": exposure_after}
