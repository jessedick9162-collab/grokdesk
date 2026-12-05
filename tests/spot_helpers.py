"""Test doubles for the spot module. No network, no real keys."""
import base64
import hashlib
import json
import urllib.parse

from grokdesk.spot import ed25519 as E
from grokdesk.spot.base58 import b58encode
from grokdesk.spot.http import TransportError
from grokdesk.spot.units import LAMPORTS_PER_SOL, SOL_MINT, USDC_MINT


def keypair(seed: bytes):
    """Test-only ed25519 key derivation + signing (RFC 8032). Never used by the app."""
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    pub = E._compress(E._mul(a, E.G))

    def sign(msg: bytes) -> bytes:
        r = E._hint(h[32:] + msg)
        R = E._compress(E._mul(r, E.G))
        s = (r + E._hint(R + pub + msg) * a) % E._Q
        return R + int.to_bytes(s, 32, "little")
    return pub, sign


def build_tx(fee_payer: bytes, nonce: int) -> tuple[str, bytes]:
    msg = (bytes([0x80, 1, 0, 1, 2]) + fee_payer + hashlib.sha256(b"prog").digest()
           + hashlib.sha256(str(nonce).encode()).digest() + bytes([0, 0]))
    return base64.b64encode(bytes([1]) + bytes(64) + msg).decode(), msg


def signed(msg: bytes, sig: bytes) -> str:
    return base64.b64encode(bytes([1]) + sig + msg).decode()


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeJupiter:
    """Callable transport mimicking GET /order and POST /execute."""

    def __init__(self, price_micro_usdc_per_sol=150_000_000):
        self.price = price_micro_usdc_per_sol
        self.calls = []
        self.n = 0
        self.override = None          # dict merged into the next order response
        self.queue = []               # per-call overrides (None = untouched), consumed first
        self.execute_result = None    # dict, or an Exception instance to raise
        self.messages = {}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body))
        parsed = urllib.parse.urlparse(url)
        if parsed.path.endswith("/order"):
            q = dict(urllib.parse.parse_qsl(parsed.query))
            amt = int(q["amount"])
            out = (amt * LAMPORTS_PER_SOL // self.price if q["inputMint"] == USDC_MINT
                   else amt * self.price // LAMPORTS_PER_SOL)
            slip = int(q["slippageBps"])
            self.n += 1
            d = {"inputMint": q["inputMint"], "outputMint": q["outputMint"], "inAmount": str(amt),
                 "outAmount": str(out), "otherAmountThreshold": str(out * (10_000 - slip) // 10_000),
                 "slippageBps": slip, "feeBps": 2, "feeMint": SOL_MINT, "router": "metis",
                 "priceImpact": -0.01, "requestId": f"req-{self.n}", "mode": "manual",
                 "transaction": None, "lastValidBlockHeight": "1000"}
            if "taker" in q:
                from grokdesk.spot.base58 import b58decode
                tx, msg = build_tx(b58decode(q["taker"]), self.n)
                d["transaction"] = tx
                self.messages[d["requestId"]] = msg
            ov = self.queue.pop(0) if self.queue else self.override
            if not self.queue and ov is self.override:
                self.override = None
            if ov:
                d.update(ov)
            return 200, json.dumps(d).encode()
        if parsed.path.endswith("/execute"):
            r = self.execute_result
            if isinstance(r, Exception):
                raise r
            return 200, json.dumps(r or {}).encode()
        return 404, b"nope"

    @property
    def executes(self):
        return [c for c in self.calls if c[1].endswith("/execute")]


class FakeRpc:
    def __init__(self, usdc=50_000_000, sol=LAMPORTS_PER_SOL // 10):
        self.usdc, self.sol = usdc, sol
        self.height = 900
        self.statuses = {}

    def token_balance(self, owner, mint):
        return self.usdc

    def sol_balance(self, owner):
        return self.sol

    def block_height(self):
        return self.height

    def signature_status(self, sig):
        return self.statuses.get(sig)


__all__ = ["keypair", "build_tx", "signed", "Clock", "FakeJupiter", "FakeRpc", "TransportError",
           "b58encode", "USDC_MINT", "SOL_MINT"]
