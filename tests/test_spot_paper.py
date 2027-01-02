import tempfile
import unittest
from pathlib import Path

from grokdesk.spot.config import Limits
from grokdesk.spot.jupiter import JupiterClient, RouteError
from grokdesk.spot.killswitch import KillSwitch
from grokdesk.spot.paper import KillSwitchEngaged, PaperEngine, new_paper_state
from grokdesk.spot.risk import RiskError
from grokdesk.spot.store import AuditLog, StateError, StateStore

from tests.spot_helpers import Clock, FakeJupiter

SOL = 10 ** 9


class PaperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.clock = Clock()
        self.fj = FakeJupiter(150_000_000)
        self.lim = Limits()
        self.engine = self.make()

    def make(self):
        client = JupiterClient(transport=self.fj, clock=self.clock)
        return PaperEngine(client, StateStore(self.tmp / "paper.json", lambda: new_paper_state(self.lim)),
                           AuditLog(self.tmp / "audit.jsonl", self.clock),
                           KillSwitch(self.tmp / "kill.json", self.clock), self.lim, self.clock)

    def test_buy_is_hypothetical_and_never_signs(self):
        f = self.engine.order("buy", 5_000_000)
        self.assertTrue(f["hypothetical"])
        self.assertIn("HYPOTHETICAL", f["label"])
        self.assertLessEqual(f["worst_case_out"], f["expected_out"])
        for method, url, _, _ in self.fj.calls:
            self.assertEqual(method, "GET")
            self.assertNotIn("taker", url)
            self.assertNotIn("/execute", url)
        st = self.engine.store.load()
        self.assertEqual(st["usdc"], 100_000_000 - 5_000_000 - f["est_network_fee_usdc"])
        self.assertEqual(st["sol"], f["expected_out"])
        self.assertEqual(st["cost_basis_usdc"], 5_000_000 + f["est_network_fee_usdc"])

    def test_buy_then_sell_accounting(self):
        self.engine.order("buy", 5_000_000)
        held = self.engine.store.load()["sol"]
        self.fj.price = 160_000_000
        f = self.engine.order("sell", held // 2)
        st = self.engine.store.load()
        self.assertEqual(st["sol"], held - held // 2)
        self.assertGreater(f["realized_pnl_usdc"], 0)
        self.engine.order("sell", st["sol"])
        st = self.engine.store.load()
        self.assertEqual((st["sol"], st["cost_basis_usdc"]), (0, 0))
        self.assertEqual(st["usdc"], 100_000_000 + st["realized_pnl_usdc"])

    def test_max_trade(self):
        with self.assertRaises(RiskError) as cm:
            self.engine.order("buy", 5_000_001)
        self.assertEqual(cm.exception.code, "max_trade")

    def test_max_open_exposure(self):
        self.engine.order("buy", 5_000_000)
        self.engine.order("buy", 4_000_000)
        with self.assertRaises(RiskError) as cm:
            self.engine.order("buy", 2_000_000)
        self.assertEqual(cm.exception.code, "max_open")

    def test_daily_loss_stop_blocks_buys_allows_reduce_only_sell(self):
        self.engine.order("buy", 5_000_000)
        self.engine.order("buy", 5_000_000)
        self.fj.price = 110_000_000          # ~27% drop -> ~2.7 USDC unrealised loss
        with self.assertRaises(RiskError) as cm:
            self.engine.order("buy", 100_000)
        self.assertIn(cm.exception.code, ("daily_loss_stop", "daily_loss"))
        self.engine.order("sell", 1_000_000)  # reducing exposure still allowed

    def test_daily_loss_resets_next_utc_day(self):
        self.engine.order("buy", 5_000_000)
        self.engine.order("buy", 5_000_000)
        self.fj.price = 110_000_000
        held = self.engine.store.load()["sol"]
        self.engine.order("sell", held // 2)
        with self.assertRaises(RiskError):
            self.engine.order("buy", 100_000)
        self.clock.t += 86_400
        self.engine.order("buy", 100_000)

    def test_slippage_cap_never_raised(self):
        self.fj.override = {"slippageBps": 51}
        with self.assertRaises(RouteError):
            self.engine.order("buy", 1_000_000)
        self.assertIn("slippageBps=50", self.fj.calls[-1][1])

    def test_rejected_route(self):
        self.fj.override = {"errorCode": 3}
        with self.assertRaises(RouteError):
            self.engine.order("buy", 1_000_000)
        self.assertEqual(self.engine.store.load()["fills"], 0)

    def test_stale_quote_rejected(self):
        real = self.engine.client.parse_order

        def stale(*a, **k):
            q = real(*a, **k)
            self.clock.t += 16
            return q
        self.engine.client.parse_order = stale
        with self.assertRaises(RouteError):
            self.engine.order("buy", 1_000_000)

    def test_replayed_quote_rejected(self):
        self.engine.order("buy", 1_000_000)
        self.fj.queue = [None, {"requestId": "req-1"}]     # mark quote, then the trade quote
        with self.assertRaises(RouteError):
            self.engine.order("buy", 1_000_000)

    def test_missing_mark_fails_closed(self):
        self.engine.order("buy", 1_000_000)
        self.fj.override = {"outAmount": None}    # mark quote is requested first
        with self.assertRaises(RouteError):
            self.engine.order("buy", 1_000_000)

    def test_kill_switch_blocks_without_liquidating(self):
        self.engine.order("buy", 1_000_000)
        before = self.engine.store.load()
        self.engine.kill.set(True, "test")
        n = len(self.fj.calls)
        for side, amt in (("buy", 1_000_000), ("sell", 1)):
            with self.assertRaises(KillSwitchEngaged):
                self.engine.order(side, amt)
        self.assertEqual(len(self.fj.calls), n)
        self.assertEqual(self.engine.store.load(), before)
        self.engine.kill.set(False)
        self.engine.order("buy", 1_000_000)

    def test_unreadable_kill_switch_fails_closed(self):
        (self.tmp / "kill.json").write_text("{garbage")
        with self.assertRaises(KillSwitchEngaged):
            self.engine.order("buy", 1_000_000)

    def test_persists_across_restart(self):
        self.engine.order("buy", 5_000_000)
        self.engine.order("buy", 4_000_000)
        again = self.make()
        self.assertEqual(again.store.load(), self.engine.store.load())
        with self.assertRaises(RiskError):
            again.order("buy", 2_000_000)

    def test_corrupt_or_inconsistent_state_fails_closed(self):
        (self.tmp / "paper.json").write_text("not json")
        with self.assertRaises(StateError):
            self.engine.order("buy", 1_000_000)
        st = new_paper_state(self.lim)
        st["usdc"] = -1
        self.engine.store.save(st)
        with self.assertRaises(StateError):
            self.engine.order("buy", 1_000_000)

    def test_cannot_oversell(self):
        with self.assertRaises(RiskError):
            self.engine.order("sell", 1)

    def test_audit_records_fills_and_rejections(self):
        self.engine.order("buy", 1_000_000)
        with self.assertRaises(RiskError):
            self.engine.order("buy", 9_000_000)
        events = [r["event"] for r in self.engine.audit.read()]
        self.assertEqual(events, ["paper_fill", "paper_order_rejected"])


if __name__ == "__main__":
    unittest.main()
