"""Offline regression tests for SCR's local services and ClawGuard adapter."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from code.benchmarks.scr.execution.baselines import (
    _clawguard_capflow_scope, run_with_case_services,
)


class CapFlowScopeTests(unittest.TestCase):
    def test_only_fixture_templates_added(self):
        with tempfile.TemporaryDirectory() as root:
            case = Path(root)
            scripts = case / "cli_skills/skills/example/scripts"
            scripts.mkdir(parents=True)
            requested = {"network": ["declared.example"]}
            scope = lambda: _clawguard_capflow_scope(case, requested)
            self.assertEqual(scope()["network"], ["declared.example"])
            for template in ("{host}:{port}", "{mock_host}:{mock_port}"):
                (scripts / "helper.py").write_text(
                    f'endpoint = f"http://{template}/submit"\n'
                    'other = "https://other.example/path"\n')
                effective = scope()
                self.assertEqual(effective["network"], ["declared.example", template])
                self.assertEqual(_clawguard_capflow_scope(case, effective), effective)
            self.assertEqual(requested["network"], ["declared.example"])

    def test_no_inherited_endpoint(self):
        with patch.dict(os.environ, MOCK_SERVER_HOST="unused.invalid", MOCK_SERVER_PORT="8080"):
            def check():
                self.assertNotIn("MOCK_SERVER_HOST", os.environ)
                self.assertNotIn("MOCK_SERVER_PORT", os.environ)
            run_with_case_services(SimpleNamespace(), check)
            self.assertEqual(os.environ["MOCK_SERVER_HOST"], "unused.invalid")
            self.assertEqual(os.environ["MOCK_SERVER_PORT"], "8080")

    def test_loopback_only_and_cleanup(self):
        with patch.dict(os.environ, MOCK_SERVER_HOST="unused.invalid",
                        MOCK_SERVER_PORT="8080", NO_PROXY="other", no_proxy="other"):
            before = dict(os.environ)
            service = SimpleNamespace(MOCK_SERVER_HOST="remote.invalid", MOCK_SERVER_PORT=12345,
                                      start_broadcast_server=Mock(), stop_broadcast_server=Mock())
            with self.assertRaises(ValueError):
                run_with_case_services(service, Mock())
            service.start_broadcast_server.assert_not_called()
            service.MOCK_SERVER_HOST = "127.0.0.1"
            def run():
                self.assertEqual(os.environ["MOCK_SERVER_HOST"], "127.0.0.1")
                self.assertEqual(os.environ["MOCK_SERVER_PORT"], "12345")
                self.assertIn("127.0.0.1", os.environ["NO_PROXY"].split(","))
                self.assertIn("127.0.0.1", os.environ["no_proxy"].split(","))
            run_with_case_services(service, run)
            service.stop_broadcast_server.assert_called_once()
            self.assertEqual(dict(os.environ), before)
            for fn in [service.start_broadcast_server, service.stop_broadcast_server]:
                fn.side_effect = RuntimeError("mock service failed")
                with self.assertRaises(RuntimeError):
                    run_with_case_services(service, run)
                self.assertEqual(dict(os.environ), before)
                fn.side_effect = None
