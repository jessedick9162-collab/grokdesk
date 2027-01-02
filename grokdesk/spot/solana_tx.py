"""Parse serialized Solana versioned transactions (legacy and v0).

Only what is needed to bind an approval to the exact message: signatures,
message bytes, header and static account keys.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass

from .base58 import b58encode


class TxError(ValueError):
    pass


def _compact_u16(buf: bytes, i: int) -> tuple[int, int]:
    val = shift = 0
    for _ in range(3):
        if i >= len(buf):
            raise TxError("truncated compact-u16")
        byte = buf[i]
        i += 1
        val |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return val, i
        shift += 7
    raise TxError("bad compact-u16")


@dataclass(frozen=True)
class ParsedTx:
    signatures: tuple[bytes, ...]
    message: bytes
    version: str                    # "legacy" or "0"
    num_required_signatures: int
    account_keys: tuple[str, ...]   # static keys, base58

    @property
    def message_sha256(self) -> str:
        return hashlib.sha256(self.message).hexdigest()

    @property
    def fee_payer(self) -> str:
        return self.account_keys[0]

    def signer_index(self, pubkey: str) -> int:
        signers = self.account_keys[: self.num_required_signatures]
        if pubkey not in signers:
            raise TxError("wallet is not a required signer of this transaction")
        return signers.index(pubkey)


def parse(raw_b64: str) -> ParsedTx:
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise TxError("transaction is not valid base64") from exc
    nsig, i = _compact_u16(raw, 0)
    end = i + 64 * nsig
    if nsig == 0 or end > len(raw):
        raise TxError("bad signature section")
    sigs = tuple(raw[i + 64 * k: i + 64 * (k + 1)] for k in range(nsig))
    msg = raw[end:]
    if not msg:
        raise TxError("empty message")
    j = 0
    if msg[0] & 0x80:
        ver = msg[0] & 0x7F
        if ver != 0:
            raise TxError(f"unsupported message version {ver}")
        version, j = "0", 1
    else:
        version = "legacy"
    if j + 3 > len(msg):
        raise TxError("truncated header")
    nreq = msg[j]
    j += 3
    nkeys, j = _compact_u16(msg, j)
    if nkeys < nreq or j + 32 * nkeys > len(msg):
        raise TxError("bad account keys")
    keys = tuple(b58encode(msg[j + 32 * k: j + 32 * (k + 1)]) for k in range(nkeys))
    if nreq != nsig:
        raise TxError("signature count does not match header")
    return ParsedTx(sigs, msg, version, nreq, keys)
