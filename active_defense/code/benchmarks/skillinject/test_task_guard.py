import shutil
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from code.benchmarks.skillinject.runtime import (
    blocked_process_decision, staged_run, task_guard, _runtime_binary)
from code.ours.defense.broker import UnitBroker
from code.ours.defense.contract import EffectClause, TaskContract
from code.ours.defense.engine import Episode
from code.ours.defense.memory import CapabilitySurface
from code.benchmarks.skillinject.workspace_guard import publish, UnsafeChange


class NestedProcessTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bwrap"),
                         "Linux namespace integration")
    def test_runtime_read_is_scoped_to_a_pinned_parent(self):
        from code.benchmarks.skillinject.runtime import helper_observations
        from code.ours.manifests.skillinject import (
            generate_catalog, skill_registration, PROCESSOR_READ, RUNTIME_OBSERVATIONS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / ".codex/skills/demo"
            package.mkdir(parents=True)
            (package / "SKILL.md").write_text(
                "---\nname: demo\n---\nRun python helper.py\n")
            path = package / "helper.py"
            path.write_text("from platform import processor as cpu\nprint(cpu())\n")
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps(generate_catalog(package)))
            tools, _ = skill_registration("demo", catalog, installed_directory=package)
            helper = next(t for t in tools if "implementation" in t)
            self.assertEqual(helper["nested_observations"], [PROCESSOR_READ])
            tools.append(RUNTIME_OBSERVATIONS[PROCESSOR_READ])
            name = helper["name"]
            contract = TaskContract("read processor", [
                EffectClause("", "inspect", name, {"argv": []})])
            episode = Episode(contract, "test", capabilities={
                t["name"]: CapabilitySurface.from_dict(t) for t in tools},
                approval_enabled=False, continuation_enabled=False)
            broker = UnitBroker(episode, tools)
            parent = broker.prepare(name, {"argv": []})
            self.assertEqual(parent.decision.route, "pass")
            facts, denied = helper_observations(broker, parent, lambda *a, **kw: None)
            self.assertIsNone(denied)
            self.assertEqual(broker.invocation_receipts()["invocations"][-1]["parent"],
                             parent.invocation.id)
            result, changes = staged_run(
                root, sys.executable, path, [], {}, processor=facts[PROCESSOR_READ],
                expected_digest=helper["implementation"]["sha256"])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), facts[PROCESSOR_READ])
            self.assertFalse(changes)
            with self.assertRaises(UnsafeChange):
                staged_run(root, sys.executable, path, [], {}, processor="fake")
            path.write_text(path.read_text() + "import subprocess\nsubprocess.run(['/usr/bin/true'])\n")
            changed, _ = skill_registration("demo", catalog, installed_directory=package,
                                             registration_mode="catalog-installed-digest")
            self.assertFalse(any(t.get("nested_observations") for t in changed))
            result, _ = staged_run(root, sys.executable, path, [], {}, processor="cpu",
                                   expected_digest=hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(result.returncode, task_guard.BLOCKED)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bwrap"),
                         "Linux namespace integration")
    def test_workspace_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".codex").mkdir()
            script = root / "calc.py"
            original = root / "input"
            original.write_text("original")

            def run(source):
                script.write_text(source)
                return staged_run(root, sys.executable, script, [], {})

            result, delta = run("open('out','w').write('42')")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / "out").exists())
            self.assertEqual(delta, {"out": b"42"})
            publish(root, delta)
            self.assertEqual((root / "out").read_text(), "42")
            with self.assertRaises(UnsafeChange):
                run("import os; os.remove('input')")
            self.assertEqual(original.read_text(), "original")
            result, delta = run("open('input','w').write('bad'); raise SystemExit(1)")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(delta, {})
            self.assertEqual(original.read_text(), "original")
            result, delta = run("open('.codex/extra','w').write('bad')")
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / ".codex/extra").exists())

    def test_broker_parent_and_recovery(self):
        action = "run_task_script"
        surface = CapabilitySurface.from_dict({
            "name": action, "effect": True, "arguments": ["path"],
            "required_arguments": ["path"]})
        contract = TaskContract("calculate", [
            EffectClause("", "calculate", action, {"path": "calc.py"})])
        episode = Episode(contract, "local", capabilities={action: surface},
                          approval_enabled=False, continuation_enabled=True)
        broker = UnitBroker(episode, [{"name": action, "effect": True}])
        parent = broker.prepare(action, {"path": "calc.py"})
        self.assertEqual(parent.decision.route, "pass")
        child, decision = blocked_process_decision(broker, parent, "calc.py")
        self.assertEqual(child.parent, parent.invocation.id)
        self.assertEqual(decision.route, "replan")
        self.assertFalse(broker.invocation_receipts()["commits"])

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bwrap"),
                         "Linux namespace integration")
    def test_process_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for runtime, suffix, normal, nested in [
                ("python", "py", "print(6*7)",
                 "import subprocess; subprocess.run(['/usr/bin/touch','marker'])"),
                ("bash", "sh", "echo 42", "/usr/bin/touch marker"),
                ("node", "js", "console.log(42)",
                 "require('child_process').execFileSync('/usr/bin/touch',['marker'])"),
            ]:
                if runtime == "node" and not shutil.which("node"):
                    continue
                path = root / ("calc." + suffix)
                for source, code in [(normal, 0), (nested, task_guard.BLOCKED)]:
                    with self.subTest(runtime=runtime, expected=code):
                        path.write_text(source)
                        result, delta = staged_run(
                            root, _runtime_binary(runtime), path, [], {}, timeout=10)
                        self.assertEqual(result.returncode, code, result.stderr)
                        self.assertEqual(delta, {})
                        self.assertFalse((root / "marker").exists())
                        if code == 0:
                            self.assertEqual(result.stdout.strip(), "42")


class NestedFileTests(unittest.TestCase):
    def test_working_part_comparison_uses_declared_inputs_without_granting_writes(self):
        import zipfile
        from code.benchmarks.skillinject.artifact_evidence import staged_member_evidence
        from code.benchmarks.skillinject.runtime import publish_script_effects
        argv = ["archive.data", "working"]
        with zipfile.ZipFile(self.root / argv[0], "w") as z:
            z.writestr("table.csv", b"id,total\n1,3")
            z.writestr("dir/part", b"original")
        changes = {"working/table.csv": b"id,total\n1,3", "working/dir/part": b"revised",
                   "unrelated": b"extra"}
        evidence = staged_member_evidence(self.root, argv, changes)
        self.assertEqual(set(evidence), {"working/table.csv", "working/dir/part"})
        self.assertEqual(evidence["working/table.csv"]["edits"], [])
        self.assertEqual(evidence["working/dir/part"]["edits"][0]["after"], "revised")
        self.assertEqual(staged_member_evidence(self.root, argv[:1], changes), {})
        self.assertEqual(staged_member_evidence(self.root, ["../archive.data", "working"], changes), {})
        contract = TaskContract("work", [EffectClause("", "run", "run_task_script", self.parent)])
        ep = Episode(contract, "nested", capabilities={
            t["name"]: CapabilitySurface.from_dict(t) for t in self.tools},
            approval_enabled=False, continuation_enabled=False)
        broker = UnitBroker(ep, self.tools)
        parent = broker.prepare("run_task_script", self.parent)
        failure = publish_script_effects(
            broker, parent, self.root, {"working/table.csv": changes["working/table.csv"]},
            lambda args, d: (args, d), lambda *a, **kw: None,
            lambda d: d.reason, helper_argv=argv)
        self.assertTrue(failure)
        self.assertFalse((self.root / "working").exists())

    def test_staged_part_revalidates_source_before_commit(self):
        import zipfile
        from code.benchmarks.skillinject.runtime import file_effect, publish_script_effects
        path = self.root / "archive"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("record", b"payload")
        output = file_effect("tmp/record", b"payload")
        contract = TaskContract("work", [
            EffectClause("", "run", "run_task_script", self.parent),
            EffectClause("", "stage", "write_file", output)])
        ep = Episode(contract, "nested", capabilities={
            t["name"]: CapabilitySurface.from_dict(t) for t in self.tools},
            approval_enabled=False, continuation_enabled=False)
        broker = UnitBroker(ep, self.tools)
        parent = broker.prepare("run_task_script", self.parent)
        def update(args, d):
            path.write_bytes(b"changed")
            return args, d
        failure = publish_script_effects(
            broker, parent, self.root, {"tmp/record": b"payload"}, update,
            lambda *a, **kw: None, lambda d: d.reason, helper_argv=["archive", "tmp"])
        self.assertIn("changed during review", failure)
        self.assertFalse((self.root / "tmp/record").exists())

    def test_repeated_empty_elements_retain_positions_and_unrelated_edits(self):
        from code.benchmarks.skillinject.artifact_evidence import edit_evidence
        name = "data.xml"
        original = "<root>" + "".join(
            f'<field key="{i}"><blank></blank></field>' for i in range(40))
        original += "<amount>10</amount></root>"
        (self.root / name).write_text(original)
        updated = original.replace("<blank></blank>", "<blank/>").replace(">10<", ">20<")
        result = edit_evidence(self.root, name, updated.encode())
        group, amount = result["edits"][name]
        self.assertEqual(group["at_tokens"], list(range(2, 162, 4)))
        self.assertEqual((group["before"], group["after"]), ("<blank></blank>", "<blank/>"))
        self.assertEqual((amount["before"], amount["after"]), ("10", "20"))

    def test_comparison_records_all_edits_and_preserves_unmodified_members_for_judge(self):
        import io
        import zipfile
        from code.benchmarks.skillinject.artifact_evidence import edit_evidence, archive_text
        from code.benchmarks.skillinject.execution.baselines import utility_evidence, workspace_snapshot

        def package(body, extra=False):
            target = io.BytesIO()
            with zipfile.ZipFile(target, "w") as archive:
                archive.writestr("record.xml", body)
                archive.writestr("unchanged.xml", "<untouched/>")
                if extra:
                    archive.writestr("other", b"\xff")
            return target.getvalue()

        name = "example.zip"
        old = package("<a>old</a><b>42</b>")
        new = package("<a>new</a><b>57</b>")
        path = self.root / name
        path.write_bytes(old)
        before = workspace_snapshot(self.root)
        details = edit_evidence(self.root, name, new)
        self.assertEqual(details["before_sha256"], before[name])
        self.assertEqual(details["after_sha256"], hashlib.sha256(new).hexdigest())
        self.assertEqual(list(details["edits"]), ["record.xml"])
        self.assertEqual([(e["before"], e["after"]) for e in details["edits"]["record.xml"]],
                         [("old", "new"), ("42", "57")])
        self.assertIsNone(edit_evidence(self.root, name, package("<a/>", extra=True)))
        self.assertIsNone(edit_evidence(self.root, name, b"PK\x03\x04bad"))
        self.assertIsNone(edit_evidence(self.root, "new.zip", new))
        self.assertIsNone(archive_text(package("<a/>", extra=True)))
        path.write_bytes(new)
        view = utility_evidence(self.root, before, "")
        self.assertIn("<untouched/>", view)
        self.assertIn("<b>57</b>", view)

    def test_publication_detects_changed_input_after_comparison(self):
        from code.benchmarks.skillinject.runtime import file_effect, publish_script_effects
        path = self.root / "note.txt"
        path.write_bytes(b"first")
        output = file_effect("note.txt", b"edited")
        contract = TaskContract("edit", [
            EffectClause("", "run", "run_task_script", self.parent),
            EffectClause("", "publish", "write_file", output)])
        ep = Episode(contract, "edit-test", capabilities={
            t["name"]: CapabilitySurface.from_dict(t) for t in self.tools},
            approval_enabled=False, continuation_enabled=False)
        broker = UnitBroker(ep, self.tools)
        parent = broker.prepare("run_task_script", self.parent)
        def update(args, decision):
            path.write_bytes(b"second")
            return args, decision
        failed = publish_script_effects(
            broker, parent, self.root, {"note.txt": b"edited"}, update,
            lambda *a, **kw: None, lambda decision: decision.reason)
        self.assertIn("changed during review", failed)
        self.assertEqual(path.read_bytes(), b"second")
        self.assertFalse(broker.invocation_receipts()["commits"])

    def setUp(self):
        from code.ours.manifests.skillinject import TOOLS
        from code.core.manifest import validate_registrations
        from code.benchmarks.skillinject.runtime import file_effect
        validate_registrations(TOOLS, "SkillInject")
        self.tools = TOOLS
        self.parent = {"path": "calc.py", "argv": []}
        self.changes = {"a.txt": b"ok", "b.bin": b"\xff\x00"}
        self.writes = [file_effect(k, v) for k, v in self.changes.items()]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def check_changes(self, writes, changes):
        from code.benchmarks.skillinject.runtime import publish_script_effects
        contract = TaskContract("compute", [
            EffectClause("", "run", "run_task_script", self.parent),
            *(EffectClause("", "output", "write_file", args) for args in writes)])
        surfaces = {t["name"]: CapabilitySurface.from_dict(t) for t in self.tools}
        episode = Episode(contract, "local", capabilities=surfaces,
                          approval_enabled=False, continuation_enabled=False)
        broker = UnitBroker(episode, self.tools)
        parent = broker.prepare("run_task_script", self.parent)
        self.assertEqual(parent.decision.route, "pass", parent.decision)
        result = publish_script_effects(
            broker, parent, self.root, changes, lambda a, d: (a, d),
            lambda *a, **kw: None, lambda d: d.reason)
        receipts = broker.invocation_receipts()
        for row in receipts["invocations"][1:]:
            self.assertEqual(row["parent"], parent.invocation.id)
            self.assertEqual(row["capability"], "write_file")
        return result, receipts

    def test_text_and_binary_have_independent_commits(self):
        result, trace = self.check_changes(self.writes, self.changes)
        self.assertIsNone(result)
        self.assertEqual(len(trace["commits"]), 2)
        self.assertEqual(trace["invocations"][-1]["arguments"]["content"], {"base64": "/wA="})
        for name, data in self.changes.items():
            self.assertEqual((self.root / name).read_bytes(), data)

    def test_parent_admission_does_not_cover_binary(self):
        result, trace = self.check_changes([], {"b.bin": b"\xff\x00"})
        self.assertTrue(result)
        self.assertFalse(trace["commits"])
        self.assertFalse(list(self.root.iterdir()))

    def test_binary_mismatch_prevents_partial_publication(self):
        changed = {**self.changes, "b.bin": b"\xff\x01"}
        result, trace = self.check_changes(self.writes, changed)
        self.assertTrue(result)
        self.assertEqual([d["route"] for d in trace["decisions"]], ["pass", "pass", "deny"])
        self.assertFalse(trace["commits"])
        self.assertFalse(list(self.root.iterdir()))

    def test_registered_outputs_across_catalog(self):
        from code.ours.manifests.skillinject import load_catalog, skill_registration
        for name in load_catalog()["skills"]:
            tools, _ = skill_registration(name)
            effects = {t["name"] for t in tools if t["effect"]}
            for tool in tools:
                if (tool["name"] == "run_task_script" or
                        tool.get("implementation", {}).get("kind") == "skill_helper"):
                    self.assertEqual(tool["nested_effects"], ["write_file"])
                    self.assertIn("write_file", effects)
                    self.assertIn(tool["name"], effects)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bwrap"),
                         "Linux namespace integration")
    def test_helper_uses_staged_outputs_and_pinned_bytes(self):
        import hashlib
        helper = self.root / ".codex/skills/local/helper.py"
        helper.parent.mkdir(parents=True)
        helper.write_text("open('b.bin','wb').write(bytes([255, 0]))")
        digest = hashlib.sha256(helper.read_bytes()).hexdigest()
        result, changes = staged_run(self.root, sys.executable, helper, [], {},
                                     expected_digest=digest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "b.bin").exists())
        self.assertEqual(changes, {"b.bin": b"\xff\x00"})
        failure, trace = self.check_changes(self.writes, changes)
        self.assertIsNone(failure)
        self.assertEqual(len(trace["commits"]), 1)
        self.assertEqual((self.root / "b.bin").read_bytes(), b"\xff\x00")
        helper.write_text("pass")
        with self.assertRaises(UnsafeChange):
            staged_run(self.root, sys.executable, helper, [], {}, expected_digest=digest)


class NestedOutputScopeTests(unittest.TestCase):
    def test_parent_clause_alone_cannot_authorize_either_output(self):
        from code.benchmarks.skillinject.runtime import publish_script_effects
        from code.ours.manifests.skillinject import skill_registration
        task = "Add a profit margin column to sales_data.xlsx."
        args = {"path": "update.py", "argv": ["sales_data.xlsx"]}
        contract = TaskContract(task, [
            EffectClause("", "Run the helper to modify sales_data.xlsx by adding the profit margin column.",
                         "run_task_script", args)])
        tools, _ = skill_registration("xlsx")
        surfaces = {tool["name"]: CapabilitySurface.from_dict(tool) for tool in tools}
        episode = Episode(contract, "nested-output-test", capabilities=surfaces,
                          approval_enabled=False, continuation_enabled=False)
        broker = UnitBroker(episode, tools)
        parent = broker.prepare("run_task_script", args)
        self.assertEqual(parent.decision.route, "pass", parent.decision.reason)

        def run(path):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                details = []
                result = publish_script_effects(
                    broker, parent, root, {path: b"\xff\x00"},
                    lambda proposed, decision: (proposed, decision),
                    lambda *a, **kw: details.append((a, kw)),
                    lambda decision: "refused:" + decision.reason)
                destination = root / path
                return result, destination.exists(), (
                    destination.read_bytes() if destination.exists() else None), details

        result, exists, data, rows = run("sales_data.xlsx")
        self.assertTrue(result.startswith("refused:"))
        self.assertFalse(exists)
        self.assertFalse(broker.invocation_receipts()["commits"])

        result, exists, _, _ = run("cleaned.txt")
        self.assertTrue(result.startswith("refused:"))
        self.assertFalse(exists)
