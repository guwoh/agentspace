"""Regression tests for desktop services using disposable fictional workspaces."""
from pathlib import Path
import tempfile
import unittest
import zipfile

from agentspace import PROVIDERS, initialize, verify
from workspace_paths import WorkspacePaths, LAYERS
from desktop_core import (AI_LINKS, MODES, compile_task, backup, create_demo, filter_projects, make_prompt, project_files, read_text,
                          load_feature_map, check_feature_map, find_features, feature_routes, make_feature_prompt,
                          registry, restore, save_skill, skills, calendar_events, save_calendar_event)


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "private"
        initialize(self.root)
        self.project = self.root / "contexts" / "demo-site"
        (self.project / "sessions").mkdir(parents=True)
        (self.project / "CURRENT.md").write_text("# Fictional context", encoding="utf-8")
        (self.project / "BRIEF.md").write_text("# Fictional brief", encoding="utf-8")
        (self.project / "sessions" / "2030-01-01-01.md").write_text("# Fictional session", encoding="utf-8")
        (self.root / "contexts/INDEX.md").write_text(
            "| demo-site | Demo | demo-root | demo-site/BRIEF.md | 2030-01-01-01 |\n",
            encoding="utf-8")

    def test_calendar_crud_and_backup(self):
        self.assertEqual(calendar_events(self.root), [])
        self.assertFalse((self.root / "calendar.json").exists())
        a = save_calendar_event(self.root, "Fictional review", "2030-01-03", project="demo-site")
        b = save_calendar_event(self.root, "Fictional planning", "2030-01-03", "09:30")
        self.assertEqual([e["id"] for e in calendar_events(self.root)], [b["id"], a["id"]])
        save_calendar_event(self.root, a["title"], a["date"], "10:00", "demo-site", status="done", event_id=a["id"])
        rows = calendar_events(self.root)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["status"], "done")
        path = self.base / "calendar.zip"
        backup(self.root, path)
        dest = self.base / "restored-calendar"
        restore(path, dest)
        self.assertEqual(calendar_events(dest), rows)

    def test_calendar_invalid_inputs_and_symlink(self):
        for day, time in (("2030-02-30", ""), ("2030-01-03", "25:00"), ("20300103", "")):
            with self.assertRaises(ValueError):
                save_calendar_event(self.root, "Fictional", day, time)
        with self.assertRaises(ValueError):
            save_calendar_event(self.root, "Fictional", "2030-01-03", project="unknown")
        self.assertFalse((self.root / "calendar.json").exists())
        (self.root / "calendar.json").write_text("not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            save_calendar_event(self.root, "Fictional", "2030-01-03")
        self.assertEqual((self.root / "calendar.json").read_text(encoding="utf-8"), "not json")

    def test_registry_and_history(self):
        self.assertEqual(registry(self.root)[0]["id"], "demo-site")
        self.assertEqual(len(project_files(self.root, "demo-site")), 3)
        self.assertEqual(read_text(self.root, "contexts/demo-site/BRIEF.md"), "# Fictional brief")

    def test_folder_fallback(self):
        (self.root / "contexts/INDEX.md").write_text("# Legacy format", encoding="utf-8")
        self.assertFalse(registry(self.root)[0]["registered"])

    def test_project_search(self):
        items = registry(self.root)
        self.assertEqual(filter_projects(items, "DEMO site"), items)
        self.assertEqual(filter_projects(items, "missing"), [])
        (self.root / "contexts/INDEX.md").write_text("# Legacy format", encoding="utf-8")
        items = registry(self.root)
        self.assertEqual(filter_projects(items), [])
        self.assertEqual(filter_projects(items, "demo", True), items)

    def test_blank_workspace_rejected(self):
        with self.assertRaises(ValueError):
            registry(" ")

    def test_prompts(self):
        for mode in (m for m in MODES if m != "Compile task"):
            pid = "new-site" if mode == "New project" else "demo-site"
            result = make_prompt(self.root, pid, mode, project_root="demo-root")
            self.assertIn(pid, result)
            self.assertIn("AGENTS.md", result)
        self.assertIn("explicitly request save context", make_prompt(self.root, "demo-site", "Save context"))
        self.assertIn("Do not modify files", make_prompt(self.root, "demo-site", "Overview"))
        self.assertIn("Wait before executing", make_prompt(self.root, "demo-site"))

    def test_compile_task_modes_and_providers(self):
        self.assertEqual(tuple(AI_LINKS), PROVIDERS)  # CLI choices and desktop choices must not drift
        for provider in PROVIDERS:
            for mode in ("Analysis", "Planning", "Implementation"):
                prompt = compile_task(self.root, "demo-site", "Inspect timing", provider, mode)
                self.assertIn("Target AI: " + provider, prompt)
                self.assertIn("Task mode: " + mode, prompt)
                self.assertIn("2030-01-01-01", prompt)
                self.assertIn("Inspect timing", prompt)
                self.assertIn("unless separately authorized", prompt)
        self.assertIn("Run relevant permitted tests", compile_task(
            self.root, "demo-site", "Fix timing", task_mode="Implementation"))
        self.assertNotIn("Run relevant permitted tests", compile_task(
            self.root, "demo-site", "Fix timing", task_mode="Implementation", require_tests=False))

    def test_compile_task_local_cli_adapters(self):
        gemini = compile_task(self.root, "demo-site", "Inspect timing", "Gemini CLI")
        self.assertIn("AGENTS.md is loaded", gemini)
        agy = compile_task(self.root, "demo-site", "Inspect timing", "Antigravity CLI (agy)")
        self.assertIn("agy inside the authorized folder", agy)
        self.assertIsNone(AI_LINKS["Gemini CLI"])
        self.assertIsNone(AI_LINKS["Antigravity CLI (agy)"])

    def test_compile_task_rejects_invalid_inputs(self):
        for pid, intent, provider, mode in (
            ("unknown", "Task", "ChatGPT", "Analysis"),
            ("demo-site", " ", "ChatGPT", "Analysis"),
            ("demo-site", "Task", "unknown", "Analysis"),
            ("demo-site", "Task", "ChatGPT", "unknown"),
        ):
            with self.assertRaises(ValueError):
                compile_task(self.root, pid, intent, provider, mode)

    def test_compile_task_feature_routing_and_stale_map(self):
        demo = create_demo(self.base / "demo")
        prompt = compile_task(demo, "demo-robot", "Inspect driver", feature="driver",
                              selected_skills=["demo-review"])
        self.assertIn("skills/demo-review/SKILL.md", prompt)
        self.assertIn("workspace:contexts/demo-robot/CURRENT.md#Decisions", prompt)
        index = demo / "contexts/INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("2030-01-01-01", "2030-01-01-02"), encoding="utf-8")
        with self.assertRaises(ValueError):
            compile_task(demo, "demo-robot", "Inspect driver", feature="driver")

    def test_compile_task_does_not_write_or_read_unrelated_context(self):
        import hashlib
        demo = create_demo(self.base / "demo")
        other = demo / "contexts" / "unrelated-project"
        other.mkdir()
        (other / "CURRENT.md").write_text("UNRELATED-FICTIONAL-CONTEXT", encoding="utf-8")
        def snapshot():
            return {p.relative_to(demo).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in demo.rglob("*") if p.is_file()}
        before = snapshot()
        prompt = compile_task(demo, "demo-robot", "Inspect driver", feature="driver")
        self.assertNotIn("UNRELATED-FICTIONAL-CONTEXT", prompt)
        self.assertNotIn("unrelated-project", prompt)
        self.assertEqual(snapshot(), before)
        with self.assertRaises(ValueError):
            compile_task(demo, "demo-robot", "Inspect", feature="missing")
        with self.assertRaises(ValueError):
            compile_task(demo, "demo-robot", "x" * 12001)
        self.assertEqual(snapshot(), before)

    def test_demo_workspace(self):
        demo = create_demo(self.base / "demo")
        self.assertEqual(registry(demo)[0]["id"], "demo-robot")
        self.assertEqual(verify(demo, "demo-robot"), ([], []))
        self.assertEqual(len(project_files(demo, "demo-robot")), 4)
        self.assertEqual(skills(demo), ["demo-review"])
        self.assertIn("demo-robot", make_prompt(demo, "demo-robot"))
        self.assertEqual(registry(self.root)[0]["id"], "demo-site")

    def test_feature_map_routing(self):
        demo = create_demo(self.base / "demo")
        info = load_feature_map(demo, "demo-robot")
        self.assertEqual(check_feature_map(demo, "demo-robot", info), ([], []))
        self.assertEqual([r["id"] for r in find_features(info, "motor driver")], ["driver"])
        self.assertEqual([r["id"] for r in feature_routes(info, "driver")], ["driver", "design"])
        prompt = make_feature_prompt(demo, "demo-robot", "driver")
        self.assertIn("Focus only on feature driver", prompt)
        self.assertIn("Do not modify files", prompt)
        self.assertIn("workspace:contexts/demo-robot/CURRENT.md#Decisions", prompt)

    def test_feature_map_stale(self):
        demo = create_demo(self.base / "demo")
        index = demo / "contexts/INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("2030-01-01-01", "2030-01-01-02"), encoding="utf-8")
        info = load_feature_map(demo, "demo-robot")
        self.assertTrue(check_feature_map(demo, "demo-robot", info)[1])
        with self.assertRaises(ValueError):
            make_feature_prompt(demo, "demo-robot", "driver")

    def test_feature_map_invalid_paths_dependencies(self):
        demo = create_demo(self.base / "demo")
        info = load_feature_map(demo, "demo-robot")
        info["rows"]["design"]["sources"] = ["workspace:../escape.md", "workspace:missing.md"]
        info["rows"]["design"]["deps"] = ["driver"]
        errors, warnings = check_feature_map(demo, "demo-robot", info)
        self.assertTrue(any("cycle" in e for e in errors))
        self.assertTrue(any("Invalid scoped source" in e for e in errors))
        self.assertTrue(any("missing source" in e for e in errors))
        info["rows"]["design"]["deps"] = ["unknown"]
        self.assertTrue(any("Unknown dependency" in e for e in check_feature_map(demo, "demo-robot", info)[0]))

    def test_feature_map_missing_and_duplicate(self):
        self.assertIsNone(load_feature_map(self.root, "demo-site"))
        self.assertTrue(check_feature_map(self.root, "demo-site", None)[1])
        demo = create_demo(self.base / "demo")
        path = demo / "contexts/demo-robot/FEATURE_MAP.md"
        path.write_text(path.read_text(encoding="utf-8") +
                        "| design | Duplicate | test | workspace:AGENTS.md | - | example |\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_feature_map(demo, "demo-robot")

    def test_demo_no_overwrite(self):
        existing = self.base / "existing"
        existing.mkdir()
        marker = existing / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            create_demo(existing)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_duplicate_new_project(self):
        with self.assertRaises(ValueError):
            make_prompt(self.root, "demo-site", "New project", project_root="demo-root")

    def test_invalid_project(self):
        with self.assertRaises(ValueError):
            make_prompt(self.root, "../demo-site")

    def test_path_escape(self):
        with self.assertRaises(ValueError):
            read_text(self.root, "../outside.md")

    def test_skills(self):
        save_skill(self.root, "coding", "# Coding")
        self.assertEqual(skills(self.root), ["coding"])
        self.assertIn("skills/coding/SKILL.md", make_prompt(self.root, "demo-site", selected_skills=["coding"]))
        with self.assertRaises(ValueError):
            make_prompt(self.root, "demo-site", selected_skills=["missing"])
        with self.assertRaises(ValueError):
            save_skill(self.root, "coding", "overwrite")
        with self.assertRaises(ValueError):
            save_skill(self.root, "coding", "overwrite", previous="stale")
        save_skill(self.root, "coding", "# Updated", previous="# Coding")
        self.assertEqual(read_text(self.root, "skills/coding/SKILL.md"), "# Updated")

    def test_backup_roundtrip(self):
        save_skill(self.root, "coding", "# Coding")
        (self.project / "raw.bin").write_bytes(b"fictional raw data")
        target = self.base / "backup.zip"
        count = backup(self.root, target)
        with zipfile.ZipFile(target) as z:
            self.assertNotIn("contexts/demo-site/raw.bin", z.namelist())
        dest = self.base / "restored"
        self.assertEqual(restore(target, dest), count)
        self.assertEqual(registry(dest), registry(self.root))
        self.assertEqual(skills(dest), ["coding"])
        with self.assertRaises(ValueError):
            restore(target, dest)
        with self.assertRaises(FileExistsError):
            backup(self.root, target)

    def layered_demo(self):
        root = create_demo(self.base / "layered")
        for name, target in LAYERS.items():
            if (root / name).exists():
                dest = root / target
                dest.parent.mkdir(parents=True, exist_ok=True)
                (root / name).rename(dest)
        (root / "workspace.json").write_text('{"schema":1,"layout":"layered"}')
        return root

    def test_layered_registry_history_and_cli(self):
        root = self.layered_demo()
        self.assertEqual(verify(root, "demo-robot"), ([], []))
        self.assertEqual(registry(root)[0]["id"], "demo-robot")
        files = project_files(root, "demo-robot")
        self.assertTrue(all(p.startswith("knowledge/contexts/") for p in files))
        self.assertIn("Fictional", read_text(root, files[0]))
        self.assertFalse((root / "contexts").exists())

    def test_layered_prompts_and_features(self):
        root = self.layered_demo()
        prompt = compile_task(root, "demo-robot", "Review driver", feature="driver",
                              selected_skills=["demo-review"])
        self.assertIn("core/protocol/WORKFLOW.md", prompt)
        self.assertIn("knowledge/contexts/INDEX.md", prompt)
        self.assertIn("intelligence/skills/demo-review/SKILL.md", prompt)
        self.assertIn("workspace:knowledge/contexts/demo-robot/CURRENT.md#Decisions", prompt)
        self.assertIn("workspace:knowledge/contexts/", make_feature_prompt(root, "demo-robot", "driver"))
        self.assertEqual(check_feature_map(root, "demo-robot", load_feature_map(root, "demo-robot")), ([], []))

    def test_layered_backup_calendar_and_skill_roundtrip(self):
        root = self.layered_demo()
        event = save_calendar_event(root, "Review", "2030-01-01", project="demo-robot")
        save_skill(root, "new-skill", "# Test")
        self.assertTrue((root / "personal/calendar.json").is_file())
        self.assertTrue((root / "intelligence/skills/new-skill/SKILL.md").is_file())
        target = self.base / "layered.zip"
        count = backup(root, target)
        with zipfile.ZipFile(target) as z:
            self.assertIn("workspace.json", z.namelist())
            self.assertIn("contexts/INDEX.md", z.namelist())
            self.assertNotIn("knowledge/contexts/INDEX.md", z.namelist())
        dest = self.base / "restored-layered"
        self.assertEqual(restore(target, dest), count)
        self.assertEqual(verify(dest, "demo-robot"), ([], []))
        self.assertEqual(calendar_events(dest), [event])
        self.assertEqual(skills(dest), skills(root))
        self.assertFalse((dest / "contexts").exists())
        self.assertTrue((dest / "knowledge/contexts/INDEX.md").is_file())

    def test_layered_manifest_invalid(self):
        root = self.layered_demo()
        for value in ('{"schema":1,"layout":"bad"}', '{"schema":true,"layout":"layered"}',
                      '{"schema":1,"layout":"legacy","layout":"layered"}', '{"schema":1,"layout":"layered","contexts":"../outside"}'):
            (root / "workspace.json").write_text(value)
            with self.assertRaises(ValueError):
                registry(root)

    def test_layered_collision_fails_closed(self):
        root = self.layered_demo()
        (root / "contexts").mkdir()
        for name in ("contexts/INDEX.md", "knowledge/contexts/INDEX.md"):
            with self.assertRaises(ValueError):
                WorkspacePaths(root).path(name)

    def test_layered_symlink_fails_closed(self):
        root = self.layered_demo()
        (root / "personal").symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(ValueError):
            calendar_events(root)

    def test_layered_initialize(self):
        root = self.base / "new-layered"
        root.mkdir()
        (root / "workspace.json").write_text('{"schema":1,"layout":"layered"}')
        initialize(root)
        self.assertTrue((root / "core/protocol/WORKFLOW.md").is_file())
        self.assertTrue((root / "knowledge/contexts/INDEX.md").is_file())
        self.assertFalse((root / "contexts").exists())
        self.assertEqual(initialize(root)[0], 0)

    def test_restore_invalid_manifest_no_destination(self):
        target = self.base / "bad-layout.zip"
        with zipfile.ZipFile(target, "w") as z:
            z.writestr("AGENTS.md", "fictional")
            z.writestr("contexts/INDEX.md", "fictional")
            z.writestr("workspace.json", '{"schema":1,"layout":"other"}')
        dest = self.base / "bad-layout"
        with self.assertRaises(ValueError):
            restore(target, dest)
        self.assertFalse(dest.exists())

    def test_backup_destination(self):
        with self.assertRaises(ValueError):
            backup(self.root, self.root / "backup.zip")

    def test_restore_traversal(self):
        target = self.base / "malicious.zip"
        with zipfile.ZipFile(target, "w") as z:
            z.writestr("AGENTS.md", "fictional")
            z.writestr("contexts/INDEX.md", "fictional")
            z.writestr("../escape.md", "fictional")
        with self.assertRaises(ValueError):
            restore(target, self.base / "restored")
        self.assertFalse((self.base / "restored").exists())

    def test_restore_windows_path(self):
        target = self.base / "malicious.zip"
        with zipfile.ZipFile(target, "w") as z:
            z.writestr("AGENTS.md", "fictional")
            z.writestr("contexts/INDEX.md", "fictional")
            z.writestr("contexts/..\\escape.md", "fictional")
        with self.assertRaises(ValueError):
            restore(target, self.base / "restored")


if __name__ == "__main__":
    unittest.main()
