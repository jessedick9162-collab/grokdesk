import contextlib
import io
import json
import tempfile
import unittest

from grokdesk.spot import cli


class CliTest(unittest.TestCase):
    def run_cli(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv), env=env)
        return code, out.getvalue(), err.getvalue()

    def test_readiness_blocks_live_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = self.run_cli("readiness", env={"GROKDESK_DATA_DIR": d})
        self.assertEqual(code, 0)
        rep = json.loads(out)
        self.assertEqual(rep["live_execution"], "BLOCKED")
        self.assertTrue(rep["unverified"])

    def test_live_requires_explicit_flag(self):
        with self.assertRaises(SystemExit):
            self.run_cli("live", "buy", "1")

    def test_kill_switch_cli(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"GROKDESK_DATA_DIR": d}
            self.assertEqual(self.run_cli("kill", "on", "--reason", "t", env=env)[0], 0)
            code, _, err = self.run_cli("paper", "buy", "1", env=env)
            self.assertEqual(code, 2)
            self.assertIn("KillSwitchEngaged", err)

    def test_bad_amount_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, err = self.run_cli("paper", "buy", "0.0000001", env={"GROKDESK_DATA_DIR": d})
        self.assertEqual(code, 2)
        self.assertIn("UnitError", err)


if __name__ == "__main__":
    unittest.main()
