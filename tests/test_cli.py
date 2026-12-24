"""Smoke tests run the actual executable, not the audit() function."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

BASE = Path(__file__).resolve().parents[1]
SCRIPT = BASE / "checkout_doctor.py"
FIX = BASE / "examples"
SNAP = FIX / "observed.json"


def cli(*args, path=None, cwd=None):
    env = dict(os.environ)
    if path is not None:
        env["PATH"] = str(path)
    return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *map(str,args)],
                          cwd=cwd or BASE, env=env, capture_output=True,
                          text=True, timeout=6, check=False)


class CliSmoke(unittest.TestCase):
    def test_passing_checkout_exit_0_json(self):
        r = cli(FIX/"green", "--snapshot", SNAP, "--json", path="")
        self.assertEqual(r.returncode, 0, r.stderr)
        a = json.loads(r.stdout)
        self.assertEqual((a["schema_version"], a["result"], a["evidence_mode"]), (1, "pass", "snapshot"))
        self.assertEqual(a["tools"]["npm"]["version"], "10.8.2")
    def test_red_checkout_exit_1_with_fix_order(self):
        r = cli(FIX/"red", "--snapshot", SNAP)
        self.assertEqual(r.returncode, 1)
        self.assertIn("MISMATCH", r.stdout)
        self.assertIn("CONFLICT", r.stdout)
        self.assertIn("Reconcile the node declarations", r.stdout)
        self.assertNotIn("Select a node version satisfying", r.stdout)
        self.assertIn("packageManager selects pnpm; root lockfile families: yarn", r.stdout)
    def test_review_checkout_exit_2_no_fabricated_mismatch(self):
        r = cli(FIX/"review", "--snapshot", SNAP, "--json")
        self.assertEqual(r.returncode, 2)
        a = json.loads(r.stdout)
        self.assertEqual(a["result"],"review")
        statuses = {i["status"] for i in a["checks"]}
        self.assertTrue({"UNKNOWN", "UNSUPPORTED"} <= statuses)
        self.assertFalse({"MISMATCH", "MISSING", "CONFLICT"} & statuses)
    def test_bad_root_and_snapshot_are_structured(self):
        for args in [(FIX/"absent", "--snapshot", SNAP), (FIX/"green", "--snapshot", FIX/"absent.json")]:
            with self.subTest(args=args):
                r = cli(*args, "--json")
                self.assertEqual(r.returncode, 2)
                self.assertEqual(json.loads(r.stdout)["checks"][0]["status"], "UNKNOWN")
                self.assertNotIn("Traceback", r.stderr)
    def test_version_and_help(self):
        self.assertEqual(cli("--version").stdout.strip(), "Checkout Doctor 1.0.0")
        self.assertIn("--probe-node", cli("--help").stdout)
    @unittest.skipUnless(os.name == "posix", "POSIX PATH fixture")
    def test_native_probe_never_calls_checkout_local_programs_or_lifecycle(self):
        with TemporaryDirectory() as d:
            root = Path(d) / "repo with space"
            bins = root/"bin"
            bins.mkdir(parents=True)
            (root/"package.json").write_text(json.dumps({"packageManager":"npm@10.8.2",
                "engines":{"node":">=20"}, "scripts":{"preinstall":"echo synthetic > lifecycle-marker"}}))
            for name in ("npm","node"):
                f = bins/name
                f.write_text("#!/bin/sh\necho synthetic > tool-marker\n")
                f.chmod(0o755)
            def tree():
                return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            original = tree()
            r = cli(root, "--probe-node", "--json", path=bins, cwd=root)
            self.assertEqual(r.returncode, 2)
            self.assertIsNone(json.loads(r.stdout)["tools"]["node"]["present"])
            self.assertEqual(tree(), original)
    @unittest.skipUnless(os.name == "posix", "POSIX PATH fixture")
    def test_default_static_path_metadata_without_snapshot(self):
        with TemporaryDirectory() as d:
            root, bins, pkg = [Path(d)/s for s in ("checkout", "tools", "host-npm")]
            for p in [root, bins, pkg/"bin"]: p.mkdir(parents=True)
            (root/"package.json").write_text('{"packageManager":"npm@10.8.2"}')
            (pkg/"package.json").write_text('{"name":"npm","version":"10.8.2","bin":{"npm":"bin/entry"}}')
            for f in [bins/"node", pkg/"bin/entry"]:
                f.write_text("#!/bin/sh\n# Synthetic stub, not a runtime.\n")
                f.chmod(0o755)
            (bins/"npm").symlink_to(pkg/"bin/entry")
            r = cli(root, "--json", path=bins)
            self.assertEqual(r.returncode, 0)
            report = json.loads(r.stdout)
            self.assertEqual(report["evidence_mode"], "static-path")
            self.assertEqual(report["tools"]["npm"]["version"], "10.8.2")
            self.assertIsNone(report["tools"]["node"]["version"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

