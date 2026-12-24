# Changelog

## 1.0.0 (unreleased)

First public version.

- Compares `.nvmrc`, `.node-version`, `engines`, `packageManager` and root lockfile names with each other and with the tools on this machine.
- Three evidence modes: static `PATH` inspection, opt-in `--probe-node`, and `--snapshot`.
- Recognizes files inside the project by file identity. An earlier private build compared path text, so on a case-insensitive macOS volume `--probe-node` could run a `node` binary from the project when `PATH` spelled its folder with different letter case.
