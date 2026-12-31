"""Check the readiness watcher's exit status without contacting a server."""
from contextlib import nullcontext, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import runpy
import signal
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "watch.py"


class WatchTests(unittest.TestCase):
    def run_watcher(self, probe):
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        output = StringIO()
        with patch.object(sys, "argv", [str(SCRIPT), "http://127.0.0.1/ready"]), \
                patch("urllib.request.urlopen", side_effect=probe) as request, \
                redirect_stdout(output), self.assertRaises(SystemExit) as result:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        request.assert_called_once()
        return result.exception.code, output.getvalue()

    def stop_during_probe(self):
        if os.name == "nt":
            # Windows does not deliver SIGTERM like the Linux CI runner.
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        else:
            signal.raise_signal(signal.SIGTERM)

    def test_stop_before_first_probe_is_incomplete(self):
        def stop_immediately(sig, handler):
            if sig == signal.SIGTERM:
                handler(sig, None)

        with patch.object(sys, "argv", [str(SCRIPT), "http://127.0.0.1/ready"]), \
                patch("signal.signal", side_effect=stop_immediately), \
                patch("urllib.request.urlopen", side_effect=AssertionError("unexpected call")), \
                self.assertRaisesRegex(SystemExit, "No readiness probe completed"):
            runpy.run_path(str(SCRIPT), run_name="__main__")

    def test_sigterm_does_not_hide_a_failed_probe(self):
        def probe(url, timeout):
            self.stop_during_probe()
            raise TimeoutError("probe timed out")

        status, output = self.run_watcher(probe)
        self.assertEqual(status, 1)
        self.assertIn("1 failed", output)
        self.assertIn("probe timed out", output)

    def test_sigterm_allows_a_successful_probe_to_finish(self):
        finished = []

        def probe(url, timeout):
            self.stop_during_probe()
            finished.append(url)
            return nullcontext(SimpleNamespace(status=200))

        status, output = self.run_watcher(probe)
        self.assertEqual(status, 0)
        self.assertEqual(len(finished), 1)
        self.assertIn("0 failed", output)
