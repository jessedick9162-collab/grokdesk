"""Jupiter Swap API V2 client (Meta-Aggregator: GET /order + POST /execute).

Checked against https://developers.jup.ag/docs/swap/order-and-execute and the
V2 OpenAPI spec (Dec 2026). Base URL: https://api.jup.ag/swap/v2.

* Without `taker`, /order returns a quote with `transaction: null` (paper).
* With `taker`, it returns an unsigned base64 transaction to sign, or "" plus
  `errorCode` when the route can price but cannot build.
* We always send an explicit `slippageBps` so slippage is never chosen for us
  (this puts the order in Jupiter's "manual" mode).
"""
from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass, field

from .http import Transport, request_json, urllib_transport

BASE_URL = "https://api.jup.ag/swap/v2"


class RouteError(Exception):
    """No usable route: rejected, malformed, mismatched or stale quote."""


@dataclass(frozen=True)
class Quote:
    request_id: str
    input_mint: str
    output_mint: str
    in_amount: int
    out_amount: int               # expected output before slippage
    min_out_amount: int           # otherAmountThreshold: worst case after slippage
    slippage_bps: int
    fee_bps: int
    fee_mint: str
    router: str
    price_impact_pct: float | None
    transaction: str | None       # None for quote-only
    last_valid_block_height: int | None
    expire_at: str | None
    gasless: bool
    fetched_at: float
    raw: dict = field(repr=False, compare=False, default_factory=dict)


def _int(d: dict, key: str, required: bool = True):
    v = d.get(key)
    if v is None:
        if required:
            raise RouteError(f"quote missing {key}")
        return None
    try:
        n = int(v)
    except (TypeError, ValueError) as exc:
        raise RouteError(f"quote field {key} is not an integer") from exc
    if n < 0:
        raise RouteError(f"quote field {key} is negative")
    return n


class JupiterClient:
    def __init__(self, api_key: str | None = None, transport: Transport = urllib_transport,
                 base_url: str = BASE_URL, clock=time.time, timeout: float = 10.0) -> None:
        self._api_key = api_key
        self.transport = transport
        self.base_url = base_url.rstrip("/")
        self.clock = clock
        self.timeout = timeout

    def _headers(self) -> dict:
        h = {"Accept": "application/json"}
        if self._api_key:
            h["x-api-key"] = self._api_key
        return h

    def order(self, input_mint: str, output_mint: str, amount: int,
              slippage_bps: int, taker: str | None = None) -> Quote:
        if amount <= 0:
            raise RouteError("amount must be positive")
        params = {"inputMint": input_mint, "outputMint": output_mint,
                  "amount": str(amount), "slippageBps": str(slippage_bps)}
        if taker:
            params["taker"] = taker
        url = f"{self.base_url}/order?{urllib.parse.urlencode(params)}"
        data = request_json(self.transport, "GET", url, self._headers(), timeout=self.timeout)
        return self.parse_order(data, input_mint, output_mint, amount, slippage_bps, bool(taker))

    def parse_order(self, d, input_mint, output_mint, amount, slippage_bps, want_tx) -> Quote:
        if not isinstance(d, dict):
            raise RouteError("order response is not an object")
        if d.get("errorCode") is not None or d.get("error"):
            raise RouteError(f"route rejected: router={d.get('router')} errorCode={d.get('errorCode')}")
        if d.get("inputMint") != input_mint or d.get("outputMint") != output_mint:
            raise RouteError("quote mints do not match the request")
        in_amt, out_amt = _int(d, "inAmount"), _int(d, "outAmount")
        if in_amt != amount:
            raise RouteError("quote inAmount does not match the requested amount")
        if out_amt <= 0:
            raise RouteError("quote has no output")
        min_out = _int(d, "otherAmountThreshold")
        if min_out > out_amt:
            raise RouteError("quote minimum output exceeds expected output")
        slip = _int(d, "slippageBps")
        if slip > slippage_bps:
            raise RouteError(f"quote slippage {slip} bps exceeds requested {slippage_bps} bps")
        req = d.get("requestId")
        if not isinstance(req, str) or not req:
            raise RouteError("quote missing requestId")
        tx = d.get("transaction")
        if want_tx and not (isinstance(tx, str) and tx):
            raise RouteError("route priced but no transaction was built")
        pi = d.get("priceImpact")
        return Quote(
            request_id=req, input_mint=input_mint, output_mint=output_mint,
            in_amount=in_amt, out_amount=out_amt, min_out_amount=min_out,
            slippage_bps=slip, fee_bps=_int(d, "feeBps", required=False) or 0,
            fee_mint=str(d.get("feeMint") or ""), router=str(d.get("router") or ""),
            price_impact_pct=float(pi) if isinstance(pi, (int, float)) else None,
            transaction=tx if want_tx else None,
            last_valid_block_height=_int(d, "lastValidBlockHeight", required=False),
            expire_at=str(d["expireAt"]) if d.get("expireAt") is not None else None,
            gasless=bool(d.get("gasless")), fetched_at=self.clock(), raw=d)

    def execute(self, signed_tx_b64: str, request_id: str) -> dict:
        url = f"{self.base_url}/execute"
        data = request_json(self.transport, "POST", url, self._headers(),
                            {"signedTransaction": signed_tx_b64, "requestId": request_id},
                            timeout=max(self.timeout, 60.0))
        if not isinstance(data, dict):
            raise ValueError("execute response is not an object")
        return data
