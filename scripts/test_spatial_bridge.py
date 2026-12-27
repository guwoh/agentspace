"""Tests for spatial_bridge.py and the Spatial Office tab in desktop.py."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from agentspace import initialize
from spatial_bridge import (
    ADAPTERS,
    SpatialBridge,
    SpatialBridgeError,
    discover_spatial_dir,
    find_compatible_node,
    is_spatial_dir,
    load_spatial_config,
    save_spatial_config,
    set_tailscale_serve,
    tailscale_serve_status,
)


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class SpatialBridgeUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _make_fake_spatial_dir(self, name="fake-spatial"):
        root = self.base / name
        target = root / "apps" / "engine" / "dist"
        target.mkdir(parents=True)
        (target / "main.js").write_text("// stub\n", encoding="utf-8")
        return root

    def test_no_personal_path_leak_in_bridge(self):
        source = (Path(__file__).resolve().with_name("spatial_bridge.py")).read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"/(?:home|Users)/[^\s/<>]+", source))
        self.assertIsNone(re.search(r"[A-Za-z]:\\Users\\", source, re.I))

    def test_portable_discovery_and_config(self):
        fake = self._make_fake_spatial_dir("spatial-a")
        self.assertTrue(is_spatial_dir(fake))
        self.assertFalse(is_spatial_dir(self.base / "empty"))

        cfg_file = self.base / "cfg" / "spatial.json"
        save_spatial_config(spatial_dir=str(fake), port=47900, config_file=cfg_file)
        loaded = load_spatial_config(cfg_file)
        self.assertEqual(loaded["spatial_dir"], str(fake))
        self.assertEqual(loaded["port"], 47900)

        with patch.dict(os.environ, {"SPATIAL_AGENTSPACE_DIR": ""}):
            found = discover_spatial_dir(config_file=cfg_file)
            self.assertEqual(found, fake.resolve())

        fake_env = self._make_fake_spatial_dir("spatial-env")
        with patch.dict(os.environ, {"SPATIAL_AGENTSPACE_DIR": str(fake_env)}):
            found_env = discover_spatial_dir(config_file=cfg_file)
            self.assertEqual(found_env, fake_env.resolve())

    def test_loopback_and_port_validation(self):
        with self.assertRaises(SpatialBridgeError):
            SpatialBridge(host="0.0.0.0", port=47831)
        with self.assertRaises(SpatialBridgeError):
            SpatialBridge(host="example.com", port=47831)
        with self.assertRaises(SpatialBridgeError):
            SpatialBridge(host="127.0.0.1", port=70000)
        bridge = SpatialBridge(host="127.0.0.1", port=47831)
        self.assertEqual(bridge.dashboard_url(), "http://127.0.0.1:47831/")
        self.assertIn("shell", ADAPTERS)
        self.assertIn("gemini", ADAPTERS)

    def test_find_compatible_node_skips_old_system_node(self):
        old_node = self.base / "usr" / "bin" / "node"
        new_node = self.base / "nvm" / "v22.22.3" / "bin" / "node"
        old_node.parent.mkdir(parents=True)
        new_node.parent.mkdir(parents=True)
        old_node.write_text("", encoding="utf-8")
        new_node.write_text("", encoding="utf-8")

        versions = {
            old_node.resolve(): (18, 19, 1),
            new_node.resolve(): (22, 22, 3),
        }

        with (
            patch("spatial_bridge._iter_node_candidates", return_value=[old_node, new_node]),
            patch("spatial_bridge._node_version", side_effect=lambda p: versions.get(Path(p).resolve())),
        ):
            chosen = find_compatible_node()
            self.assertEqual(Path(chosen).resolve(), new_node.resolve())

        with (
            patch("spatial_bridge._iter_node_candidates", return_value=[old_node]),
            patch("spatial_bridge._node_version", side_effect=lambda p: versions.get(Path(p).resolve())),
        ):
            with self.assertRaises(SpatialBridgeError) as ctx:
                find_compatible_node()
            self.assertIn("22.5", str(ctx.exception))
            self.assertIn("18.19.1", str(ctx.exception))

    def test_tailscale_serve_status_and_toggle(self):
        class FakeProc:
            def __init__(self, rc=0, stdout="", stderr=""):
                self.returncode = rc
                self.stdout = stdout
                self.stderr = stderr

        status_json = '{"Self":{"DNSName":"box.example.internal."}}'
        serve_on_json = '{"Web":{"box.example.internal:8443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:47831"}}}}}'
        serve_off_json = "{}"

        def fake_run_on(cmd, **kwargs):
            if cmd[1:3] == ["status", "--json"]:
                return FakeProc(0, status_json)
            if cmd[1:4] == ["serve", "status", "--json"]:
                return FakeProc(0, serve_on_json)
            return FakeProc(0, "")

        with (
            patch("spatial_bridge.shutil.which", return_value="/usr/bin/tailscale"),
            patch("spatial_bridge.subprocess.run", side_effect=fake_run_on),
        ):
            st = tailscale_serve_status(https_port=8443, target_port=47831)
            self.assertTrue(st["available"])
            self.assertTrue(st["active"])
            self.assertEqual(st["url"], "https://box.example.internal:8443/")

            cfg_file = self.base / "cfg" / "spatial.json"
            after = set_tailscale_serve(enable=True, https_port=8443, target_port=47831, config_file=cfg_file)
            self.assertTrue(after["active"])
            loaded = load_spatial_config(cfg_file)
            self.assertIn("https://box.example.internal:8443", loaded.get("allowed_origins", []))

        def fake_run_off(cmd, **kwargs):
            if cmd[1:3] == ["status", "--json"]:
                return FakeProc(0, status_json)
            if cmd[1:4] == ["serve", "status", "--json"]:
                return FakeProc(0, serve_off_json)
            return FakeProc(0, "")

        with (
            patch("spatial_bridge.shutil.which", return_value="/usr/bin/tailscale"),
            patch("spatial_bridge.subprocess.run", side_effect=fake_run_off),
        ):
            st_off = tailscale_serve_status(https_port=8443, target_port=47831)
            self.assertTrue(st_off["available"])
            self.assertFalse(st_off["active"])


class SpatialBridgeLiveIntegrationTests(unittest.TestCase):
    def test_live_engine_room_lifecycle_zero_orphans(self):
        spatial_dir = discover_spatial_dir()
        if spatial_dir is None or not (spatial_dir / "apps" / "engine" / "dist" / "main.js").is_file():
            self.skipTest("Built Spatial AgentSpace installation not detected on this machine.")
        if not shutil.which("node"):
            self.skipTest("Node.js not available in PATH.")

        with tempfile.TemporaryDirectory(prefix="sas-bridge-e2e-") as tmp:
            runtime_dir = Path(tmp) / "runtime"
            workspace_dir = runtime_dir / "workspaces" / "bridge-proj"
            workspace_dir.mkdir(parents=True)

            bridge = SpatialBridge(
                spatial_dir=spatial_dir,
                port=0,
                host="127.0.0.1",
                runtime_dir=runtime_dir,
            )
            engine_pid = None
            try:
                st = bridge.start_engine(port=0, demo=False, timeout=15.0)
                self.assertTrue(st["running"])
                self.assertGreater(st["port"], 0)
                self.assertTrue(st["owned"])
                engine_pid = st["pid"]
                self.assertIsNotNone(engine_pid)
                self.assertIsNotNone(bridge.health())

                before_rooms = bridge.list_rooms()
                self.assertIsInstance(before_rooms, list)

                created = bridge.create_room(
                    name="Bridge E2E Shell",
                    adapter="shell",
                    cwd=str(workspace_dir),
                    task="bridge-smoke",
                    auto_start=True,
                )
                self.assertIsNotNone(created)
                room_id = created["roomId"]

                rooms = bridge.list_rooms()
                matched = next((r for r in rooms if r.get("roomId") == room_id), None)
                self.assertIsNotNone(matched)
                self.assertEqual(matched["name"], "Bridge E2E Shell")
                self.assertEqual(matched["adapter"], "shell")
                self.assertIsNotNone(matched.get("runId"))

                bridge.send_input(room_id, "echo spatial-bridge-ok\n")
                bridge.stop_room(room_id)
                bridge.delete_room(room_id)

                after_delete = bridge.list_rooms()
                self.assertFalse(any(r.get("roomId") == room_id for r in after_delete))
            finally:
                stopped = bridge.stop_engine(timeout=8.0)
                self.assertTrue(stopped)

            self.assertIsNone(bridge.health(timeout=0.5))
            if engine_pid is not None:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and _pid_alive(engine_pid):
                    time.sleep(0.05)
                self.assertFalse(_pid_alive(engine_pid), f"Orphan engine PID {engine_pid} still alive")


class SpatialOfficeDesktopUiTests(unittest.TestCase):
    def test_desktop_spatial_tab_smoke(self):
        import tkinter as tk
        from desktop import Desktop

        try:
            window = tk.Tk()
            window.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")

        try:
            with tempfile.TemporaryDirectory(prefix="as-ui-spatial-") as tmp:
                root = Path(tmp) / "private"
                initialize(root)
                app = Desktop(window, str(root))
                self.addCleanup(app.stop_spatial_polling)
                self.addCleanup(app.spatial_bridge._close_log_handle)

                tab_labels = [app.tabs.tab(i, "text") for i in range(app.tabs.index("end"))]
                self.assertEqual(
                    tab_labels,
                    ["Control Hub", "DevSpace & MCP", "Projects & Prompt", "Calendar", "Backup"],
                )
                self.assertEqual(tab_labels[app.spatial_tab_index], "Control Hub")
                self.assertEqual(app.spatial_adapter.get(), "agy-work")
                self.assertTrue(hasattr(app, "spatial_ts_toggle_btn"))
                self.assertTrue(hasattr(app, "devspace_panel"))

                app.spatial_rooms = [
                    {
                        "roomId": "room-test-1",
                        "name": "Approval Gate",
                        "adapter": "mock",
                        "status": "WAITING_INPUT",
                        "version": 3,
                        "runId": "run-1",
                        "cwd": str(root),
                        "process": {"pid": 99999},
                        "task": {"name": "apply-patch"},
                        "pendingInput": {
                            "id": "prompt-1",
                            "message": "Apply patch to demo file?",
                            "options": ["yes", "no"],
                        },
                    }
                ]
                app.render_spatial_rooms()
                self.assertIn("Waiting: 1", app.spatial_rooms_summary.cget("text"))

                # Regression: toggle_demo selects Projects & Prompt (tab index 2), not Control Hub (0)
                app.toggle_demo()
                self.assertEqual(app.tabs.index(app.tabs.select()), 2)
                app.toggle_demo()

                # Regression: IPv6 loopback URL is bracketed properly
                ipv6_bridge = SpatialBridge(spatial_dir=None, port=47831, host="::1")
                self.assertEqual(ipv6_bridge.base_url(), "http://[::1]:47831")

                # Regression: tailscale_serve_status does not match unrelated loopback ports
                unrelated_payload = json.dumps(
                    {
                        "Web": {
                            "demo-host.example.internal:8443": {
                                "Handlers": {"/": {"Proxy": "http://127.0.0.1:7676"}}
                            }
                        }
                    }
                )
                with patch("spatial_bridge.shutil.which", return_value="/usr/bin/tailscale"):
                    with patch(
                        "spatial_bridge._tailscale_dns_name",
                        return_value="demo-host.example.internal",
                    ):
                        with patch(
                            "spatial_bridge.subprocess.run",
                            return_value=subprocess.CompletedProcess(
                                args=["tailscale"], returncode=0, stdout=unrelated_payload, stderr=""
                            ),
                        ):
                            st = tailscale_serve_status(https_port=8443, target_port=47831)
                            self.assertFalse(st["active"])
        finally:
            try:
                window.destroy()
            except tk.TclError:
                pass


if __name__ == "__main__":
    unittest.main()
