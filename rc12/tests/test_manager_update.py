"""AWGM manager-only updater: no privileged or network changes in tests."""

import contextlib
import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules import manager_update as upgrade


def make_archive(files=None, member=None):
    if files is None:
        files = {
            "manager.py": b"print('new')\n",
            "VERSION": b"1.0.0-rc.12\n",
            "awg-manager": (
                b"#!/bin/sh\nexec /usr/bin/python3 /opt/awg-easy-manager/manager.py\n"
                b"exec /usr/bin/python3 /opt/awg-easy-manager/manager.py\n"
            ),
            "modules/__init__.py": b"",
            "modules/tui_navigation.py": b"MENUS = {'settings': ('Settings', [('5','Update','@manager_update')])}\n",
            "modules/manager_update.py": b"pass\n",
            "modules/uninstall.py": b"pass\n",
            "templates/compose.yaml": b"hello\n",
            "templates/compose-fresh.yaml": b"hello\n",
        }
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, body in files.items():
            entry = tarfile.TarInfo("awgm-manager/" + name)
            entry.size = len(body)
            archive.addfile(entry, io.BytesIO(body))
        if member:
            archive.addfile(member, io.BytesIO(b"x") if member.isfile() else None)
    return output.getvalue()


class UpdateLogicTests(unittest.TestCase):
    def test_version_sorting_and_no_implicit_downgrade(self):
        ordered = ["1.0.0-rc.2", "1.0.0-rc.9", "1.0.0-rc.12", "1.0.0"]
        self.assertEqual(sorted(reversed(ordered), key=upgrade.version_key), ordered)
        with self.assertRaises(upgrade.UpdateError):
            upgrade.version_key("1.0.0-rc.bad")

    def test_release_must_expose_exact_asset_and_digest(self):
        version = "1.0.0-rc.12"
        url = f"https://github.com/bazaproject/awgm/releases/download/v{version}/{upgrade.ASSET_NAME}"
        releases = [
            {"tag_name": "v1.0.0-rc.11", "assets": []},
            {"tag_name": "v1.0.0-rc.12", "draft": False, "assets": [
                {"name": upgrade.ASSET_NAME, "digest": "sha256:" + "a"*64,
                 "size": 1234, "browser_download_url": url},
            ]},
        ]
        with patch.object(upgrade, "_read_https", return_value=json.dumps(releases).encode()):
            self.assertEqual(upgrade.latest_release()[:2], (version, url))
        releases[1]["assets"][0]["digest"] = None
        with patch.object(upgrade, "_read_https", return_value=json.dumps(releases).encode()):
            with self.assertRaises(upgrade.UpdateError):
                upgrade.latest_release()

    def test_bad_release_archive_digest_is_blocked(self):
        body = b"hello"
        upgrade.verify_download(body, hashlib.sha256(body).hexdigest(), len(body))
        with self.assertRaisesRegex(upgrade.UpdateError, "SHA-256"):
            upgrade.verify_download(body, "0"*64, len(body))

    def test_reject_tar_traversal_and_links(self):
        for name in ("awgm-manager/../../root/escape", "awgm-manager/modules/../escape"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                member = tarfile.TarInfo(name)
                member.size = 1
                archive = make_archive(member=member)
                with self.assertRaises(upgrade.UpdateError):
                    upgrade._unpack(archive, Path(temp), "1.0.0-rc.12")
        with tempfile.TemporaryDirectory() as temp:
            member = tarfile.TarInfo("awgm-manager/modules/evil")
            member.type = tarfile.SYMTYPE
            member.linkname = "/root/awg-keys"
            with self.assertRaises(upgrade.UpdateError):
                upgrade._unpack(make_archive(member=member), Path(temp), "1.0.0-rc.12")

    def test_valid_tar_can_be_staged_without_running_scripts(self):
        with tempfile.TemporaryDirectory() as temp:
            upgrade._unpack(make_archive(), Path(temp), "1.0.0-rc.12")
            self.assertTrue((Path(temp)/"modules"/"manager_update.py").is_file())
            self.assertEqual((Path(temp)/"VERSION").read_text().strip(), "1.0.0-rc.12")

    def test_archive_version_mismatch_is_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(upgrade.UpdateError, "VERSION"):
                upgrade._unpack(make_archive(), Path(temp), "1.0.0-rc.13")

    def test_no_confirmation_makes_no_changes(self):
        url = "https://github.com/bazaproject/awgm/releases/download/v1.0.0-rc.12/awgm-manager.tar.gz"
        with (
            patch.object(upgrade, "_check_system", return_value="1.0.0-rc.11"),
            patch.object(upgrade, "latest_release", return_value=("1.0.0-rc.12", url, "0"*64, 1234, "")),
            patch.object(upgrade, "_perform_update") as perform,
            patch("builtins.input", return_value="нет"),
        ):
            self.assertFalse(upgrade.update_interactive())
        perform.assert_not_called()

    def test_same_or_older_version_does_not_download(self):
        with (
            patch.object(upgrade, "_check_system", return_value="1.0.0-rc.12"),
            patch.object(upgrade, "latest_release",
                         return_value=("1.0.0-rc.11", "url", "0"*64, 1234, "")),
            patch.object(upgrade, "_perform_update") as perform,
        ):
            self.assertFalse(upgrade.update_interactive())
        perform.assert_not_called()

    def _installed_fixture(self, directory):
        manager = directory / "awg-easy-manager"
        manager.mkdir()
        (manager / "manager.py").write_text("print('old')\n")
        (manager / "VERSION").write_text("1.0.0-rc.11\n")
        (manager / "awg-manager").write_text("#!/bin/sh\n")
        return manager

    def test_atomic_exchange_preserves_running_install(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manager = self._installed_fixture(root)
            next_manager = root / ".awgm-update-next"
            next_manager.mkdir()
            (next_manager / "VERSION").write_text("1.0.0-rc.12\n")
            upgrade._exchange(manager, next_manager)
            self.assertEqual((manager/"VERSION").read_text().strip(), "1.0.0-rc.12")
            self.assertEqual((next_manager/"VERSION").read_text().strip(), "1.0.0-rc.11")
            upgrade._exchange(manager, next_manager)
            self.assertEqual((manager/"VERSION").read_text().strip(), "1.0.0-rc.11")

    def test_update_retains_old_manager_in_private_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manager = self._installed_fixture(root)
            raw = b"fake archive"
            digest = hashlib.sha256(raw).hexdigest()
            with (
                patch.object(upgrade, "MANAGER", manager),
                patch.object(upgrade, "_installer_lock", return_value=contextlib.nullcontext()),
                patch.object(upgrade, "installed_version",
                             side_effect=lambda: (manager/"VERSION").read_text().strip()),
                patch.object(upgrade, "_read_https", return_value=raw),
                patch.object(upgrade, "_check_staged_menu"),
                patch.object(upgrade, "_unpack",
                             side_effect=lambda raw, stage, version:
                                 (stage/"VERSION").write_text(version + "\n")),
            ):
                old_path = upgrade._perform_update("1.0.0-rc.11", "1.0.0-rc.12", "https://github.com/a", digest, len(raw))
            self.assertEqual((manager/"VERSION").read_text().strip(), "1.0.0-rc.12")
            self.assertTrue(old_path.is_dir())
            self.assertEqual((old_path/"VERSION").read_text().strip(), "1.0.0-rc.11")
            self.assertEqual(old_path.stat().st_mode & 0o777, 0o700)

    def test_failed_postcheck_rolls_back_old_manager(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manager = self._installed_fixture(root)
            raw = b"fake archive"
            digest = hashlib.sha256(raw).hexdigest()
            def check(stage):
                if stage == manager:
                    raise upgrade.UpdateError("Postcheck failed")
            with (
                patch.object(upgrade, "MANAGER", manager),
                patch.object(upgrade, "_installer_lock", return_value=contextlib.nullcontext()),
                patch.object(upgrade, "installed_version",
                             side_effect=lambda: (manager/"VERSION").read_text().strip()),
                patch.object(upgrade, "_read_https", return_value=raw),
                patch.object(upgrade, "_check_staged_menu", side_effect=check),
                patch.object(upgrade, "_unpack",
                             side_effect=lambda raw, stage, version:
                                 (stage/"VERSION").write_text(version + "\n")),
            ):
                with self.assertRaisesRegex(upgrade.UpdateError, "Postcheck"):
                    upgrade._perform_update("1.0.0-rc.11", "1.0.0-rc.12", "https://github.com/a", digest, len(raw))
            self.assertEqual((manager/"VERSION").read_text().strip(), "1.0.0-rc.11")
            self.assertEqual((manager/"manager.py").read_text(), "print('old')\n")


if __name__ == "__main__":
    unittest.main()
