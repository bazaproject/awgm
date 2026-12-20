"""Read-only local-network routing wizard and diagnostics regression tests."""

import contextlib
import ipaddress
import io
import subprocess
import unittest
from unittest.mock import patch

from modules import lan_access as lan


def completed(args=None, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args or [], returncode, stdout, stderr)


class LanPlannerTests(unittest.TestCase):
    def test_exact_peer_routes_for_router_and_admin(self):
        plan = lan.build_plan(
            "10.8.0.0/24", "10.8.0.5", "10.8.0.3",
            "10.10.6.0/24,10.10.2.0/24", "10.10.6.1",
        )
        message = lan.render_plan(plan)
        self.assertIn("Server Allowed IPs:", message)
        self.assertIn("Allowed IPs:", message)
        self.assertIn("10.10.6.0/24, 10.10.2.0/24", message)
        self.assertIn("10.8.0.5/32", message)
        self.assertIn("10.8.0.3/32", message)
        self.assertIn("10.10.6.1", message)
        self.assertIn("НЕ меняет", message)
        self.assertEqual(len(plan.networks), 2)

    def test_default_route_public_network_and_overlap_are_rejected(self):
        cases = [
            ("0.0.0.0/0", "10.8.0.5", "10.8.0.3", "192.168.1.0/24"),
            ("10.8.0.0/24", "10.8.0.5", "10.8.0.3", "0.0.0.0/0"),
            ("10.8.0.0/24", "10.8.0.5", "10.8.0.3", "8.8.8.0/24"),
            ("10.8.0.0/24", "10.8.0.5", "10.8.0.3", "10.8.0.0/25"),
            ("10.8.0.0/24", "10.8.0.5", "10.8.0.3", "10.10.6.0/24,10.10.6.0/25"),
            ("10.8.0.0/24", "10.8.0.3", "10.8.0.3", "192.168.1.0/24"),
            ("10.8.0.0/24", "10.8.1.5", "10.8.0.3", "192.168.1.0/24"),
            ("10.8.0.0/24", "10.8.0.5", "10.8.0.3", "192.168.1.1/24"),
        ]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(ValueError):
                lan.build_plan(*data)

    def test_invalid_router_lan_ip_and_ipv6_are_rejected(self):
        with self.assertRaises(ValueError):
            lan.build_plan("10.8.0.0/24", "10.8.0.5", "10.8.0.3",
                           "192.168.50.0/24", "192.168.60.1")
        with self.assertRaises(ValueError):
            lan.build_plan("fd00::/64", "10.8.0.5", "10.8.0.3",
                           "192.168.50.0/24")

    def test_no_access_changes_without_input(self):
        with patch("builtins.input", return_value=""), \
             patch.object(lan, "_run") as run, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(lan.plan_interactive())
        run.assert_not_called()


class LanReachabilityTests(unittest.TestCase):
    def test_parse_awg_allowed_ips_without_exposing_public_keys(self):
        output = "sensitive-public-key-A\t10.8.0.5/32 10.10.6.0/24\n" \
                 "sensitive-public-key-B\t10.8.0.3/32,192.168.0.0/16\n"
        matched = lan._match_allowed_ips(output, ipaddress.ip_address("10.10.6.104"))
        self.assertEqual(matched, ("10.10.6.0/24",))
        self.assertNotIn("sensitive-public-key", " ".join(matched))

    def test_network_target_and_tcp_port_validation(self):
        self.assertEqual(str(lan._private_target("10.10.6.104")), "10.10.6.104")
        self.assertEqual(lan._port("3389"), 3389)
        self.assertIsNone(lan._port(""))
        for value in ("8.8.8.8", "127.0.0.1", "224.0.0.1", "bad", "::1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                lan._private_target(value)
        for value in ("0", "65536", "80;echo", "bad", "-2"):
            with self.subTest(port=value), self.assertRaises(ValueError):
                lan._port(value)

    def test_no_remote_docker_context(self):
        with patch.dict(lan.os.environ, {"DOCKER_HOST": "tcp://example.test:2375"}), \
             patch.object(lan, "_docker") as docker, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(lan._available_docker())
        docker.assert_not_called()

    def test_docker_missing_is_read_only_failure(self):
        with patch.dict(lan.os.environ, {}, clear=True), \
             patch.object(lan.shutil, "which", return_value=None), \
             patch.object(lan, "_docker") as docker, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(lan._available_docker())
        docker.assert_not_called()

    def test_one_host_probe_uses_bounded_explicit_docker_exec(self):
        ip = ipaddress.ip_address("10.10.6.104")
        calls = []
        def execute(command, timeout=8):
            calls.append((command, timeout))
            if command[:2] == ["container", "inspect"]:
                return completed(command, stdout="true\n")
            if "route" in command:
                return completed(command, stdout="10.10.6.104 dev wg0 src 10.8.0.1\n")
            if "allowed-ips" in command:
                return completed(command, stdout="test-key 10.10.6.0/24\n")
            if "ping" in command:
                return completed(command, returncode=1, stderr="timeout")
            if "node" in command:
                return completed(command, returncode=3)
            raise AssertionError("Unexpected action: " + repr(command))
        output = io.StringIO()
        with patch.dict(lan.os.environ, {}, clear=True), \
             patch.object(lan.shutil, "which", return_value="/usr/bin/docker"), \
             patch.object(lan, "_docker", side_effect=execute), \
             contextlib.redirect_stdout(output):
            self.assertTrue(lan.diagnose_target(ip, 3389))
        self.assertEqual(len(calls), 5)
        for cmd, timeout in calls:
            self.assertLessEqual(timeout, 8)
            self.assertNotIn("sh", cmd)
            self.assertNotIn("bash", cmd)
            self.assertNotIn("rm", cmd)
            self.assertTrue(cmd[:2] == ["container", "inspect"] or
                            cmd[:2] == ["exec", "wg-easy"])
        self.assertIn("порт закрыт", output.getvalue())
        self.assertIn("ICMP: хост может блокировать ping", output.getvalue())
        self.assertNotIn("test-key", output.getvalue())

    def test_incomplete_probe_does_not_claim_network_outage(self):
        out = io.StringIO()
        with patch.object(lan, "_available_docker", return_value=True), \
             patch.object(lan, "_docker", return_value=None), \
             contextlib.redirect_stdout(out):
            self.assertTrue(lan.diagnose_target(ipaddress.ip_address("192.168.50.10"), 443))
        self.assertIn("НЕ ПРОВЕРЕНО", out.getvalue())
        self.assertIn("не подтверждает доступ с телефона", out.getvalue())

    def test_probe_invalid_input_cannot_run_docker(self):
        with patch("builtins.input", side_effect=["8.8.8.8", "22"]), \
             patch.object(lan, "_docker") as docker, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(lan.probe_interactive())
        docker.assert_not_called()

    def test_private_target_missing_is_not_a_network_failure(self):
        self.assertEqual(lan._tcp_result(3).startswith("[ИНФО]"), True)
        self.assertIn("тайм-аут", lan._tcp_result(4))
        self.assertIn("НЕ ОПРЕДЕЛЕНО", lan._tcp_result(127))


if __name__ == "__main__":
    unittest.main()
