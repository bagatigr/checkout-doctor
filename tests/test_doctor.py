"""Unit and filesystem tests; every project and version observation is synthetic."""
import importlib.util
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sp = importlib.util.spec_from_file_location("checked_doctor", BASE / "checkout_doctor.py")
cd = importlib.util.module_from_spec(sp)
sys.modules[sp.name] = cd
sp.loader.exec_module(cd)


def matches(spec, version):
    return any(b.has(tuple(map(int, version.split(".")))) for b in cd.ranges(spec))


def observed(**items):
    return {t: (cd.Tool(True, items[t], "synthetic") if isinstance(items.get(t), str)
                else cd.Tool(False, None, "explicitly absent") if t in items
                else cd.Tool(None, None, "not observed")) for t in cd.TOOLS}


def pairs(report):
    return {(c["subject"], c["status"]) for c in report["checks"]}


class RangeTests(unittest.TestCase):
    def test_bounds_table(self):
        # In-bound and immediately out-of-bound examples, including partial comparators.
        cases = [
            ("20", "20.12.7", "21.0.0"), ("v20.1", "20.1.9", "20.2.0"),
            ("=20.1.0", "20.1.0", "20.1.1"), ("20.1.X", "20.1.999", "20.2.0"),
            ("^20.1.2", "20.99.3", "21.0.0"), ("^0.2.3", "0.2.99", "0.3.0"),
            ("^0.0.3", "0.0.3", "0.0.4"), ("^0.0", "0.0.99", "0.1.0"),
            ("^0", "0.9.9", "1.0.0"), ("~3", "3.9.9", "4.0.0"),
            ("~3.2", "3.2.9", "3.3.0"), ("~3.2.4", "3.2.9", "3.2.3"),
            (">2", "3.0.0", "2.9.9"), (">2.3", "2.4.0", "2.3.987"),
            (">2.3.4", "2.3.5", "2.3.4"), ("<2.3", "2.2.999", "2.3.0"),
            ("<=2", "2.999.999", "3.0.0"), ("<=2.3", "2.3.999", "2.4.0"),
            (">= 20.9 < 21", "20.9.0", "20.8.999"),
            ("18 || >=20.5 <21", "20.9.0", "19.6.0"),
            ("1.2.3 - 2.3", "2.3.99", "2.4.0"), ("1 - 2.3.4", "2.3.4", "2.3.5"),
            ("2.1.0+build.8", "2.1.0", "2.1.1"), ("^0.0.x", "0.0.4", "0.1.0"),
            ("^0.x", "0.9.4", "1.0.0"), (">=1 <2 || >=2 <3", "2.9.9", "3.0.0"),
        ]
        for spec, yes, no in cases:
            with self.subTest(spec=spec):
                self.assertTrue(matches(spec, yes))
                self.assertFalse(matches(spec, no))

    def test_glob_and_empty_sets(self):
        for s in ["*", "X", "^*", "~*", ">=*", "<=x"]:
            self.assertTrue(matches(s, "99.0.1"))
        for s in ["<*", ">*", ">=20 <20", "^0.2.3 0.3.x", "<0.0.0"]:
            self.assertEqual(cd.ranges(s), [])

    def test_finite_component_bound_and_carry(self):
        n = cd.MAX_COMPONENT
        self.assertEqual(cd.ranges(f">{n}"), [])
        self.assertEqual(cd.ranges(f">0.0.{n} <0.1"), [])
        self.assertTrue(matches(f">0.0.{n}", "0.1.0"))
        self.assertTrue(matches(f"^{n}.0.0", f"{n}.1.2"))
        self.assertTrue(matches(f"{n}.{n}.{n}", f"{n}.{n}.{n}"))

    def test_unsupported_fails_closed(self):
        for s in ("", "lts/*", "next", "18 ||", "|| 18", "18 || broken",
                  "18.0.0-beta.1", ">=20, <23", "1.*.3", "01.0.0",
                  "20 || https://example.invalid", "~>3", "2.3.4.5",
                  "9007199254740992", "1" * 600, ">=20 <10 unknown"):
            with self.subTest(s=s), self.assertRaises(cd.Unsupported):
                cd.ranges(s)

    def test_pin_comments_and_numerical_precision(self):
        self.assertEqual(cd.normalize_pin("# foo\nv22.4.1 # selected\n"), "v22.4.1")
        for s in ("lts/*", "node", ">=20", "18\n20", "# no version", "20.x"):
            with self.assertRaises(cd.Unsupported):
                cd.normalize_pin(s)

    def test_intersection_matches_two_separate_membership_checks(self):
        specs = ["*", "<=1", "^0.1.2", "~1.2", ">0 <3", "0 || 2.1.x",
                 "0.2 - 2.0.1", "1.1.0 || 1.1.1", "<0"]
        points = list(itertools.product(range(4), range(4), range(4)))
        for a, b in itertools.product(specs, repeat=2):
            aa, bb = cd.ranges(a), cd.ranges(b)
            both = cd.overlap(aa, bb)
            for v in points:
                self.assertEqual(any(x.has(v) for x in both),
                                 any(x.has(v) for x in aa) and any(x.has(v) for x in bb))


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "project"
        self.root.mkdir()
        self.tools = observed(node="22.4.1", npm="10.8.2", pnpm="9.0.1")
    def file(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")
    def manifest(self, **meta):
        self.file("package.json", json.dumps(meta))
    def run_doctor(self):
        return cd.audit(self.root, self.tools)
    def test_happy_path(self):
        self.manifest(engines={"node": "20 || 22", "npm": "^10"}, packageManager="npm@10.8.2")
        self.file(".nvmrc", "22")
        self.file(".node-version", "22.4")
        self.file("package-lock.json", "{}")
        result = self.run_doctor()
        self.assertEqual(result["result"], "pass")
        self.assertIn(("packageManager", "OK"), pairs(result))
        self.assertIn(("engines.npm", "OK"), pairs(result))
    def test_disjoint_node_declarations_report_a_local_project_conflict(self):
        self.manifest(engines={"node": ">=22"}, packageManager="npm@10.8.2")
        self.file(".nvmrc", "18")
        checks = pairs(self.run_doctor())
        self.assertIn(("node declarations", "CONFLICT"), checks)
        self.assertIn((".nvmrc", "MISMATCH"), checks)
    def test_overlapping_declarations_need_not_match_arbitrary_installed_node(self):
        self.manifest(engines={"node": ">=20 <21"}, packageManager="npm@10.8.2")
        self.file(".node-version", "20.8")
        checks = pairs(self.run_doctor())
        self.assertNotIn(("node declarations", "CONFLICT"), checks)
        self.assertIn(("engines.node", "MISMATCH"), checks)
    def test_conflict_even_without_host_version(self):
        self.manifest(engines={"node": "^18 || ^20"}, packageManager="npm@10.8.2")
        self.file(".nvmrc", "22")
        self.tools = observed(npm="10.8.2")
        r = self.run_doctor()
        self.assertEqual(r["exit_code"], 1)
        self.assertIn(("node declarations", "CONFLICT"), pairs(r))
        self.assertNotIn("MISMATCH", {x["status"] for x in r["checks"]})
    def test_prerelease_range_is_not_a_proven_mismatch(self):
        self.manifest(engines={"node": ">=22.0.0-rc.3"}, packageManager="npm@10.8.2")
        self.file(".nvmrc", "lts/*")
        r = self.run_doctor()
        self.assertEqual(r["exit_code"], 2)
        self.assertIn(("engines.node", "UNSUPPORTED"), pairs(r))
        self.assertIn((".nvmrc", "UNSUPPORTED"), pairs(r))
    def test_prerelease_observation_is_not_stable(self):
        self.manifest(engines={"node": "*"}, packageManager="npm@10.8.2")
        self.tools = observed(node="22.1.0-rc.0", npm="10.8.2")
        self.assertIn(("engines.node", "UNSUPPORTED"), pairs(self.run_doctor()))
    def test_garbled_observation_is_unknown(self):
        self.manifest(engines={"node": "20"}, packageManager="npm@10.8.2")
        self.tools = observed(node="Node maybe v20", npm="10.8.2")
        self.assertIn(("engines.node", "UNKNOWN"), pairs(self.run_doctor()))
    def test_bad_field_type_is_unknown(self):
        self.manifest(engines={"node": 22}, packageManager="npm@10.8.2")
        self.assertIn(("engines.node", "UNKNOWN"), pairs(self.run_doctor()))
    def test_missing_and_unobserved_are_not_the_same(self):
        self.manifest(packageManager="yarn@4.0.0")
        self.tools = observed(node="22.4.1", yarn=None)
        a = self.run_doctor()
        self.tools = observed(node="22.4.1")
        b = self.run_doctor()
        self.assertEqual((a["exit_code"], b["exit_code"]), (1, 2))
        self.assertIn(("yarn", "MISSING"), pairs(a))
        self.assertIn(("yarn", "UNKNOWN"), pairs(b))
    def test_pm_ranges_are_not_corepack_pins(self):
        self.manifest(packageManager="npm@^10")
        self.assertIn(("packageManager", "UNSUPPORTED"), pairs(self.run_doctor()))
    def test_integrity_is_not_authenticated(self):
        self.manifest(packageManager="npm@10.8.2+sha224.deadbeef")
        r = self.run_doctor()
        self.assertEqual(r["exit_code"], 0)
        self.assertIn(("packageManager metadata", "INFO"), pairs(r))
    def test_pinned_and_engine_manager_can_conflict(self):
        self.manifest(packageManager="npm@10.8.2", engines={"npm":"<10"})
        self.assertIn(("npm declarations", "CONFLICT"), pairs(self.run_doctor()))
    def test_other_managers_engine_does_not_require_installing_it(self):
        self.manifest(packageManager="npm@10.8.2", engines={"yarn":"<4"})
        r = self.run_doctor()
        self.assertEqual(r["result"], "pass")
        self.assertIn(("engines.yarn", "INFO"), pairs(r))
        self.assertNotIn("yarn", r["tools"])
    def test_infers_lock_family_not_a_version(self):
        self.manifest(engines={"pnpm": "^9"})
        self.file("pnpm-lock.yaml", "lockfileVersion: 9.0")
        self.assertEqual(self.run_doctor()["exit_code"], 0)
        self.assertIn(("engines.pnpm", "OK"), pairs(self.run_doctor()))
    def test_mixed_lock_families(self):
        self.manifest()
        self.file("pnpm-lock.yaml", "")
        self.file("yarn.lock", "")
        self.assertIn(("manager intent", "CONFLICT"), pairs(self.run_doctor()))
    def test_declared_manager_disagrees_with_lock(self):
        self.manifest(packageManager="pnpm@9.0.1")
        self.file("package-lock.json", "{}")
        self.assertIn(("manager intent", "CONFLICT"), pairs(self.run_doctor()))
    def test_two_npm_lock_names_are_one_family(self):
        self.manifest()
        self.file("npm-shrinkwrap.json", "{}")
        self.file("package-lock.json", "{}")
        r = self.run_doctor()
        self.assertEqual(r["exit_code"], 0)
        self.assertIn(("npm lockfiles", "INFO"), pairs(r))
    def test_no_implicit_manager(self):
        self.manifest()
        self.assertIn(("manager intent", "UNKNOWN"), pairs(self.run_doctor()))
    def test_absent_manifest_prevents_green(self):
        self.file("yarn.lock", "")
        self.assertIn(("package.json", "UNKNOWN"), pairs(self.run_doctor()))
    def test_ambiguous_or_invalid_json(self):
        for value in ('{"engines":{},"engines":{}}', "[]", "{", '{"x": NaN}'):
            self.file("package.json", value)
            self.assertIn(("package.json", "UNKNOWN"), pairs(self.run_doctor()))
    def test_literal_terminal_controls_never_appear_in_text_detail(self):
        self.manifest(engines={"node":"22\n\x1b[31mMESSAGE"},packageManager="npm@10.8.2")
        detail = next(x["detail"] for x in self.run_doctor()["checks"] if x["subject"] == "engines.node")
        self.assertNotIn("\n", detail)
        self.assertNotIn("\x1b", detail)
    def test_oversized_small_file_not_treated_as_a_mismatch(self):
        self.file(".nvmrc", "2" * 5000)
        self.manifest(packageManager="npm@10.8.2")
        self.assertIn((".nvmrc", "UNKNOWN"), pairs(self.run_doctor()))
    @unittest.skipUnless(os.name == "posix", "symlinks")
    def test_symlinks_and_special_files_are_not_read(self):
        self.manifest(packageManager="npm@10.8.2")
        outside = self.base / "outside"
        outside.write_text("18", encoding="utf-8")
        (self.root / ".nvmrc").symlink_to(outside)
        (self.root / "yarn.lock").symlink_to(outside)
        os.mkfifo(self.root / ".node-version")
        r = pairs(self.run_doctor())
        for key in [".nvmrc", ".node-version", "yarn.lock"]:
            self.assertIn((key, "UNKNOWN"), r)
        self.assertNotIn(("manager intent", "CONFLICT"), r)
    def test_snapshots_never_probe_or_read_path(self):
        self.manifest(packageManager="npm@10.8.2", scripts={"preinstall":"synthetic-placeholder"})
        with patch.object(cd, "host_tool", side_effect=AssertionError), patch.object(cd.subprocess, "run", side_effect=AssertionError):
            self.assertEqual(self.run_doctor()["exit_code"], 0)
    def test_snapshot_schema(self):
        path = self.root / "snapshot.json"
        for raw in ['{"npm":false}', '{"unknown":"1.2.3"}', "[]", '{"node":""}']:
            path.write_text(raw)
            with self.assertRaises(cd.DataIssue):
                cd.snapshot(path)
        path.write_text('{"node":"v20.0.0", "npm":null}')
        s = cd.snapshot(path)
        self.assertEqual(s["node"].version, "v20.0.0")
        self.assertIs(s["npm"].present, False)
        self.assertIsNone(s["pnpm"].present)


@unittest.skipUnless(os.name == "posix", "live discovery is POSIX-only")
class HostTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "repo"
        self.out = self.base / "host-bin"
        self.root.mkdir()
        self.out.mkdir()
    def executable(self, p, data="#!/bin/sh\n# synthetic fixture; never run\n"):
        p.write_text(data)
        p.chmod(0o755)
    def test_default_does_not_execute_external_wrapper(self):
        self.executable(self.out / "node")
        with patch.dict(os.environ, {"PATH":str(self.out)}), patch.object(cd.subprocess, "run", side_effect=AssertionError):
            self.assertTrue(cd.host_tool("node", self.root).present)
            self.assertIsNone(cd.host_tool("node", self.root, True).version)
    def test_first_local_path_stops_before_global_fallback(self):
        self.executable(self.root / "node")
        self.executable(self.out / "node")
        with patch.dict(os.environ, {"PATH":os.pathsep.join(map(str,[self.root,self.out]))}):
            self.assertIsNone(cd.host_tool("node", self.root, True).present)
    def test_external_link_to_local_binary_rejected(self):
        self.executable(self.root / "node")
        (self.out / "node").symlink_to(self.root / "node")
        with patch.dict(os.environ, {"PATH":str(self.out)}):
            self.assertIsNone(cd.host_tool("node", self.root, True).present)
    def test_local_link_to_external_binary_rejected(self):
        self.executable(self.out / "node")
        (self.root / "node").symlink_to(self.out / "node")
        with patch.dict(os.environ, {"PATH":str(self.root)}):
            self.assertIsNone(cd.host_tool("node", self.root, True).present)
    def test_local_binary_rejected_when_root_is_a_symlink(self):
        self.executable(self.root / "node")
        alias = self.base / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        for entry, root in [(self.root, alias), (alias, self.root)]:
            with self.subTest(entry=entry.name), patch.dict(os.environ, {"PATH":str(entry)}):
                self.assertIsNone(cd.host_tool("node", root, True).present)
    def test_local_binary_rejected_when_path_differs_only_by_case(self):
        self.executable(self.root / "node")
        other = self.base / "REPO"
        if not other.exists():
            self.skipTest("case-sensitive volume: REPO and repo are different directories")
        for entry, root in [(other, self.root), (self.root, other)]:
            with self.subTest(entry=entry.name), patch.dict(os.environ, {"PATH":str(entry)}), \
                 patch.object(cd, "native", return_value=True), \
                 patch.object(cd.subprocess, "run", side_effect=AssertionError("executed a checkout-local binary")):
                self.assertIsNone(cd.host_tool("node", root.resolve(), True).present)
    def test_external_tool_found_when_collapsed_parent_reference_does_not_exist(self):
        self.executable(self.out / "node")
        deep = self.base / "deep" / "er"
        deep.mkdir(parents=True)
        (self.base / "link").symlink_to(deep, target_is_directory=True)
        # On disk link/../../host-bin is host-bin; collapsing the text first names nothing.
        entry = self.base / "link" / ".." / ".." / "host-bin"
        with patch.dict(os.environ, {"PATH":str(entry)}):
            self.assertIs(cd.host_tool("node", self.root).present, True)
    def test_unreadable_ancestor_is_unknown_not_external(self):
        self.executable(self.out / "node")
        with patch.dict(os.environ, {"PATH":str(self.out)}), patch.object(cd, "inside", side_effect=PermissionError):
            self.assertIsNone(cd.host_tool("node", self.root, True).present)
    def test_manager_version_from_matching_bin_map_without_running_it(self):
        package = self.base / "host" / "npm"
        binary = package / "bin" / "npm-cli.js"
        binary.parent.mkdir(parents=True)
        self.executable(binary)
        (self.out/"npm").symlink_to(binary)
        manifest = package/"package.json"
        with patch.dict(os.environ, {"PATH":str(self.out)}), patch.object(cd.subprocess, "run", side_effect=AssertionError):
            for name, entry, expected in [("corepack","bin/npm-cli.js",None),
                                          ("npm","other.js",None), ("npm","bin/npm-cli.js","10.8.2")]:
                manifest.write_text(json.dumps({"name":name,"version":"10.8.2","bin":{"npm":entry}}))
                self.assertEqual(cd.host_tool("npm", self.root, True).version, expected)
    def test_missing_vs_unset_path(self):
        with patch.dict(os.environ, {"PATH":str(self.out)}, clear=True):
            self.assertIs(cd.host_tool("bun", self.root).present, False)
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(cd.host_tool("bun", self.root).present)
    def test_opt_in_probe_has_fixed_arguments_and_clean_environment(self):
        self.executable(self.out / "node")
        with patch.dict(os.environ, {"PATH":str(self.out), "NODE_OPTIONS":"--synthetic"}), \
             patch.object(cd, "native", return_value=True), patch.object(cd.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b"v22.4.1\n")
            self.assertEqual(cd.host_tool("node", self.root, True).version, "v22.4.1")
            args, kw = run.call_args
            # The resolved path is what runs; macOS temp directories sit behind a symlink.
            self.assertEqual(args[0], [str((self.out/"node").resolve()), "--version"])
            self.assertEqual(kw["env"], {"LC_ALL":"C"})
            self.assertEqual(kw["cwd"], "/")
            self.assertNotIn("shell", kw)
    def test_missing_and_noisy_probe_never_manufacture_a_version(self):
        self.executable(self.out/"node")
        with patch.dict(os.environ, {"PATH":str(self.out)}), patch.object(cd, "native", return_value=True), \
             patch.object(cd.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"found v22 but uncertain\n")):
            self.assertIsNone(cd.host_tool("node", self.root, True).version)


if __name__ == "__main__":
    unittest.main()

