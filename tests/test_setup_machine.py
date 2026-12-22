# Project: VirtualGlove
# File: tests/test_setup_machine.py
# Purpose: Verify installer preservation, backups, hook integration and repeatability.
# Author: Iain Bennett
# Copyright (c) 2026 Iain Bennett
# SPDX-License-Identifier: MIT
# Change log:
#   2026-11-18 - Verified an offline UNO Q is an action item, not a failure.
#   2026-09-11 - Verified the virtualglove Compose project-name migration.
#   2026-09-11 - Verified that the host identity reaches the containerized website.
#   2026-09-03 - Added isolated filesystem installation tests.
# Full history: docs/CHANGELOG.md and Git history.

"""Exercise installation without changing the host OS or invoking apt/systemd."""
import importlib.util
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("setup_machine", ROOT / "scripts/setup-machine.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)
compose_spec = importlib.util.spec_from_file_location(
    "configure_uno_q_mdns", ROOT / "scripts/configure-uno-q-mdns.py")
compose_config = importlib.util.module_from_spec(compose_spec)
compose_spec.loader.exec_module(compose_config)


class SetupTests(unittest.TestCase):
    def test_unanswered_uno_q_is_an_action_but_missing_address_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            launcher = Path(temporary) / "launcher.json"
            launcher.write_text(json.dumps({"uno_q": "virtualglove.local"}))
            report = setup.Report()
            with patch.object(setup.socket, "getaddrinfo",
                              side_effect=setup.socket.gaierror("Name or service not known")):
                setup.check_uno_q_address(report, launcher)
            self.assertEqual((report.failures, report.pending), (0, 1))
            report = setup.Report()
            with patch.object(setup.socket, "getaddrinfo", return_value=[()]):
                setup.check_uno_q_address(report, launcher)
            self.assertEqual((report.failures, report.pending), (0, 0))
            for content in ("{}", '{"uno_q": "  "}', "not json"):
                launcher.write_text(content)
                report = setup.Report()
                setup.check_uno_q_address(report, launcher)
                self.assertEqual((report.failures, report.pending), (1, 0), content)
            launcher.unlink()
            report = setup.Report()
            setup.check_uno_q_address(report, launcher)
            self.assertEqual(report.failures, 1)

    def test_batocera_wifi_latency_check_distinguishes_connected_power_save(self):
        def response(_command, **_kwargs):
            command = _command[1:]
            if command == ["dev"]:
                return "phy#0\n\tInterface wlan0\n"
            if command == ["dev", "wlan0", "link"]:
                return "Connected to 00:11:22:33:44:55\n"
            if command == ["dev", "wlan0", "get", "power_save"]:
                return "Power save: on\n"
            raise AssertionError(command)

        with patch.object(setup.shutil, "which", return_value="/usr/bin/iw"), \
                patch.object(setup.subprocess, "check_output", side_effect=response):
            self.assertFalse(setup.batocera_wifi_latency_ready())

        def disconnected(command, **kwargs):
            if command[1:] == ["dev", "wlan0", "link"]:
                return "Not connected.\n"
            return response(command, **kwargs)

        with patch.object(setup.shutil, "which", return_value="/usr/bin/iw"), \
                patch.object(setup.subprocess, "check_output", side_effect=disconnected):
            self.assertIsNone(setup.batocera_wifi_latency_ready())

        def power_off(command, **kwargs):
            if command[1:] == ["dev", "wlan0", "get", "power_save"]:
                return "Power save: off\n"
            return response(command, **kwargs)

        with patch.object(setup.shutil, "which", return_value="/usr/bin/iw"), \
                patch.object(setup.subprocess, "check_output", side_effect=power_off):
            self.assertTrue(setup.batocera_wifi_latency_ready())

    def test_compose_project_name_is_current_and_idempotent(self):
        legacy = "name: another-project\nservices:\n  main:\n    image: example\n"
        expected = "name: virtualglove\nservices:\n  main:\n    image: example\n"
        self.assertEqual(compose_config.configure_project_name(legacy), expected)
        self.assertEqual(compose_config.configure_project_name(expected), expected)
        self.assertEqual(
            compose_config.configure_project_name("services:\n  main:\n    image: example\n"),
            expected,
        )
        with self.assertRaisesRegex(ValueError, "at most one"):
            compose_config.configure_project_name(
                "name: old\nname: duplicate\nservices:\n  main:\n    image: example\n")

    def test_browser_ports_belong_to_the_app_compose_service(self):
        original = ("services:\n  main:\n    ports:\n"
                    "    - 8088:8088\n")
        configured = compose_config.configure_web_ports(original)
        self.assertNotIn("- 80:8088", configured)
        self.assertEqual(configured.count("- 8100:8088"), 1)
        self.assertEqual(configured.count("- 127.0.0.1:8088:8088"), 1)
        self.assertEqual(configured.count("- 8443:8443"), 1)
        self.assertEqual(compose_config.configure_web_ports(configured), configured)
        self.assertNotIn("  redirect:\n", configured)
        with self.assertRaisesRegex(ValueError, "Port 80"):
            compose_config.configure_web_ports(original + "    - 80:80\n")
        with tempfile.TemporaryDirectory() as directory:
            compose = Path(directory) / "app-compose.yaml"
            compose.write_text(original)
            compose_config.configure(compose, project_only=True)
            deployed = compose.read_text()
            compose_config.configure(compose, project_only=True)
            self.assertEqual(compose.read_text(), deployed)
            self.assertEqual(deployed.count("- 8100:8088"), 1)

    def test_retired_buster_source_moves_without_touching_anything_else(self):
        original = (
            "# deb http://raspbian.raspberrypi.org/raspbian buster main\n"
            "deb http://raspbian.raspberrypi.org/raspbian/ buster main contrib # see raspbian.raspberrypi.org/raspbian\n"
            "deb-src [arch=armhf] http://raspbian.raspberrypi.org/raspbian/ buster main\n"
            "deb http://archive.raspberrypi.org/debian buster main\n"
            "deb http://raspbian.raspberrypi.org/raspbian bullseye main\n")
        expected = (
            "# deb http://raspbian.raspberrypi.org/raspbian buster main\n"
            "deb http://legacy.raspbian.org/raspbian/ buster main contrib # see raspbian.raspberrypi.org/raspbian\n"
            "deb-src [arch=armhf] http://legacy.raspbian.org/raspbian/ buster main\n"
            "deb http://archive.raspberrypi.org/debian buster main\n"
            "deb http://raspbian.raspberrypi.org/raspbian bullseye main\n")
        self.assertEqual(setup.legacy_buster_source(original), expected)
        self.assertEqual(setup.legacy_buster_source(expected), expected)

    def test_retired_buster_deb822_stanza_moves_alone(self):
        stanza = ("Types: deb\nSuites: %s\n# http://raspbian.raspberrypi.org/raspbian\n"
                  "URIs: http://%s/raspbian\nComponents: main\n")
        old, new = "raspbian.raspberrypi.org", "legacy.raspbian.org"
        original = stanza % ("buster", old) + "\n" + stanza % ("bookworm", old)
        self.assertEqual(setup.legacy_buster_source(original),
                         stanza % ("buster", new) + "\n" + stanza % ("bookworm", old))

    def test_retired_buster_repair_backs_up_and_runs_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sources = root / "etc/apt/sources.list"
            sources.parent.mkdir(parents=True)
            original = (b"# caf\xe9\ndeb http://raspbian.raspberrypi.org/raspbian/ buster main\n")
            sources.write_bytes(original)
            sources.chmod(0o644)

            def mapped(value):
                path = Path(value)
                return root / str(path).lstrip("/") if str(path).startswith("/etc/") else path

            with patch.object(setup, "Path", side_effect=mapped), \
                    patch.object(setup, "BACKUPS", root / "backups"), \
                    patch("builtins.print") as output:
                setup.repair_retropie_package_sources()
                setup.repair_retropie_package_sources()
            self.assertEqual(sources.read_bytes(),
                             original.replace(b"raspbian.raspberrypi.org", b"legacy.raspbian.org"))
            backup = root / "backups" / str(sources).lstrip("/")
            self.assertEqual(backup.read_bytes(), original)
            self.assertEqual(output.call_count, 1)

    def test_retropie_repairs_package_sources_before_apt_update(self):
        """The first apt command must already see the repaired source."""
        class Stop(Exception):
            pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()

            def mapped(value):
                path = Path(value)
                if str(path).startswith(("/etc/", "/opt/")):
                    return root / str(path).lstrip("/")
                return path

            mapped("/opt/retropie/configs/all").mkdir(parents=True)
            sources = mapped("/etc/apt/sources.list")
            sources.parent.mkdir(parents=True)
            sources.write_text("deb http://raspbian.raspberrypi.org/raspbian/ buster main\n")

            def run(*args):
                self.assertEqual(args[0], "apt-get")
                self.assertEqual(args[-1], "update")
                self.assertIn("Acquire::AllowReleaseInfoChange::Suite=true", args)
                self.assertIn("legacy.raspbian.org", sources.read_text())
                raise Stop()

            with patch.object(setup, "Path", side_effect=mapped), \
                    patch.object(setup, "BACKUPS", root / "backups"), \
                    patch.object(setup, "run", side_effect=run), patch("builtins.print"):
                with self.assertRaises(Stop):
                    setup.install_retropie("virtualglove.local")

    def test_retropie_hook_preflight_fails_before_configuration_writes(self):
        """An incompatible cabinet hook must not change current configuration."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()

            def mapped(value):
                path = Path(value)
                if str(path).startswith(("/etc/", "/opt/")):
                    return root / str(path).lstrip("/")
                return path

            base = mapped("/opt/retropie/configs/all")
            base.mkdir(parents=True)
            (base / "runcommand-onstart.sh").write_text(
                "#!/usr/bin/python3\nprint('custom cabinet hook')\n"
            )
            with patch.object(setup, "Path", side_effect=mapped), \
                    patch.object(setup, "repair_retropie_package_sources"):
                with self.assertRaisesRegex(ValueError, "not a supported shell script"):
                    setup.install_retropie("virtualglove.local")

    def test_virtualglove_defaults_to_player_one_in_either_install_order(self):
        """R.O.B. Vision's unassigned Router file and a missing one both end on Player 1."""
        def pad(name, identity):
            return {"id": identity, "name": name, "guid": "0" * 32, "vendor": "054c",
                    "product": "05c4", "version": "8111", "uniq": "", "phys": "",
                    "mapping": [{"name": "a", "type": "button", "code": 0, "value": 1}]}

        gamepad, buddy = pad("Gamepad", "one"), pad("R.O.B. Vision Controller 2", "two")
        glove = pad("VirtualGlove", "three")
        router = setup.controller_router_module()

        def names(data):
            return {entry["player"]: [item["name"] for item in entry["sources"]]
                    for entry in data["players"]}

        def existing(player, *players):
            return {"format": 2, "platform": "retropie", "players": list(players),
                    "virtualglove_player": player, "physical_scope": "nes"}

        buddy_slot = {"player": 2, "sources": [router._saved_source(buddy)]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path, es_inputs = root / "controller-router.json", root / "es_input.cfg"
            es_inputs.write_text("<inputList/>")
            for start, connected, player, slots in (
                    (None, [glove, gamepad, buddy], 1, {1: ["Gamepad"]}),
                    (existing(None, buddy_slot), [buddy, gamepad], 1,
                     {1: ["Gamepad"], 2: [buddy["name"]]}),
                    (existing(None, buddy_slot), [buddy], 1, {2: [buddy["name"]]}),
                    (existing(3, buddy_slot), [buddy, gamepad], 3, {2: [buddy["name"]]})):
                with self.subTest(start=start, connected=len(connected)):
                    path.unlink() if path.exists() else None
                    if start is not None:
                        path.write_text(json.dumps(start))
                    with patch.object(setup, "BACKUPS", root / "backups"), \
                            patch.object(router, "controller_candidates", return_value=connected), \
                            patch("builtins.print") as output:
                        setup.default_virtualglove_player("retropie", path, es_inputs)
                        saved = json.loads(path.read_text())
                        setup.default_virtualglove_player("retropie", path, es_inputs)
                        self.assertEqual(json.loads(path.read_text()), saved)
                    self.assertEqual(saved["virtualglove_player"], player)
                    self.assertEqual(names(saved), slots)
                    said = " ".join(str(call) for call in output.call_args_list)
                    self.assertEqual("No gamepad is assigned" in said, player == 1 and 1 not in slots)

    def test_unoq_startup_requires_matching_matrix_firmware(self):
        import io
        matched = io.BytesIO(b'{"firmware":{"state":"matched"}}')
        with patch.object(setup.urllib.request, "urlopen", return_value=matched):
            setup.wait_unoq()
        unavailable = [io.BytesIO(b'{"firmware":{"state":"unavailable"}}')
                       for _ in range(90)]
        with patch.object(setup.urllib.request, "urlopen", side_effect=unavailable), \
                patch.object(setup.time, "sleep"):
            with self.assertRaisesRegex(ValueError, "startup validation failed"):
                setup.wait_unoq()

    def test_hook_inserted_before_exit_and_is_idempotent(self):
        original = "#!/bin/bash\necho existing\nexit 0\n"
        updated = setup.hook_content(original, "start")
        self.assertIn(original.split("\n", 1)[1], updated)
        self.assertLess(updated.index("virtualglove.sh"), updated.index("exit 0"))
        self.assertEqual(setup.hook_content(updated, "start"), updated)
        with self.assertRaises(ValueError):
            setup.hook_content("#!/usr/bin/python3\nprint('custom')\n", "start")

    def test_recalbox_hook_preserves_custom_startup_and_is_idempotent(self):
        original = "#!/bin/sh\necho cabinet-lighting \"$1\"\n"
        updated = setup.recalbox_custom_hook(original)
        self.assertIn("echo cabinet-lighting", updated)
        self.assertIn('sh /recalbox/share/system/virtualglove/recalbox/virtualglove-service "$1"', updated)
        self.assertEqual(setup.recalbox_custom_hook(updated), updated)

    def test_player1_device_listing_uses_stable_ids(self):
        module = Mock()
        module.controller_candidates.return_value = [
            {"id": "abc123", "name": "Configured Pad"}
        ]
        with patch.object(setup, "merged_controller_module", return_value=module), \
                patch("builtins.print") as output:
            setup.list_player1_devices("recalbox")
        output.assert_called_once_with("abc123  Configured Pad")

    def test_retired_runtime_scan_matches_only_exact_managed_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            commands = {
                "101": [b"/usr/bin/python3", b"-m",
                        b"power" + b"glove_vision.receiver", b"--listen"],
                "102": [b"/usr/bin/python3", b"-m", b"virtualglove.receiver"],
                "103": [b"sh", b"-c", b"power" + b"glove_vision.receiver"],
                "104": [b"/usr/bin/python3", b"-m",
                        b"power" + b"glove_vision.unmanaged_tool"],
            }
            for pid, arguments in commands.items():
                path = proc / pid
                path.mkdir()
                (path / "cmdline").write_bytes(b"\0".join(arguments) + b"\0")
            self.assertEqual(setup.retired_runtime_processes(proc), [101])
            self.assertEqual(setup.managed_runtime_processes(proc), [101, 102])

    def test_saved_player1_controller_must_belong_to_current_platform(self):
        module = Mock()
        module.load_controller.return_value = {"platform": "recalbox"}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(setup, "merged_controller_module", return_value=module), \
                patch.object(
                    setup, "merged_controller_paths",
                    return_value=(Path(directory) / "es_input.cfg",
                                  Path(directory) / "player1-controller.json"),
                ):
            (Path(directory) / "player1-controller.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "belongs to recalbox"):
                setup.configure_merged_player1("batocera")

    def test_existing_player1_mapping_refreshes_from_connected_frontend(self):
        module = Mock()
        saved = {"format": 1, "platform": "batocera", "id": "pad",
                 "name": "Pad", "mapping": [{"name": "start", "type": "button",
                                                "code": 1, "value": 1}]}
        refreshed = {"id": "pad", "name": "Pad",
                     "mapping": [{"name": "start", "type": "button", "code": 1,
                                  "evdev_code": 158, "value": 1}]}
        module.load_controller.return_value = dict(saved)
        module.controller_candidates.return_value = [refreshed]
        module.find_saved_controller.return_value = refreshed
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(setup, "merged_controller_module", return_value=module), \
                patch.object(setup, "BACKUPS", Path(directory).resolve() / "backups"), \
                patch.object(setup, "merged_controller_paths",
                             return_value=(Path(directory).resolve() / "es_input.cfg",
                                           Path(directory).resolve() / "player1-controller.json")):
            config = Path(directory).resolve() / "player1-controller.json"
            config.write_text("{}")
            setup.configure_merged_player1("batocera")
            self.assertEqual(json.loads(config.read_text())["mapping"], refreshed["mapping"])

    def test_check_mode_never_runs_an_installer(self):
        with patch.object(setup.sys, "argv", ["setup-machine.py", "recalbox", "--check"]), \
                patch.object(setup.sys, "platform", "linux"), \
                patch.object(setup, "install_recalbox") as install, \
                patch.object(setup, "check_recalbox"), \
                patch.object(setup.Report, "finish", return_value=0):
            self.assertEqual(setup.main(), 0)
        install.assert_not_called()

    def test_files_are_backed_up_and_tokens_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            file = root / "settings"
            file.write_text("original")
            with patch.object(setup, "BACKUPS", root / "backups"):
                setup.write_file(file, "new", preserve=True)
                self.assertEqual(file.read_text(), "original")
                setup.write_file(file, "new")
                self.assertEqual(file.read_text(), "new")
                backups = list((root / "backups").rglob("settings"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(backups[0].read_text(), "original")
                link = root / "link"
                link.symlink_to(file)
                with self.assertRaises(ValueError):
                    setup.write_file(link, "bad")

    def test_retropie_config_updates_use_pi_even_when_existing_file_is_root_owned(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "emulators.cfg"
            path.write_text("old\n")
            with patch.object(setup.os, "geteuid", return_value=0), \
                    patch.object(setup.os, "chown") as chown, \
                    patch.object(setup, "BACKUPS", Path(directory) / "backups"):
                setup.write_file(path, "new\n", owner=(1234, 1234))
                chown.assert_any_call(str(path.with_name("emulators.cfg.setup-tmp")), 1234, 1234)
                chown.reset_mock()
                setup.write_file(path, "new\n", owner=(1234, 1234))
                chown.assert_called_once_with(str(path), 1234, 1234)

    def test_retropie_config_ownership_repair_is_scoped_and_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory).resolve()
            nes = prefix / "configs/nes"
            other = prefix / "configs/snes"
            nes.mkdir(parents=True)
            other.mkdir(parents=True)
            retroarch = nes / "retroarch.cfg"
            emulators = nes / "emulators.cfg"
            retroarch.write_text("NES\n")
            emulators.write_text("cores\n")
            (other / "retroarch.cfg").write_text("SNES\n")
            with patch.object(setup, "retropie_pi_owner", return_value=(1234, 1234)), \
                    patch.object(setup.os, "chown") as chown:
                setup.ensure_retropie_config_ownership(prefix)
            self.assertEqual({call[0][0] for call in chown.call_args_list},
                             {str(retroarch), str(emulators)})
            emulators.unlink()
            emulators.symlink_to(other / "retroarch.cfg")
            with patch.object(setup, "retropie_pi_owner", return_value=(1234, 1234)), \
                    patch.object(setup.os, "chown"):
                with self.assertRaisesRegex(ValueError, "Refusing symlink"):
                    setup.ensure_retropie_config_ownership(prefix)

    def test_runtime_name_migration_refuses_pending_shutdown_request(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            (app / "data").mkdir()
            (app / "data/shutdown-request").touch()

            class AppPath:
                def __str__(self):
                    return "/home/arduino/ArduinoApps/virtualglove"

                def __truediv__(self, relative):
                    return app / relative

            with patch.object(setup, "SOURCE", AppPath()):
                with self.assertRaisesRegex(ValueError, "pending shutdown request"):
                    setup.install_unoq_runtime_names()

    def test_runtime_name_install_writes_only_current_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = root / "app"
            (app / "data").mkdir(parents=True)
            (app / "uno-q").mkdir()
            for original in (ROOT / "uno-q").glob("virtualglove-*"):
                (app / "uno-q" / original.name).write_bytes(original.read_bytes())

            class AppPath:
                def __str__(self):
                    return "/home/arduino/ArduinoApps/virtualglove"

                def __truediv__(self, relative):
                    return app / relative

            def mapped(value):
                path = Path(value)
                if str(path).startswith(("/etc/", "/usr/local/")):
                    return root / str(path).lstrip("/")
                return path

            with patch.object(setup, "SOURCE", AppPath()), \
                    patch.object(setup, "Path", side_effect=mapped), \
                    patch.object(setup, "BACKUPS", root / "backups"), \
                    patch.object(setup, "run") as command, \
                    patch.object(setup, "install_wifi_status"), \
                    patch.object(setup.pwd, "getpwnam", return_value=SimpleNamespace(
                        pw_uid=os.getuid(), pw_gid=os.getgid(),
                        pw_dir=str(root / "home/arduino"),
                    )):
                setup.install_unoq_runtime_names()
            calls = [item[0] for item in command.call_args_list]
            self.assertIn(("loginctl", "enable-linger", "arduino"), calls)
            self.assertIn(("systemctl", "start", "user@%s.service" % os.getuid()), calls)
            self.assertFalse(any("virtualglove-early-start.service" in call for call in calls))
            self.assertTrue((mapped("/etc/systemd/system") /
                             "virtualglove-system-shutdown.service").is_file())

    def test_runtime_name_upgrade_retires_exact_legacy_helpers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = root / "app"
            (app / "data").mkdir(parents=True)
            (app / "uno-q").mkdir()
            for original in (ROOT / "uno-q").glob("virtualglove-*"):
                (app / "uno-q" / original.name).write_bytes(original.read_bytes())
            home = root / "home/arduino"
            old_user_unit = home / ".config/systemd/user/powerglove-early-start.service"
            old_user_unit.parent.mkdir(parents=True)
            old_user_unit.write_text("legacy unit")
            old_user_helper = home / ".local/lib/powerglove/uno-q-early-start.py"
            old_user_helper.parent.mkdir(parents=True)
            old_user_helper.write_text("legacy helper")

            class AppPath:
                def __str__(self):
                    return "/home/arduino/ArduinoApps/virtualglove"

                def __truediv__(self, relative):
                    return app / relative

            def mapped(value):
                path = Path(value)
                if str(path).startswith(("/etc/", "/usr/local/")):
                    return root / str(path).lstrip("/")
                return path

            legacy = [
                "/etc/systemd/system/powerglove-system-shutdown.path",
                "/etc/systemd/system/powerglove-camera-recovery.path",
                "/etc/systemd/system/powerglove-wifi-status.timer",
                "/etc/systemd/system/powerglove-system-shutdown.service",
                "/etc/systemd/system/powerglove-camera-recovery.service",
                "/etc/systemd/system/powerglove-wifi-status.service",
                "/etc/tmpfiles.d/powerglove-system-shutdown.conf",
                "/etc/tmpfiles.d/powerglove-camera-recovery.conf",
                "/usr/local/libexec/powerglove-camera-recovery",
                "/usr/local/libexec/powerglove-wifi-status",
            ]
            for name in legacy:
                path = mapped(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("legacy")
            account = SimpleNamespace(
                pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(home)
            )
            with patch.object(setup, "SOURCE", AppPath()), \
                    patch.object(setup, "Path", side_effect=mapped), \
                    patch.object(setup, "BACKUPS", root / "backups"), \
                    patch.object(setup, "run") as command, \
                    patch.object(setup, "install_wifi_status"), \
                    patch.object(setup.pwd, "getpwnam", return_value=account):
                setup.install_unoq_runtime_names()
                expected_user_disable = tuple(setup.user_systemctl(
                    "disable", "--now", "powerglove-early-start.service"
                ))

            for name in legacy:
                self.assertFalse(mapped(name).exists(), name)
            self.assertFalse(old_user_unit.exists())
            self.assertFalse(old_user_helper.exists())
            command.assert_any_call(
                "systemctl", "disable", "--now",
                "powerglove-system-shutdown.path",
            )
            command.assert_any_call(*expected_user_disable)


    def test_retropie_install_twice_preserves_existing_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            def mapped(value):
                path = Path(value)
                if str(path).startswith(("/etc/", "/opt/", "/dev/", "/usr/local/")):
                    return root / str(path).lstrip("/")
                return path
            base = mapped("/opt/retropie/configs/all")
            base.mkdir(parents=True)
            hook = base / "runcommand-onstart.sh"
            hook.write_text("#!/bin/sh\necho lighting\nexit 0\n")
            config = mapped("/etc/virtualglove")
            config.mkdir(parents=True)
            (config / "token").write_text("existing-private-token")
            (config / "launcher.json").write_text('{"uno_q":"existing.local"}')
            (config / "games.json").write_text('{"custom":"game"}')
            with patch.object(setup, "Path", side_effect=mapped), patch.object(setup, "BACKUPS", root / "backups"), patch.object(setup, "run") as command, patch.object(setup.os, "chown"), patch.object(setup.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=100)), patch("router_shared.pairing_install.install") as install_link:
                setup.install_retropie("new.local")
                first = hook.read_text()
                setup.install_retropie("new.local")
            self.assertEqual(install_link.call_count, 2)
            self.assertEqual(install_link.call_args[0][0], "virtualglove")
            self.assertEqual(hook.read_text(), first)
            self.assertEqual((config / "token").read_text(), "existing-private-token")
            launcher = json.loads((config / "launcher.json").read_text())
            self.assertEqual(launcher["uno_q"], "existing.local")
            self.assertEqual(launcher["controller_router"]["platform"], "retropie")
            self.assertEqual((config / "games.json").read_text(), '{"custom":"game"}')
            self.assertTrue(mapped("/opt/virtualglove/bin/virtualglove-receiver").exists())
            self.assertTrue(mapped("/opt/virtualglove/bin/virtualglove-controller-router").exists())
            self.assertEqual(
                mapped("/usr/local/bin/virtualglove-controller-router").read_text(),
                '#!/bin/sh\nexec /opt/virtualglove/bin/virtualglove-controller-router "$@"\n',
            )
            self.assertTrue(mapped("/etc/systemd/system/virtualglove-receiver.timer").exists())
            self.assertIn("echo lighting", first)
            command.assert_any_call("apt-get", "install", "-y", "python3", "python3-evdev", "openssl", "avahi-daemon", "libnss-mdns")
            command.assert_any_call("systemctl", "enable", "--now", "avahi-daemon")

    def test_unoq_install_twice_preserves_private_data_and_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = root / "app"
            (app / ".cache").mkdir(parents=True)
            (app / "data").mkdir()
            (app / "scripts").mkdir()
            (app / "uno-q").mkdir()
            (app / "data/device.json").write_text('{"token":"keep-this-private","profile":"off"}')
            compose = app / ".cache/app-compose.yaml"
            compose.write_text("services:\n  main:\n    volumes:\n    - /app:/app\n    ports:\n    - 8088:8088\n")
            for original in (ROOT / "uno-q").glob("virtualglove-*"):
                (app / "uno-q" / original.name).write_bytes(original.read_bytes())
            (app / "scripts/configure-uno-q-mdns.py").write_bytes((ROOT / "scripts/configure-uno-q-mdns.py").read_bytes())
            helper = app / "src/router_shared/uno_boot_order.py"
            helper.parent.mkdir(parents=True)
            helper.write_bytes((ROOT / "src/router_shared/uno_boot_order.py").read_bytes())
            compatible = root / "proc/device-tree/compatible"
            compatible.parent.mkdir(parents=True)
            compatible.write_bytes(b"arduino,imola\0")
            (root / "etc/systemd/system").mkdir(parents=True)
            helper_calls = []
            def run_step(*args):
                if len(args) == 2 and args[0] == sys.executable and args[1] == helper:
                    def systemctl(cmd, **kwargs):
                        helper_calls.append(cmd)
                        if cmd[1] == "show":
                            state = ("arduino-burn-bootloader-unoq.service network-online.target\n" if "--value" in cmd else
                                     "LoadState=loaded\n" if cmd[2] == "arduino-app-cli.service" else
                                     "LoadState=loaded\nType=oneshot\nUnitFileState=enabled\n")
                            return SimpleNamespace(stdout=state)
                        return SimpleNamespace(stdout="")
                    runpy.run_path(str(helper))["install"](root=root, runner=systemctl)
            class AppPath:
                def __str__(self):
                    return "/home/arduino/ArduinoApps/virtualglove"
                def __truediv__(self, relative):
                    return app / relative
            def mapped(value):
                path = Path(value)
                return root / str(path).lstrip("/") if str(path).startswith(("/etc/", "/usr/local/")) else path
            with patch.object(setup, "SOURCE", AppPath()), patch.object(setup, "Path", side_effect=mapped), patch.object(setup, "BACKUPS", root / "backups"), patch.object(setup, "run") as command, patch.object(setup.os, "chown"), patch.object(setup.socket, "gethostname", return_value="VirtualGlove"), patch.object(setup.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir=str(root / "home/arduino"))):
                command.side_effect = run_step
                setup.install_unoq(None)
                first = compose.read_text()
                setup.install_unoq(None)
            command.assert_any_call(
                "apt-get", "install", "-y", "avahi-daemon", "libnss-mdns", "uhubctl"
            )
            command.assert_any_call("systemctl", "enable", "--now", "avahi-daemon")
            command.assert_any_call(sys.executable, app / "src/router_shared/uno_boot_order.py")
            command.assert_any_call(sys.executable, app / "src/router_shared/uno_halt.py")
            ordering = root / "etc/systemd/system/arduino-app-cli.service.d/50-controller-router-boot-order.conf"
            self.assertIn("After=arduino-burn-bootloader-unoq.service", ordering.read_text())
            self.assertNotIn("Wants=", ordering.read_text())
            self.assertEqual(sum(cmd[1] == "daemon-reload" for cmd in helper_calls), 1)
            self.assertEqual(first, compose.read_text())
            self.assertEqual(first.count("target: /run/avahi-daemon"), 1)
            self.assertEqual(first.count("- 8100:8088"), 1)
            self.assertEqual(first.count("- 8443:8443"), 1)
            self.assertEqual(first.count("bricks/local/profile_control/brick_compose.yaml"), 1)
            self.assertTrue(first.startswith("name: virtualglove\n"))
            self.assertEqual((app / "data/device.json").read_text(), '{"token":"keep-this-private","profile":"off"}')
            self.assertEqual((app / "data/controller-hostname").read_text(), "virtualglove\n")
            self.assertTrue(mapped("/etc/systemd/system/virtualglove-system-shutdown.path").exists())
            service = mapped("/etc/systemd/system/virtualglove-system-shutdown.service").read_text()
            self.assertIn("ExecStart=/usr/bin/systemctl --no-block halt", service)
            self.assertNotIn("--no-block poweroff", service)
            self.assertTrue(mapped("/etc/systemd/system/virtualglove-camera-recovery.path").exists())
            camera_service = mapped("/etc/systemd/system/virtualglove-camera-recovery.service").read_text()
            self.assertIn("/usr/local/libexec/virtualglove-camera-recovery", camera_service)
            self.assertTrue(mapped("/usr/local/libexec/virtualglove-camera-recovery").exists())
            command.assert_any_call(
                "/usr/local/libexec/virtualglove-camera-recovery", "--configure-if-present"
            )
            command.assert_any_call("systemctl", "enable", "--now", "virtualglove-camera-recovery.path")
            command.assert_any_call(
                "env", "APP_HOME=/home/arduino/ArduinoApps/virtualglove",
                "docker", "compose", "-f", compose, "up", "-d", "--force-recreate"
            )
