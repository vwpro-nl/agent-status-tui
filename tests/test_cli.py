import io
import os
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentstatus import cli


class CliTests(unittest.TestCase):
    def test_paint_fills_exact_62_by_7_without_a_line_feed(self):
        frame = "\n".join(f"{i}" + " " * 61 for i in range(7))
        out = cli.paint(frame)
        # no line feed or carriage return anywhere: nothing can scroll the pane
        self.assertNotIn("\n", out)
        self.assertNotIn("\r", out)
        # every line at its own row from column 1, erased to the end of the line
        for row in range(1, 8):
            self.assertIn(f"\x1b[{row};1H{row - 1}", out)
        self.assertEqual(out.count("\x1b[K"), 7)
        self.assertTrue(out.startswith("\x1b[H"))
        self.assertTrue(out.endswith("\x1b[J"))

    def test_interactive_run_turns_autowrap_off_and_restores_it(self):
        import inspect
        source = inspect.getsource(cli.main)
        self.assertIn("CURSOR_HIDE + AUTOWRAP_OFF", source)
        self.assertIn("AUTOWRAP_ON + CURSOR_SHOW", source)
        self.assertEqual(cli.AUTOWRAP_OFF, "\x1b[?7l")
        self.assertEqual(cli.AUTOWRAP_ON, "\x1b[?7h")

    def test_once_renders_a_single_frame_from_a_single_collect(self):
        calls = {"collect": 0}
        real_collect = cli.collect

        def counting_collect(env, now, previous=None):
            calls["collect"] += 1
            return []

        cli.collect = counting_collect
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["--once"])
        finally:
            cli.collect = real_collect

        self.assertEqual(rc, 0)
        self.assertEqual(calls["collect"], 1)
        self.assertIn("AGENT STATUS", buf.getvalue())

    def test_refresh_is_gated_on_next_refresh_at_not_every_heartbeat(self):
        # A direct read of the loop's intent: collect runs once at startup and
        # then only when time.time() >= next_refresh_at.  We assert the source
        # guards the refresh call with that comparison.
        import inspect

        source = inspect.getsource(cli.main)
        self.assertIn("time.time() >= next_refresh_at", source)
        self.assertIn("tick_deadline = time.monotonic() + 1.0", source)

    def test_normal_status_route_never_imports_or_runs_keepalive(self):
        import subprocess
        real_popen = subprocess.Popen
        def forbidden_probe(*args, **kwargs):
            raise AssertionError("normal status route started a subprocess/probe")
        real_collect = cli.collect
        cli.collect = lambda env, now, previous=None: []
        subprocess.Popen = forbidden_probe
        try:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--once"]), 0)
        finally:
            cli.collect = real_collect
            subprocess.Popen = real_popen
        import inspect
        self.assertIn('effective_argv[0] == "keepalive"', inspect.getsource(cli.main))

    def test_normal_status_route_never_imports_keepalive_module(self):
        import subprocess
        import sys
        script = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "from agentstatus import cli\n"
            "cli.collect = lambda env, now, previous=None: []\n"
            "cli.main(['--once'])\n"
            "assert not any(name == 'agentstatus.keepalive' or name.startswith('agentstatus.keepalive.') "
            "for name in sys.modules), sorted(sys.modules)\n"
            "print('OK')\n"
        ) % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK", result.stdout)

    def test_normal_status_route_never_imports_or_runs_doctor(self):
        import subprocess
        real_popen = subprocess.Popen
        def forbidden_probe(*args, **kwargs):
            raise AssertionError("normal status route started a subprocess/probe")
        real_collect = cli.collect
        cli.collect = lambda env, now, previous=None: []
        subprocess.Popen = forbidden_probe
        try:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--once"]), 0)
        finally:
            cli.collect = real_collect
            subprocess.Popen = real_popen
        import inspect
        self.assertIn('effective_argv[0] == "doctor"', inspect.getsource(cli.main))

    def test_normal_status_route_never_imports_doctor_module(self):
        import subprocess
        import sys
        script = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "from agentstatus import cli\n"
            "cli.collect = lambda env, now, previous=None: []\n"
            "cli.main(['--once'])\n"
            "assert 'agentstatus.doctor' not in sys.modules, sorted(sys.modules)\n"
            "print('OK')\n"
        ) % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
