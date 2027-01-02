"""Risk limits and environment settings. Secrets are read, never printed."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .units import LAMPORTS_PER_SOL, MICRO_PER_USDC

LIVE_ENABLE_VALUE = "enabled"


@dataclass(frozen=True)
class Limits:
    paper_start_usdc: int = 100 * MICRO_PER_USDC   # paper balance
    max_trade_usdc: int = 5 * MICRO_PER_USDC       # per-order notional
    max_open_usdc: int = 10 * MICRO_PER_USDC       # aggregate open SOL exposure, marked to market
    daily_loss_usdc: int = 2 * MICRO_PER_USDC      # UTC-day equity drawdown stop
    max_slippage_bps: int = 50
    max_quote_age_s: float = 15.0                  # older quotes are stale and rejected
    approval_ttl_s: float = 45.0                   # live: prepare -> submit window
    reconcile_max_age_s: float = 300.0             # live: balances must be this fresh
    est_network_fee_lamports: int = 10_000         # base + priority fee estimate per swap
    sol_fee_tolerance_lamports: int = LAMPORTS_PER_SOL // 100   # reconcile drift allowance


def _int_env(env, name, default):
    raw = env.get(name)
    if raw in (None, ""):
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if val <= 0:
        raise ValueError(f"{name} must be positive")
    return val


def limits_from_env(env=None) -> Limits:
    env = os.environ if env is None else env
    base = Limits()
    lim = Limits(
        paper_start_usdc=_int_env(env, "GROKDESK_PAPER_START_MICRO_USDC", base.paper_start_usdc),
        max_trade_usdc=_int_env(env, "GROKDESK_MAX_TRADE_MICRO_USDC", base.max_trade_usdc),
        max_open_usdc=_int_env(env, "GROKDESK_MAX_OPEN_MICRO_USDC", base.max_open_usdc),
        daily_loss_usdc=_int_env(env, "GROKDESK_DAILY_LOSS_MICRO_USDC", base.daily_loss_usdc),
        max_slippage_bps=_int_env(env, "GROKDESK_MAX_SLIPPAGE_BPS", base.max_slippage_bps),
    )
    if lim.max_slippage_bps > 10_000:
        raise ValueError("GROKDESK_MAX_SLIPPAGE_BPS must be <= 10000")
    return lim


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    jupiter_api_key: str | None
    live_enabled: bool
    wallet_pubkey: str | None
    rpc_url: str | None

    def __repr__(self) -> str:   # never leak secrets through repr/logging
        return (f"Settings(data_dir={str(self.data_dir)!r}, jupiter_api_key={'set' if self.jupiter_api_key else 'unset'}, "
                f"live_enabled={self.live_enabled}, wallet_pubkey={self.wallet_pubkey!r}, "
                f"rpc_url={'set' if self.rpc_url else 'unset'})")


def settings_from_env(env=None) -> Settings:
    env = os.environ if env is None else env
    return Settings(
        data_dir=Path(env.get("GROKDESK_DATA_DIR") or ".grokdesk"),
        jupiter_api_key=env.get("JUPITER_API_KEY") or None,
        live_enabled=env.get("GROKDESK_LIVE_TRADING") == LIVE_ENABLE_VALUE,
        wallet_pubkey=env.get("GROKDESK_WALLET_PUBKEY") or None,
        rpc_url=env.get("SOLANA_RPC_URL") or None,
    )
