import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from grokdesk.spot.base58 import b58encode
from grokdesk.spot.config import Limits, Settings
from grokdesk.spot.http import TransportError
from grokdesk.spot.jupiter import JupiterClient, RouteError
from grokdesk.spot.killswitch import KillSwitch
from grokdesk.spot.live import (AmbiguousSubmission, DuplicateSubmission, LiveBlocked, LiveEngine,
                                SigningRejected, new_live_state)
from grokdesk.spot.risk import RiskError
from grokdesk.spot.store import AuditLog, StateStore

from tests.spot_helpers import Clock, FakeJupiter, FakeRpc, keypair, signed

PUB, SIGN = keypair(b"grokdesk-test-wallet")
WALLET = b58encode(PUB)
_, OTHER_SIGN = keypair(b"someone-else")


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.clock, self.fj, self.rpc = Clock(), FakeJupiter(150_000_000), FakeRpc()
        self.settings = Settings(self.tmp, None, True, WALLET, "https://rpc.invalid/?api-key=x")
        self.engine = self.make()

    def make(self, settings=None):
        s = settings or self.settings
        return LiveEngine(s, Limits(), JupiterClient(transport=self.fj, clock=self.clock), self.rpc,
                          StateStore(self.tmp / "live.json", lambda: new_live_state(s.wallet_pubkey)),
                          AuditLog(self.tmp / "audit.jsonl", self.clock), KillSwitch(self.tmp / "kill.json"),
                          self.clock)

    def ready(self):
        self.assertTrue(self.engine.reconcile()["ok"])

    def prepare_and_sign(self, side="buy", amount=5_000_000, signer=SIGN):
        p = self.engine.prepare(side, amount)
        msg = self.fj.messages[p["binding"]["request_id"]]
        return p, signed(msg, signer(msg))

    def success(self, p):
        b = p["binding"]
        self.fj.execute_result = {"status": "Success", "code": 0, "signature": "sigX",
                                  "totalInputAmount": str(b["in_amount"]), "totalOutputAmount": str(b["expected_out"])}

    # -- gating -------------------------------------------------------------
    def test_disabled_by_default(self):
        eng = self.make(replace(self.settings, live_enabled=False))
        eng.reconcile()
        with self.assertRaises(LiveBlocked):
            eng.prepare("buy", 1_000_000)
        self.assertFalse(any("taker" in c[1] for c in self.fj.calls))

    def test_requires_reconciliation_and_freshness(self):
        with self.assertRaises(LiveBlocked):
            self.engine.prepare("buy", 1_000_000)
        self.ready()
        self.clock.t += 301
        with self.assertRaises(LiveBlocked):
            self.engine.prepare("buy", 1_000_000)

    def test_kill_switch_blocks_prepare_and_submit(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        self.engine.kill.set(True, "stop")
        with self.assertRaises(LiveBlocked):
            self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        with self.assertRaises(LiveBlocked):
            self.engine.prepare("buy", 1_000_000)
        self.assertEqual(self.fj.executes, [])

    # -- happy path -------------------------------------------------------
    def test_full_flow_then_reconcile(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        self.assertTrue(Path(p["unsigned_tx_file"]).exists())
        self.success(p)
        r = self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        self.assertEqual(r["status"], "confirmed")
        self.assertEqual(len(self.fj.executes), 1)
        body = json.loads(self.fj.executes[0][3])
        self.assertEqual(body["requestId"], p["binding"]["request_id"])
        with self.assertRaises(LiveBlocked):         # must reconcile after every submission
            self.engine.prepare("buy", 1_000_000)
        self.rpc.usdc -= p["binding"]["in_amount"]
        self.rpc.sol += p["binding"]["expected_out"] - 5000
        self.assertTrue(self.engine.reconcile()["ok"])
        st = self.engine.store.load()
        self.assertEqual(st["position_sol"], p["binding"]["expected_out"])
        audit = (self.tmp / "audit.jsonl").read_text()
        self.assertNotIn("api-key", audit)
        self.assertNotIn(tx, audit)

    # -- limits -------------------------------------------------------------
    def test_risk_limits_apply_live(self):
        self.ready()
        with self.assertRaises(RiskError):
            self.engine.prepare("buy", 6_000_000)
        with self.assertRaises(RiskError):
            self.engine.prepare("sell", 1)          # can't sell gas SOL not bought here

    def test_one_approval_at_a_time_and_expiry(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        with self.assertRaises(LiveBlocked):
            self.engine.prepare("buy", 1_000_000)
        self.clock.t += 46
        with self.assertRaises(RouteError):
            self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        self.assertEqual(self.fj.executes, [])

    # -- signing rejection ------------------------------------------------
    def test_wrong_confirm_code(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        with self.assertRaises(SigningRejected):
            self.engine.submit(p["approval_id"], tx, "0000000000")
        self.assertEqual(self.fj.executes, [])

    def test_unsigned_wrong_signer_and_tampered(self):
        cases = {
            "unsigned": lambda msg: signed(msg, bytes(64)),
            "other key": lambda msg: signed(msg, OTHER_SIGN(msg)),
            "tampered": lambda msg: signed(msg[:-1] + b"\x01", SIGN(msg[:-1] + b"\x01")),
        }
        for name, make in cases.items():
            with self.subTest(name):
                self.setUp()
                self.ready()
                p = self.engine.prepare("buy", 1_000_000)
                msg = self.fj.messages[p["binding"]["request_id"]]
                with self.assertRaises(SigningRejected):
                    self.engine.submit(p["approval_id"], make(msg), p["confirm_code"])
                self.assertEqual(self.fj.executes, [])
                self.assertEqual(self.engine.store.load()["approvals"][p["approval_id"]]["status"], "rejected")

    # -- duplicates / ambiguity -------------------------------------------
    def test_duplicate_submission_rejected(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        self.success(p)
        self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        with self.assertRaises(DuplicateSubmission):
            self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        self.assertEqual(len(self.fj.executes), 1)

    def test_timeout_is_ambiguous_blocks_and_survives_restart(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        self.fj.execute_result = TransportError("timeout")
        with self.assertRaises(AmbiguousSubmission):
            self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        restarted = self.make()
        self.assertTrue(any("unresolved" in b for b in restarted.blockers()))
        with self.assertRaises(LiveBlocked):
            restarted.prepare("buy", 1_000_000)
        r = restarted.reconcile()                    # not landed, still within block height
        self.assertFalse(r["ok"])
        self.rpc.height = 1001                       # past lastValidBlockHeight: can never land
        self.assertTrue(restarted.reconcile()["ok"])  # balances unchanged -> clean

    def test_ambiguous_that_landed_needs_human_acceptance(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        self.fj.execute_result = {"status": "Failed", "code": -1001, "signature": "sigY"}
        with self.assertRaises(AmbiguousSubmission):
            self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        self.rpc.statuses["sigY"] = {"confirmationStatus": "finalized", "err": None}
        self.rpc.usdc -= 5_000_000
        r = self.engine.reconcile()
        self.assertFalse(r["ok"])
        self.assertEqual(r["landed_unverified"], [p["approval_id"]])
        self.assertTrue(self.engine.reconcile(accept_onchain=True)["ok"])

    def test_definitive_failure_and_crash_before_response(self):
        self.ready()
        p, tx = self.prepare_and_sign()
        self.fj.execute_result = {"status": "Failed", "code": -1005, "signature": "sigZ"}
        r = self.engine.submit(p["approval_id"], tx, p["confirm_code"])
        self.assertEqual(r["status"], "failed")
        self.assertTrue(self.engine.reconcile()["ok"])
        # simulate a crash after the durable 'submitting' write
        p2, tx2 = self.prepare_and_sign(amount=1_000_000)
        st = self.engine.store.load()
        st["approvals"][p2["approval_id"]]["status"] = "submitting"
        self.engine.store.save(st)
        with self.assertRaises(DuplicateSubmission):
            self.make().submit(p2["approval_id"], tx2, p2["confirm_code"])

    def test_balance_mismatch_blocks(self):
        self.ready()
        self.rpc.usdc -= 1                            # one micro-USDC unexplained
        self.assertFalse(self.engine.reconcile()["ok"])
        with self.assertRaises(LiveBlocked):
            self.engine.prepare("buy", 1_000_000)
        self.assertTrue(self.engine.reconcile(accept_onchain=True)["ok"])

    def test_different_wallet_state_refused(self):
        self.ready()
        other = self.make(replace(self.settings, wallet_pubkey=b58encode(keypair(b"x")[0])))
        with self.assertRaises(LiveBlocked):
            other.prepare("buy", 1_000_000)


if __name__ == "__main__":
    unittest.main()
