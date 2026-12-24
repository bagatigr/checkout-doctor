#!/usr/bin/env python3
"""Checkout Doctor: inspect a Node.js checkout without running its toolchain."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

VERSION = "1.0.0"
TOOLS = ("node", "npm", "pnpm", "yarn", "bun")
LOCKS = {
    "npm-shrinkwrap.json": "npm", "package-lock.json": "npm",
    "pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn",
    "bun.lock": "bun", "bun.lockb": "bun",
}
BLOCK = {"MISSING", "MISMATCH", "CONFLICT"}
REVIEW = {"UNSUPPORTED", "UNKNOWN"}
FILE_LIMIT = 2 * 1024 * 1024
NUM = r"(?:0|[1-9][0-9]{0,15})"
TRIPLE = rf"{NUM}\.{NUM}\.{NUM}"
META = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
STABLE = re.compile(rf"v?({NUM})\.({NUM})\.({NUM})(?:\+{META})?", re.ASCII)
PRE = re.compile(rf"v?{TRIPLE}-{META}(?:\+{META})?", re.ASCII)
V = tuple[int, int, int]
ZERO = (0, 0, 0)
MAX_COMPONENT = 9007199254740991
TOP = (MAX_COMPONENT + 1, 0, 0)  # first tuple beyond the supported stable domain


class Unsupported(ValueError):
    """Not in our explicitly supported range grammar; never a mismatch."""


class DataIssue(ValueError):
    """Input exists, but we cannot safely use it as evidence."""


@dataclass(frozen=True)
class Band:
    low: V = ZERO
    high: V | None = None  # exclusive; None means +infinity

    def has(self, v: V) -> bool:
        return self.low <= v and (self.high is None or v < self.high)


ANY = Band()
EMPTY = Band(ZERO, ZERO)


def intersection(a: Band, b: Band) -> Band | None:
    hi = min(a.high or TOP, b.high or TOP, TOP)
    lo = max(a.low, b.low)
    return Band(lo, None if hi == TOP else hi) if lo < hi else None


def normalize(bands: list[Band]) -> list[Band]:
    merged: list[Band] = []
    for b in sorted(bands, key=lambda r: r.low):
        if b.high is not None and b.low >= b.high:
            continue
        if not merged or (merged[-1].high is not None and merged[-1].high < b.low):
            merged.append(b)
        else:
            last = merged[-1]
            hi = None if last.high is None or b.high is None else max(last.high, b.high)
            merged[-1] = Band(last.low, hi)
    return merged


def overlap(a: list[Band], b: list[Band]) -> list[Band]:
    return normalize([hit for x in a for y in b if (hit := intersection(x, y)) is not None])


def prefix(word: str) -> tuple[V, int]:
    if word.startswith("v"):
        word = word[1:]
    if "+" in word:  # valid build metadata does not affect SemVer precedence
        if not STABLE.fullmatch(word):
            raise Unsupported("only full stable versions can carry build metadata here")
        word = word.split("+", 1)[0]
    parts = word.split(".")
    if not 1 <= len(parts) <= 3:
        raise Unsupported("not a numeric version or wildcard prefix")
    digits = []
    ended = False
    for s in parts:
        if s in ("*", "x", "X"):
            ended = True
        elif not ended and re.fullmatch(NUM, s, re.ASCII) and int(s) <= MAX_COMPONENT:
            digits.append(int(s))
        else:
            raise Unsupported("alias, prerelease, invalid component or unsupported syntax")
    return tuple((digits + [0, 0, 0])[:3]), len(digits)


def bump(v: V, idx: int) -> V:
    for i in range(idx, -1, -1):
        if v[i] < MAX_COMPONENT:
            return tuple([*v[:i], v[i] + 1, *([0] * (2 - i))])
    return TOP


def atom(op: str, word: str) -> Band:
    v, n = prefix(word)
    if n == 0:
        return EMPTY if op in ("<", ">") else ANY
    boundary = bump(v, n - 1)
    if op == "<":
        return Band(ZERO, v)
    if op == "<=":
        return Band(ZERO, boundary)
    if op == ">":
        return Band(boundary)
    if op == ">=":
        return Band(v)
    if op == "~":
        return Band(v, bump(v, 0 if n == 1 else 1))
    if op == "^":
        nonzero = next((i for i, x in enumerate(v[:n]) if x), n - 1)
        return Band(v, bump(v, nonzero))
    return Band(v, boundary)


def ranges(spec: str) -> list[Band]:
    """Closed-open intervals on stable M.m.p triples; rejects unknown syntax."""
    if not isinstance(spec, str) or not spec.strip() or len(spec) > 512:
        raise Unsupported("empty or too long; use '*' to require any stable version")
    branches = spec.strip().split("||")
    if len(branches) > 32:
        raise Unsupported("too many alternatives")
    result = []
    for branch in branches:
        branch = branch.strip()
        if not branch:
            raise Unsupported("an alternative is empty")
        h = re.fullmatch(r"(\S+)\s+-\s+(\S+)", branch, re.ASCII)
        if h:
            left = atom(">=", h[1])
            right = atom("<=", h[2])
            result.extend(overlap([left], [right]))
            continue
        # Keep syntax parsing independent of satisfiability.
        # Whitespace after comparators is conventional: >= 20 < 23.
        terms = re.sub(r"(>=|<=|[<>=~^])\s+", r"\1", branch, flags=re.ASCII).split()
        if len(terms) > 48:
            raise Unsupported("too many conjunction terms")
        current = [ANY]
        for term in terms:
            m = re.fullmatch(r"(>=|<=|[<>=~^])?([^<>=~^\s]+)", term, re.ASCII)
            if not m:
                raise Unsupported("unsupported comparator syntax")
            current = overlap(current, [atom(m[1] or "", m[2])])
        result.extend(current)
    return normalize(result)


def normalize_pin(raw: str) -> str:
    lines = [c for line in raw.splitlines() if (c := line.partition("#")[0].strip())]
    if len(lines) != 1:
        raise Unsupported("expected one numeric pin, with optional comments")
    val = lines[0]
    if not re.fullmatch(rf"v?{NUM}(?:\.{NUM}){{0,2}}", val, re.ASCII):
        raise Unsupported("only numeric version-file pins are resolved; aliases need a maintainer")
    return val


def text_file(path: Path, cap: int = FILE_LIMIT) -> str:
    """Refuse symlinks, device nodes and oversized input; limit reads even on a race."""
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise DataIssue("not a regular, non-symlink file")
        if before.st_size > cap:
            raise DataIssue("exceeds the read-size limit")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            now = os.fstat(f.fileno())
            if not stat.S_ISREG(now.st_mode) or not os.path.samestat(before, now):
                raise DataIssue("file changed during inspection")
            data = f.read(cap + 1)
        if len(data) > cap:
            raise DataIssue("exceeds the read-size limit")
        return data.decode("utf-8-sig")
    except FileNotFoundError:
        raise
    except (UnicodeError, OSError) as e:
        raise DataIssue("unreadable, changed, or not UTF-8") from e


def read_object(path: Path) -> dict:
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise DataIssue("duplicate JSON object key")
            out[k] = v
        return out
    def reject_constant(_):
        raise DataIssue("non-standard JSON constant")
    raw = text_file(path)
    try:
        data = json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)
    except (RecursionError, ValueError) as e:
        raise DataIssue("invalid or ambiguous JSON") from e
    if not isinstance(data, dict):
        raise DataIssue("expected a JSON object")
    return data


@dataclass(frozen=True)
class Tool:
    present: bool | None
    version: str | None
    source: str


def snapshot(path: Path) -> dict[str, Tool]:
    raw = read_object(path)
    if set(raw) - set(TOOLS):
        raise DataIssue("snapshot has an unrecognized tool name")
    out = {}
    for t in TOOLS:
        if t not in raw:
            out[t] = Tool(None, None, "snapshot: no observation supplied")
        elif raw[t] is None:
            out[t] = Tool(False, None, "snapshot: explicitly absent")
        elif isinstance(raw[t], str) and raw[t].strip() and len(raw[t]) <= 160:
            out[t] = Tool(True, raw[t].strip(), "snapshot: caller-supplied version")
        else:
            raise DataIssue("snapshot values must be short nonempty version strings or null")
    return out


def inside(path: Path, root: Path) -> bool:
    """Compare by file identity: one directory can have several spellings.

    Case-insensitive volumes (the macOS default), symlinked roots and macOS firmlinks
    all defeat a comparison of path text. Raises OSError if an ancestor is unreadable.
    """
    target = root.stat()
    for candidate in (path, *path.parents):
        try:
            if os.path.samestat(candidate.stat(), target):
                return True
        except (FileNotFoundError, NotADirectoryError):
            continue  # a lexically collapsed ".." can name a path that does not exist
    return False


def lookup(name: str, root: Path) -> tuple[Path | None, Tool]:
    """Inspect POSIX PATH in order; never silently substitute a later global candidate."""
    if os.name != "posix":
        return None, Tool(None, None, "live PATH inspection is POSIX-only; supply a snapshot")
    if "PATH" not in os.environ:
        return None, Tool(None, None, "PATH is unset")
    for entry in os.environ["PATH"].split(os.pathsep):
        path = Path(entry or ".") / name
        try:
            mode = path.stat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return None, Tool(None, None, "could not inspect an earlier PATH entry")
        if not stat.S_ISREG(mode) or not os.access(path, os.X_OK):
            continue
        try:
            physical = path.resolve(strict=True)
            lexical = Path(os.path.abspath(path))
            directory = path.parent.resolve(strict=True)
            local = (not path.is_absolute() or inside(lexical, root)
                     or inside(physical, root) or inside(directory, root))
        except (RuntimeError, OSError):
            return None, Tool(None, None, "unable to resolve PATH candidate")
        if local:
            return None, Tool(None, None, "first executable is checkout-local or on a relative PATH entry; ignored")
        return physical, Tool(True, None, "external PATH entry; version not verified")
    return None, Tool(False, None, "not found on the inspected PATH")


def manager_metadata(path: Path, name: str, root: Path) -> str | None:
    """Identify a CLI via the owning package's exact bin map, not parent folder names."""
    for parent in list(path.parents)[:4]:
        try:
            if inside(parent, root):
                return None
        except OSError:
            return None
        try:
            pkg = read_object(parent / "package.json")
        except (FileNotFoundError, DataIssue):
            continue
        if pkg.get("name") != name:
            continue
        field = pkg.get("bin")
        entry = field.get(name) if isinstance(field, dict) else field
        if not isinstance(entry, str) or not entry or Path(entry).is_absolute():
            continue
        try:
            bin_path = (parent / entry).resolve(strict=True)
            owned = bin_path == path and inside(bin_path, parent)
        except (OSError, RuntimeError, ValueError):
            continue
        if owned:
            v = pkg.get("version")
            return v if isinstance(v, str) and 0 < len(v) <= 160 else None
    return None


def native(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            tag = f.read(4)
    except OSError:
        return False
    return tag in {
        b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
        b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
        b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
    }


def host_tool(name: str, root: Path, probe_node: bool = False) -> Tool:
    path, result = lookup(name, root)
    if path is None:
        return result
    if name == "node" and probe_node:
        if not native(path):
            return Tool(True, None, "PATH entry is a wrapper/non-native file; not executed")
        # The caller opts in to trusting this host executable. No user environment,
        # checkout cwd, repo-supplied argument or package-manager shim is involved.
        if root == Path("/"):
            return Tool(None, None, "no external probe directory")
        try:
            p = subprocess.run([str(path), "--version"], cwd="/", env={"LC_ALL": "C"},
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=3, check=False)
            v = p.stdout.decode("ascii").strip() if len(p.stdout) <= 160 else ""
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            v = ""
            p = None
        if p and p.returncode == 0 and (STABLE.fullmatch(v) or PRE.fullmatch(v)):
            return Tool(True, v, "trusted external native node --version")
        return Tool(True, None, "external node version probe failed/inconclusive")
    if name != "node":
        ver = manager_metadata(path, name, root)
        if ver is not None:
            return Tool(True, ver, "matching host package.json name and bin entry (static)")
    return result


@dataclass
class Check:
    status: str
    subject: str
    detail: str
    next_step: str | None = None


def short(value: str, limit: int = 110) -> str:
    """Untrusted declarations must not inject terminal commands/control characters."""
    esc = json.dumps(value, ensure_ascii=True)[1:-1]
    return esc[:limit] + ("..." if len(esc) > limit else "")


def audit(root: Path, observations: dict[str, Tool] | None = None, probe_node: bool = False) -> dict:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise DataIssue("project path is not a directory")
    checks: list[Check] = []
    observed: dict[str, Tool] = {}
    constraints: dict[str, list[tuple[str, list[Band]]]] = {}
    def put(s, key, d, hint=None):
        checks.append(Check(s, key, d, hint))
    def observe(t):
        if t in observed:
            return observed[t]
        obj = observations[t] if observations is not None else host_tool(t, root, probe_node)
        observed[t] = obj
        if obj.present is False:
            put("MISSING", t, obj.source, "Select the agreed host toolchain, then rerun the check.")
        elif obj.present is None:
            put("UNKNOWN", t, obj.source, "Provide a trusted environment snapshot or fix PATH and rerun.")
        else:
            detail = f"{short(obj.version) if obj.version else 'executable found'} ({obj.source})"
            put("OK", t, detail)
        return obj
    def require(t, field, spec):
        if not isinstance(spec, str):
            put("UNKNOWN", field, "expected a string declaration", "Review this field with the maintainer.")
            return
        try:
            bands = ranges(spec)
        except Unsupported as e:
            put("UNSUPPORTED", field, f"{short(spec)}: {e}", "Resolve or verify the requirement manually; do not treat it as a failure.")
            return
        constraints.setdefault(t, []).append((field, bands))
        obs = observe(t)
        if not obs.present or not obs.version:
            put("UNKNOWN", field, f"needs {short(spec)}; no observed version",
                "Supply a trusted version snapshot" + (" or rerun with --probe-node." if t == "node" else "."))
            return
        match = STABLE.fullmatch(obs.version)
        if not match:
            s = "UNSUPPORTED" if PRE.fullmatch(obs.version) else "UNKNOWN"
            put(s, field, f"needs {short(spec)}; cannot compare observed version {short(obs.version)}",
                "Verify the exact version and prerelease policy manually.")
            return
        v = tuple(int(i) for i in match.groups())
        if any(i > MAX_COMPONENT for i in v):
            put("UNSUPPORTED", field, "observed value exceeds the supported component bound", "Verify the version manually.")
            return
        yes = any(b.has(v) for b in bands)
        put("OK" if yes else "MISMATCH", field,
            f"{short(obs.version)} {'satisfies' if yes else 'does not satisfy'} {short(spec)}",
            None if yes else f"Select a {t} version satisfying this declaration, then rerun.")
    # Only declared root files are considered. No recursive project search.
    manifest_ok = False
    manifest_seen = True
    try:
        manifest = read_object(root / "package.json")
        manifest_ok = True
    except FileNotFoundError:
        manifest = {}
        manifest_seen = False
        put("UNKNOWN", "package.json", "no root manifest; package declarations not checked",
            "Point the doctor at the intended Node project directory.")
    except DataIssue as e:
        manifest = {}
        put("UNKNOWN", "package.json", str(e), "Review the root manifest and rerun.")
    pin_count = 0
    for filename in (".nvmrc", ".node-version"):
        try:
            content = text_file(root / filename, 4096)
        except FileNotFoundError:
            continue
        except DataIssue as e:
            put("UNKNOWN", filename, str(e), "Inspect the version file manually.")
            continue
        pin_count += 1
        try:
            pin = normalize_pin(content)
        except Unsupported as e:
            put("UNSUPPORTED", filename, f"{short(content.strip(), 64)}: {e}", "Ask for a numeric Node pin or verify the alias offline yourself.")
        else:
            require("node", filename, pin)
    lock_families: set[str] = set()
    lock_names: list[str] = []
    uncertain_lock = False
    for filename, family in LOCKS.items():
        try:
            st = (root / filename).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            uncertain_lock = True
            put("UNKNOWN", filename, "lockfile entry could not be inspected", "Review its type and permissions.")
            continue
        if not stat.S_ISREG(st.st_mode):
            uncertain_lock = True
            put("UNKNOWN", filename, "nonregular or symlink lockfile; not used as evidence", "Review the intended root lockfile manually.")
            continue
        lock_families.add(family)
        lock_names.append(filename)
    if manifest_seen or pin_count or lock_names:
        observe("node")
    engines = manifest.get("engines", {})
    if not isinstance(engines, dict):
        put("UNKNOWN", "engines", "expected an object", "Review package.json engines.")
    else:
        if "node" in engines:
            observe("node")
            require("node", "engines.node", engines["node"])
        others = set(engines) - set(TOOLS)
        if others:
            put("UNSUPPORTED", "engines", "other declared runtime/tool keys: " + ", ".join(short(k, 24) for k in sorted(others)[:5]),
                "Verify the additional engine declarations separately.")
    declared = None
    pm_seen = "packageManager" in manifest
    if pm_seen:
        value = manifest["packageManager"]
        if not isinstance(value, str):
            put("UNKNOWN", "packageManager", "expected name@exact-version", "Review the packageManager field.")
        else:
            first, sep, ver = value.partition("@")
            if first not in TOOLS[1:]:
                put("UNSUPPORTED", "packageManager", f"unrecognized manager: {short(first)}", "Verify this manager manually.")
            else:
                declared = first
                observe(first)
                if not sep or not STABLE.fullmatch(ver) or ver.startswith("v"):
                    put("UNSUPPORTED", "packageManager", f"{short(value)} is not a supported exact stable pin",
                        "Confirm the package-manager version; URLs, aliases and ranges are not interpreted here.")
                else:
                    require(first, "packageManager", ver)
                    if "+" in ver:
                        put("INFO", "packageManager metadata", "compared version precedence only; build/integrity suffix not authenticated",
                            "Verify package distribution integrity separately if required.")
    if lock_names:
        put("INFO", "root lockfiles", ", ".join(lock_names) + "; family by filename only")
    elif manifest_ok and not uncertain_lock:
        put("INFO", "root lockfiles", "none found; absence alone does not prove incompatibility")
    manager_conflict = len(lock_families) > 1 or bool(declared and lock_families - {declared})
    if manager_conflict:
        put("CONFLICT", "manager intent", ("packageManager selects " + declared + "; " if declared else "") +
            "root lockfile families: " + ", ".join(sorted(lock_families)),
            "Confirm the authoritative manager and root lockfile with the maintainer before using either.")
    elif lock_families and not pm_seen:
        pm = next(iter(lock_families))
        put("INFO", "manager intent", f"{pm} inferred from the root lockfile; its version is not pinned here")
        observe(pm)
    elif not pm_seen and not lock_families and manifest_ok:
        put("UNKNOWN", "manager intent", "no packageManager or recognized root lockfile; not assuming npm",
            "Confirm the intended package manager and its version with the maintainer.")
    active = declared if declared else (next(iter(lock_families)) if len(lock_families) == 1 and not pm_seen else None)
    if isinstance(engines, dict):
        for t in TOOLS[1:]:
            if t not in engines:
                continue
            if t == active:
                require(t, f"engines.{t}", engines[t])
            else:
                put("INFO", f"engines.{t}", f"conditional requirement for {t}; not selected by unambiguous manager intent",
                    f"If using {t}, verify its engine constraint separately.")
    if "npm-shrinkwrap.json" in lock_names and "package-lock.json" in lock_names:
        put("INFO", "npm lockfiles", "both npm filenames are present; a single manager family, not a cross-manager conflict",
            "Confirm which npm lockfile the project maintains.")
    if "bun.lock" in lock_names and "bun.lockb" in lock_names:
        put("INFO", "bun lockfiles", "both Bun filenames are present; same manager family",
            "Confirm which Bun lockfile the project maintains.")
    for t, entries in constraints.items():
        shared = [ANY]
        for _, bands in entries:
            shared = overlap(shared, bands)
        if not shared:
            fields = {key for key, _ in entries}
            for row in checks:
                if row.subject in fields and row.status == "MISMATCH":
                    row.next_step = None  # no local version can resolve incompatible project declarations
            put("CONFLICT", t + " declarations", "no stable version can satisfy: " + ", ".join(key for key, _ in entries),
                f"Reconcile the {t} declarations before changing your machine.")
    if manager_conflict:
        for row in checks:
            if row.status == "MISMATCH" and (row.subject == "packageManager" or row.subject in {f"engines.{t}" for t in TOOLS[1:]}):
                row.next_step = None  # settle the project's intended manager first
    statuses = {x.status for x in checks}
    code = 1 if statuses & BLOCK else 2 if statuses & REVIEW else 0
    return {
        "schema_version": 1, "result": ("pass", "blocked", "review")[code], "exit_code": code,
        "evidence_mode": "snapshot" if observations is not None else ("path+native-node" if probe_node else "static-path"),
        "checks": [asdict(x) for x in checks], "tools": {k: asdict(v) for k, v in observed.items()},
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", nargs="?", default=".", help="project root (no recursion)")
    p.add_argument("--json", action="store_true", help="versioned JSON report rather than text")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--snapshot", metavar="FILE", type=Path, help="use supplied observations instead of inspecting PATH")
    mode.add_argument("--probe-node", action="store_true",
                      help="opt in to invoking only the trusted native external node --version; no managers")
    p.add_argument("--version", action="version", version="Checkout Doctor " + VERSION)
    a = p.parse_args(argv)
    try:
        obs = snapshot(a.snapshot) if a.snapshot is not None else None
        report = audit(Path(a.root), obs, a.probe_node)
    except (OSError, RuntimeError, DataIssue) as e:
        msg = str(e) if isinstance(e, DataIssue) else "root or snapshot is missing, inaccessible, or invalid"
        report = {"schema_version": 1, "result":"review", "exit_code":2,
                  "evidence_mode":"input-error", "tools":{},
                  "checks":[asdict(Check("UNKNOWN", "input", msg, "Check the path and snapshot format, then rerun."))]}
    if a.json:
        print(json.dumps(report, indent=2, ensure_ascii=True))
    else:
        print(f"Checkout Doctor | {report['result'].upper()} | {report['evidence_mode']}")
        for row in report["checks"]:
            print(f"  {row['status']:11} {row['subject']}: {row['detail']}")
        ordered = sorted(report["checks"], key=lambda x: x["status"] != "CONFLICT")
        hints = list(dict.fromkeys(x["next_step"] for x in ordered if x["next_step"]))
        if hints:
            print("\nManual next steps:")
            for h in hints:
                print("  -", h)
        print("\nNo install, lockfile resolution or lifecycle scripts. Exit", report["exit_code"])
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())

