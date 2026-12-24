# Reference

## Version ranges

Supported in `engines` and, for exact versions, in `packageManager`:

- full stable versions, with optional build metadata: `20.11.1`, `9.5.0+sha224.abc`
- prefixes and wildcards: `20`, `20.x`, `20.11.*`, `*`
- comparators: `=`, `<`, `<=`, `>`, `>=`, `^`, `~`
- several comparators joined by spaces: `>=20 <23`
- alternatives: `18 || >=20.5`
- hyphen ranges: `18 - 20.4`

If one alternative in a range is not recognized, the whole range is `UNSUPPORTED`. Prerelease ranges, URLs and aliases such as `lts/*` are always `UNSUPPORTED`. An empty range is too; write `*` to accept any stable version.

A version file must contain exactly one numeric version. `#` comments are allowed.

## Package managers

`packageManager` decides which manager the project uses. If it is absent and all root lockfiles belong to one family, that family is used, but its version stays open. With neither, the manager is `UNKNOWN`; npm is not assumed.

An `engines` entry for a manager the project does not use is reported as `INFO`. The hash after `+` in `packageManager` is not verified.

Recognized lockfiles: `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, `bun.lockb`.

## Finding tools on PATH

The first executable with the right name counts, as in a shell. The doctor ignores it, and does not go on to a later one, if it:

- sits in the project, or is a link into the project or out of it
- comes from a relative `PATH` entry

Folders are compared by file identity, so a different spelling of the same folder (letter case on macOS, or a symlink) makes no difference.

A package manager's version is read from its own `package.json`, and only when the `bin` entry there points to the executable that was found. Corepack and version-manager shims do not reveal a version.

## `--probe-node`

This is the only mode that starts a program. It runs the `node` found above with these limits:

- the file must be a native binary, not a script
- the only argument is `--version`
- the working directory is `/`, and no variables from your environment are passed
- it is stopped after three seconds

It trusts the Node you installed. It is not a sandbox for a hostile binary.

## Files it reads

Version files up to 4 KiB, and `package.json` and snapshots up to 2 MiB. They must be regular UTF-8 files; symlinks and special files are reported as `UNKNOWN`. A JSON file with duplicate keys is rejected.

## JSON output

`--json` prints:

| Field | Value |
| --- | --- |
| `schema_version` | `1` |
| `result` | `pass`, `blocked` or `review` |
| `exit_code` | `0`, `1` or `2` |
| `evidence_mode` | `static-path`, `path+native-node`, `snapshot` or `input-error` |
| `checks` | A list of `status`, `subject`, `detail` and `next_step` |
| `tools` | For each tool looked up: `present`, `version` and `source` |

Invalid command-line arguments print a usage message to stderr instead.
