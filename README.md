# Checkout Doctor

[![CI](https://github.com/bagatigr/checkout-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/bagatigr/checkout-doctor/actions/workflows/ci.yml)

Find out whether a Node.js project agrees with itself before you change your Node version or run an install.

If `.nvmrc` says Node 18 and `.node-version` says Node 20, no version on your machine can satisfy both. Checkout Doctor reads those declarations, compares them with each other and with the tools you have, and tells you which side needs fixing. It installs nothing, uses no network and never runs code from the project.

[На русском](README.ru.md)

```text
$ checkout-doctor examples/red --snapshot examples/observed.json
Checkout Doctor | BLOCKED | snapshot
  OK          node: 22.4.1 (snapshot: caller-supplied version)
  MISMATCH    .nvmrc: 22.4.1 does not satisfy 18.20.4
  MISMATCH    .node-version: 22.4.1 does not satisfy 20
  OK          engines.node: 22.4.1 satisfies >=20 <23
  OK          pnpm: 9.5.0 (snapshot: caller-supplied version)
  MISMATCH    packageManager: 9.5.0 does not satisfy 9.6.0
  INFO        root lockfiles: yarn.lock; family by filename only
  CONFLICT    manager intent: packageManager selects pnpm; root lockfile families: yarn
  CONFLICT    node declarations: no stable version can satisfy: .nvmrc, .node-version, engines.node

Manual next steps:
  - Confirm the authoritative manager and root lockfile with the maintainer before using either.
  - Reconcile the node declarations before changing your machine.
```

## Install

It is one Python file with no dependencies. You need Python 3.11 or newer.

Install the `checkout-doctor` command:

```sh
pipx install git+https://github.com/bagatigr/checkout-doctor
```

or download `checkout_doctor.py` and run it directly:

```sh
python3 -I -B checkout_doctor.py /path/to/project
```

Keep the file outside the project you are checking. `-I` stops Python from loading modules out of the current folder.

## Use

```sh
# Look at the project and at PATH. Starts no processes.
checkout-doctor /path/to/project

# Also run your own `node --version`, so Node ranges can be checked.
checkout-doctor /path/to/project --probe-node

# Compare with versions you supply, for example those of a CI image.
checkout-doctor /path/to/project --snapshot environment.json
```

Without `--probe-node` the Node version usually stays unknown, because the doctor will not start a program unless you ask. A snapshot is a small JSON file: a string is a version, `null` means the tool is absent, and a missing key means you don't know.

```json
{"node": "22.4.1", "npm": "10.8.2", "pnpm": null}
```

Add `--json` for machine-readable output.

## What it compares

| Source | What is read |
| --- | --- |
| `.nvmrc`, `.node-version` | One numeric version such as `20`, `20.11` or `v20.11.1` |
| `package.json` | `engines` and `packageManager` |
| Lockfiles | File names only, to tell npm, pnpm, Yarn and Bun apart |
| `PATH` | Which tools exist, and package manager versions when their own metadata shows them |

## Results

| Status | Meaning |
| --- | --- |
| `MISMATCH` | Your version is known and outside the required range |
| `MISSING` | The tool was not found |
| `CONFLICT` | The project contradicts itself, so changing your machine will not help |
| `UNSUPPORTED` | The doctor does not interpret this syntax, for example `lts/*` |
| `UNKNOWN` | There is not enough evidence to decide |

| Exit code | Meaning |
| --- | --- |
| `0` | Every requirement it could check passed |
| `1` | At least one mismatch, missing tool or conflict |
| `2` | Nothing proven wrong, but something needs a human, or the arguments were invalid |

## Limits

- It checks one folder. Run it separately for each workspace.
- It does not read lockfile contents, resolve dependencies or verify integrity hashes, so exit code `0` does not promise that the project builds.
- Prerelease versions and aliases are reported as `UNSUPPORTED`, not guessed.
- Looking at `PATH` works on macOS and Linux. On Windows, use `--snapshot`.

[The reference](docs/reference.md) covers range syntax, how `--probe-node` stays out of the project, and the JSON format.

## License

[Boost Software License 1.0](LICENSE), an OSI-approved permissive license. It is not the Business Source License, which is sometimes shortened to the same letters.
