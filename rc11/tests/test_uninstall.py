import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from modules import uninstall as removal


class UninstallTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.manager = root / "awg-easy-manager"
        self.shortcut = root / "awgm"
        self.vpn = root / "wg-easy"
        self.panel = root / "panel-https"
        self.backups = root / "awg-backups"
        self.keys = root / "awg-keys"
        self.compose = self.vpn / "compose.yaml"
        for directory in (self.manager / "modules", self.vpn / "data", self.panel,
                          self.backups, self.keys):
            directory.mkdir(mode=0o700, parents=True)
        self.manager.chmod(0o700)
        self.vpn.chmod(0o700)
        for path in (self.manager / "manager.py", self.manager / "awg-manager",
                     self.manager / "modules" / "__init__.py",
                     self.compose,
                     self.backups / "copy.tar.age", self.keys / "identity.txt"):
            path.write_text("fixture", encoding="utf-8")
            path.chmod(0o600)
        with closing(sqlite3.connect(self.vpn / "data" / "wg-easy.db")) as db:
            db.executescript("""
                CREATE TABLE general_table (id, setup_step);
                CREATE TABLE user_configs_table (id, host, port);
                CREATE TABLE interfaces_table (name, port, private_key, public_key);
                CREATE TABLE clients_table (id, interface_id, public_key, server_endpoint);
            """)
        (self.vpn / "data" / "wg-easy.db").chmod(0o600)
        self.shortcut.symlink_to(self.manager / "awg-manager")
        for name, value in {
            "MANAGER": self.manager, "VPN": self.vpn, "SHORTCUT": self.shortcut,
            "ROOT_UID": root.stat().st_uid, "BOOTSTRAP_LOCK": root / "bootstrap.lock",
        }.items():
            stack.enter_context(patch.object(removal, name, value))
        stack.enter_context(patch.object(removal.panel_https, "STATE", self.panel))
        stack.enter_context(patch.object(removal, "_compose_image", return_value=removal.IMAGE))
        stack.enter_context(patch.object(removal, "_verify_image"))
        stack.enter_context(patch.object(removal, "_owned_units", return_value=()))
        stack.enter_context(patch.object(removal, "_mounted_paths", return_value=()))
        self.inventory = stack.enter_context(patch.object(removal, "_container_inventory"))
        self.inventory.return_value = ()
        self.command = stack.enter_context(patch.object(removal, "run_checked"))

    def _installed_container(self):
        return {
            "Id": "a" * 64, "Name": "/wg-easy", "Image": removal.IMAGE,
            "ImageId": "sha256:" + "c" * 64,
            "Labels": {
                removal.COMPOSE_LABEL + key: value for key, value in {
                    "project": "wg-easy", "service": "wg-easy",
                    "project.working_dir": str(self.vpn),
                    "project.config_files": str(self.compose),
                }.items()
            },
            "Mounts": [
                {"Type": "bind", "Source": str(self.vpn / "data"),
                 "Destination": "/etc/wireguard", "RW": True},
                {"Type": "bind", "Source": "/lib/modules",
                 "Destination": "/lib/modules", "RW": False},
            ],
        }

    def test_manager_only_preserves_vpn_and_copies(self):
        self.inventory.return_value = (self._installed_container(),)
        selection = removal.SELECTIONS["remove_manager"]
        removal._apply(selection, removal._capture_plan(selection))
        self.assertFalse(self.manager.exists())
        self.assertFalse(self.shortcut.is_symlink())
        self.assertFalse(self.panel.exists())
        for path in (self.compose, self.vpn / "data" / "wg-easy.db",
                     self.backups / "copy.tar.age", self.keys / "identity.txt"):
            self.assertTrue(path.is_file())
        self.command.assert_not_called()

    def test_keep_data_removes_only_the_recognized_container_id(self):
        before = self._installed_container()
        self.inventory.return_value = (before,)
        selection = removal.SELECTIONS["remove_vpn_keep"]
        removal._apply(selection, removal._capture_plan(selection))
        self.command.assert_called_once_with(
            ["docker", "container", "rm", "--force", before["Id"]],
            "Удаление контейнера AWGM",
        )
        self.assertTrue(self.compose.is_file())
        self.assertTrue((self.vpn / "data" / "wg-easy.db").is_file())
        self.assertTrue(self.shortcut.is_symlink())

    def test_full_removal_preserves_backups_keys_and_other_vpn_files(self):
        notes = self.vpn / "notes.txt"
        notes.write_text("local notes", encoding="utf-8")
        selection = removal.SELECTIONS["remove_all"]
        removal._apply(selection, removal._capture_plan(selection))
        self.assertFalse((self.vpn / "data").exists())
        self.assertFalse(self.compose.exists())
        self.assertFalse(self.manager.exists())
        self.assertTrue(notes.is_file())
        self.assertTrue((self.backups / "copy.tar.age").is_file())
        self.assertTrue((self.keys / "identity.txt").is_file())

    def test_foreign_container_mount_and_mountpoints_block_data_removal(self):
        selection = removal.SELECTIONS["remove_vpn_data"]
        self.inventory.return_value = ({
            "Id": "b" * 64, "Name": "/other", "Labels": {},
            "Mounts": [{"Source": str(self.vpn)}],
        },)
        with self.assertRaisesRegex(RuntimeError, "другим контейнером"):
            removal._capture_plan(selection)
        self.inventory.return_value = ()
        with patch.object(removal, "_mounted_paths", return_value=(self.vpn / "data" / "mount",)):
            with self.assertRaisesRegex(RuntimeError, "точка монтирования"):
                removal._capture_plan(selection)
        self.command.assert_not_called()

    def test_foreign_container_named_wg_easy_is_never_removed(self):
        container = self._installed_container()
        container["Labels"] = {}
        self.inventory.return_value = (container,)
        with self.assertRaisesRegex(RuntimeError, "отличается от установки"):
            removal._capture_plan(removal.SELECTIONS["remove_vpn_keep"])
        self.command.assert_not_called()

    def test_unrecognized_vpn_database_and_proxy_are_rejected(self):
        database = self.vpn / "data" / "wg-easy.db"
        database.write_bytes(b"")
        with self.assertRaisesRegex(RuntimeError, "схему базы"):
            removal._capture_plan(removal.SELECTIONS["remove_vpn_data"])
        self.inventory.return_value = ({
            "Id": "d" * 64, "Name": "/awgm-panel-https", "Image": removal.IMAGE,
            "Labels": {removal.panel_https.LABEL: removal.panel_https.PROXY,
                       removal.panel_https.IP_LABEL: "8.8.4.4"},
            "Mounts": [],
        },)
        with self.assertRaisesRegex(RuntimeError, "не соответствует профилю"):
            removal._capture_plan(removal.SELECTIONS["remove_manager"])
        self.command.assert_not_called()

    def test_panel_removal_recognizes_domain_and_legacy_ip_proxies(self):
        panel_https = removal.panel_https
        proxy = {
            "Id": "d" * 64,
            "Name": f"/{panel_https.PROXY}",
            "Image": panel_https.NGINX_IMAGE,
            "Mounts": [
                {"Type": "bind", "Source": str(self.panel / relative),
                 "Destination": target, "RW": False}
                for relative, target in (
                    ("nginx", "/etc/awgm"),
                    ("webroot", panel_https.WEBROOT),
                    ("certs/archive", f"{panel_https.CERTIFICATES}/archive"),
                    ("certs/live", f"{panel_https.CERTIFICATES}/live"),
                )
            ],
        }
        for label, address in (
            (panel_https.DOMAIN_LABEL, "panel.example.com"),
            (panel_https.IP_LABEL, "8.8.4.4"),
        ):
            with self.subTest(label=label):
                proxy["Labels"] = {panel_https.LABEL: panel_https.PROXY, label: address}
                self.assertEqual(list(removal._panel_ids([proxy])), [proxy["Id"]])

        proxy["Labels"][panel_https.DOMAIN_LABEL] = "panel.example.com"
        with self.assertRaisesRegex(RuntimeError, "не соответствует профилю"):
            list(removal._panel_ids([proxy]))

    def test_vpn_data_symlink_cannot_escape_the_installation(self):
        data = self.vpn / "data"
        (data / "wg-easy.db").unlink()
        data.rmdir()
        data.symlink_to(self.backups, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "Небезопасный путь"):
            removal._capture_plan(removal.SELECTIONS["remove_vpn_data"])
        self.assertTrue((self.backups / "copy.tar.age").is_file())
        self.command.assert_not_called()

    def test_full_awg_requires_explicit_strong_confirmation(self):
        from modules.system_awg_uninstall import SystemRemovalPlan

        with (
            patch.object(removal, "prepare_system_removal",
                         return_value=SystemRemovalPlan(("amneziawg",), False, False)),
            patch.object(removal, "_check_awg_image_dependencies"),
            patch.object(removal, "is_wsl", return_value=False),
            patch.object(os, "geteuid", create=True, return_value=0),
            patch("builtins.input", return_value="ДА"),
            patch.object(removal, "remove_system_amnezia") as purge,
            redirect_stdout(io.StringIO()),
        ):
            self.assertFalse(removal.uninstall("remove_full_awg"))
        self.assertTrue(self.manager.is_dir())
        self.assertTrue(self.compose.is_file())
        purge.assert_not_called()
        self.command.assert_not_called()

    def test_full_awg_purges_only_after_container_removed(self):
        from modules.system_awg_uninstall import SystemRemovalPlan

        self.inventory.return_value = (self._installed_container(),)
        selection = removal.SELECTIONS["remove_full_awg"]
        plan_value = SystemRemovalPlan(("amneziawg",), False, False)
        with (
            patch.object(removal, "prepare_system_removal",
                         return_value=plan_value),
            patch.object(removal, "_check_awg_image_dependencies"),
            patch.object(removal, "remove_system_amnezia") as purge,
            patch.object(removal, "_remove_verified_awg_image") as image_cleanup,
        ):
            plan = removal._capture_plan(selection)
            def remove_container(command, description):
                if command[:3] == ["docker", "container", "rm"]:
                    self.inventory.return_value = ()
                return ""
            self.command.side_effect = remove_container
            removal._apply(selection, plan)
        self.command.assert_any_call(
            ["docker", "container", "rm", "--force", self._installed_container()["Id"]],
            "Удаление контейнера AWGM",
        )
        purge.assert_called_once_with(plan_value)
        image_cleanup.assert_called_once_with()
        self.assertFalse(self.manager.exists())
        self.assertFalse((self.vpn / "data").exists())
        self.assertTrue((self.keys / "identity.txt").is_file())
        self.assertTrue((self.backups / "copy.tar.age").is_file())

    def test_cancelled_data_removal_does_not_change_anything(self):
        with (
            patch.object(removal, "is_wsl", return_value=False),
            patch.object(os, "geteuid", create=True, return_value=0),
            patch("builtins.input", return_value="Да"),
            redirect_stdout(io.StringIO()),
        ):
            self.assertFalse(removal.uninstall("remove_all"))
        self.assertTrue(self.manager.is_dir())
        self.assertTrue(self.compose.is_file())
        self.command.assert_not_called()

    def test_failure_removing_container_keeps_configuration_and_manager(self):
        selection = removal.SELECTIONS["remove_all"]
        self.inventory.return_value = (self._installed_container(),)
        plan = removal._capture_plan(selection)
        self.command.side_effect = RuntimeError("Docker failed")
        with self.assertRaisesRegex(RuntimeError, "Docker failed"):
            removal._apply(selection, plan)
        self.assertTrue(self.manager.is_dir())
        self.assertTrue(self.shortcut.is_symlink())
        self.assertTrue(self.compose.is_file())
        self.assertTrue((self.vpn / "data" / "wg-easy.db").is_file())
