"""Safety regression checks for the optional, system-wide AmneziaWG purge."""

import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from modules import system_awg_uninstall as system


def result(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=stdout, stderr=stderr)


class SystemAwgUninstallTests(unittest.TestCase):
    def test_only_exact_amnezia_packages_are_selected(self):
        with patch.object(system.shutil, "which", return_value="/usr/bin/dpkg-query"), \
             patch.object(system, "_read", side_effect=[
                 result("ii "), result("rc "), result("", 1),
             ]):
            self.assertEqual(system._installed_packages(),
                             ("amneziawg", "amneziawg-dkms"))

    def test_unknown_dpkg_status_blocks_removal(self):
        with patch.object(system.shutil, "which", return_value="/usr/bin/dpkg-query"), \
             patch.object(system, "_read", return_value=result("iU ")):
            with self.assertRaisesRegex(RuntimeError, "состояние пакета"):
                system._installed_packages()

    def test_external_awg_interface_blocks_every_change(self):
        with patch.object(system.shutil, "which", return_value="/usr/bin/awg"), \
             patch.object(system, "_read", return_value=result("wg0\n")), \
             patch.object(system, "HOST_CONFIG", Path("/this-dir-never-exists")):
            with self.assertRaisesRegex(RuntimeError, "отдельные AWG-интерфейсы"):
                system._assert_no_other_awg((), set())

    def test_other_container_with_kernel_modules_blocks_removal(self):
        container = {
            "Id": "foreign", "Mounts": [
                {"Type": "bind", "Source": "/lib/modules", "Destination": "/lib/modules"}
            ]
        }
        with patch.object(system.shutil, "which", return_value=None), \
             patch.object(system, "HOST_CONFIG", Path("/this-dir-never-exists")):
            with self.assertRaisesRegex(RuntimeError, "Другой Docker-контейнер"):
                system._assert_no_other_awg((container,), set())

    def test_apt_simulation_does_not_remove_other_packages(self):
        with patch.object(system, "_read", return_value=result(
            "Remv amneziawg [1]\nRemv docker-ce [1]\n"
        )):
            with self.assertRaisesRegex(RuntimeError, "посторонние пакеты"):
                system._assert_apt_simulation(("amneziawg",))

    def test_apt_simulation_must_remove_every_selected_package(self):
        with patch.object(system, "_read", return_value=result("No packages removed\n")):
            with self.assertRaisesRegex(RuntimeError, "не подтвердил"):
                system._assert_apt_simulation(("amneziawg",))

    def test_purge_is_exact_no_autoremove(self):
        plan = system.SystemRemovalPlan(
            ("amneziawg", "amneziawg-dkms", "amneziawg-tools"), False, False
        )
        with patch.object(system, "run_package_command") as runner, \
             patch.object(system, "_installed_packages", return_value=()):
            system.remove_system_amnezia(plan)
        runner.assert_called_once_with(
            ["apt-get", "purge", "-y", "--", *system.PACKAGES], timeout=900
        )

    def test_purge_failure_if_package_still_present(self):
        plan = system.SystemRemovalPlan(("amneziawg",), False, False)
        with patch.object(system, "run_package_command"), \
             patch.object(system, "_installed_packages", return_value=("amneziawg",)):
            with self.assertRaisesRegex(RuntimeError, "не подтвердил удаление"):
                system.remove_system_amnezia(plan)

    def test_no_packages_does_not_touch_apt(self):
        with patch.object(system, "run_package_command") as runner:
            system.remove_system_amnezia(system.SystemRemovalPlan((), False, False))
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
