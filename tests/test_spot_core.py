import base64
import unittest

from grokdesk.spot import ed25519, solana_tx
from grokdesk.spot.base58 import b58decode, b58encode
from grokdesk.spot.config import Limits, limits_from_env, settings_from_env
from grokdesk.spot.jupiter import JupiterClient, RouteError
from grokdesk.spot.store import redact
from grokdesk.spot.units import SOL_MINT, USDC_MINT, UnitError, from_base, lamports_to_micro_usdc, to_base

from tests.spot_helpers import FakeJupiter, build_tx, keypair, signed


class UnitsTest(unittest.TestCase):
    def test_conversions_exact(self):
        self.assertEqual(to_base("5", 6), 5_000_000)
        self.assertEqual(to_base("0.000000001", 9), 1)
        self.assertEqual(str(from_base(1_500_000, 6)), "1.500000")
        self.assertEqual(lamports_to_micro_usdc(10_000, 150_000_000), 1500)

    def test_rejects_bad_amounts(self):
        for bad in ("0", "-1", "abc", "nan", "inf", "0.0000001"):
            with self.subTest(bad=bad), self.assertRaises(UnitError):
                to_base(bad, 6)
        with self.assertRaises(UnitError):
            to_base(1.5, 6)

    def test_base58_roundtrip(self):
        self.assertEqual(b58decode(SOL_MINT)[:1], b"\x06")
        for raw in (b"\0\0abc", bytes(32), bytes(range(32))):
            self.assertEqual(b58decode(b58encode(raw)), raw)


class Ed25519Test(unittest.TestCase):
    def test_rfc8032_vector_1(self):
        pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertTrue(ed25519.verify(pub, b"", sig))
        self.assertFalse(ed25519.verify(pub, b"x", sig))
        self.assertFalse(ed25519.verify(pub, b"", bytes(64)))

    def test_helper_signer_matches_rfc(self):
        pub, sign = keypair(bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"))
        self.assertEqual(pub.hex(), "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        self.assertTrue(ed25519.verify(pub, b"msg", sign(b"msg")))


class TxParseTest(unittest.TestCase):
    def test_parse_v0(self):
        pub, sign = keypair(b"t")
        tx_b64, msg = build_tx(pub, 1)
        tx = solana_tx.parse(tx_b64)
        self.assertEqual(tx.version, "0")
        self.assertEqual(tx.fee_payer, b58encode(pub))
        self.assertEqual(tx.signer_index(b58encode(pub)), 0)
        self.assertEqual(solana_tx.parse(signed(msg, sign(msg))).message_sha256, tx.message_sha256)
        with self.assertRaises(solana_tx.TxError):
            tx.signer_index(SOL_MINT)

    def test_rejects_garbage(self):
        for bad in ("!!!", base64.b64encode(b"\x01" + bytes(10)).decode(), base64.b64encode(b"").decode()):
            with self.subTest(bad=bad), self.assertRaises(solana_tx.TxError):
                solana_tx.parse(bad)


class QuoteParseTest(unittest.TestCase):
    def setUp(self):
        self.fj = FakeJupiter()
        self.c = JupiterClient(transport=self.fj)

    def test_quote_only_has_no_taker_or_tx(self):
        q = self.c.order(USDC_MINT, SOL_MINT, 5_000_000, 50)
        self.assertIsNone(q.transaction)
        self.assertEqual(q.out_amount, 5_000_000 * 10**9 // 150_000_000)
        url = self.fj.calls[0][1]
        self.assertIn("/swap/v2/order?", url)
        self.assertIn("slippageBps=50", url)
        self.assertNotIn("taker", url)
        self.assertNotIn("x-api-key", self.fj.calls[0][2])

    def test_api_key_sent_as_header_only(self):
        JupiterClient(api_key="k-123", transport=self.fj).order(USDC_MINT, SOL_MINT, 1, 50)
        method, url, headers, _ = self.fj.calls[-1]
        self.assertEqual(headers["x-api-key"], "k-123")
        self.assertNotIn("k-123", url)

    def test_rejections(self):
        cases = [{"errorCode": 1, "transaction": ""}, {"inputMint": SOL_MINT}, {"inAmount": "1"},
                 {"outAmount": "0"}, {"slippageBps": 300}, {"requestId": ""}, {"outAmount": None},
                 {"otherAmountThreshold": "999999999999"}]
        for override in cases:
            with self.subTest(override=override):
                self.fj.override = override
                with self.assertRaises(RouteError):
                    self.c.order(USDC_MINT, SOL_MINT, 5_000_000, 50)

    def test_taker_requires_built_transaction(self):
        self.fj.override = {"transaction": "", "errorCode": None}
        with self.assertRaises(RouteError):
            self.c.order(USDC_MINT, SOL_MINT, 5_000_000, 50, taker=SOL_MINT)


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        lim = Limits()
        self.assertEqual((lim.paper_start_usdc, lim.max_trade_usdc, lim.max_open_usdc,
                          lim.daily_loss_usdc, lim.max_slippage_bps), (100e6, 5e6, 10e6, 2e6, 50))
        self.assertFalse(settings_from_env({}).live_enabled)
        self.assertFalse(settings_from_env({"GROKDESK_LIVE_TRADING": "true"}).live_enabled)
        with self.assertRaises(ValueError):
            limits_from_env({"GROKDESK_MAX_SLIPPAGE_BPS": "-5"})

    def test_secrets_not_in_repr_or_audit(self):
        s = settings_from_env({"JUPITER_API_KEY": "sekrit", "SOLANA_RPC_URL": "https://x/?api-key=sekrit"})
        self.assertNotIn("sekrit", repr(s))
        self.assertEqual(redact({"api_key": "a", "nested": {"rpc_url": "b"}, "ok": 1}),
                         {"api_key": "[redacted]", "nested": {"rpc_url": "[redacted]"}, "ok": 1})


if __name__ == "__main__":
    unittest.main()
