"""Read-only Solana JSON-RPC used for status and balance reconciliation."""
from __future__ import annotations

from .http import Transport, request_json, urllib_transport


class RpcError(Exception):
    pass


class SolanaRpc:
    def __init__(self, url: str, transport: Transport = urllib_transport, timeout: float = 10.0):
        self._url = url
        self.transport = transport
        self.timeout = timeout

    def _call(self, method: str, params: list):
        d = request_json(self.transport, "POST", self._url, {},
                         {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                         timeout=self.timeout)
        if not isinstance(d, dict) or "error" in d or "result" not in d:
            raise RpcError(f"{method} failed")
        return d["result"]

    def sol_balance(self, owner: str) -> int:
        r = self._call("getBalance", [owner, {"commitment": "confirmed"}])
        return int(r["value"])

    def token_balance(self, owner: str, mint: str) -> int:
        r = self._call("getTokenAccountsByOwner",
                       [owner, {"mint": mint}, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        total = 0
        for acct in r["value"]:
            total += int(acct["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"])
        return total

    def block_height(self) -> int:
        return int(self._call("getBlockHeight", [{"commitment": "confirmed"}]))

    def signature_status(self, signature: str) -> dict | None:
        r = self._call("getSignatureStatuses", [[signature], {"searchTransactionHistory": True}])
        return r["value"][0]
