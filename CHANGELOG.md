# Elsewhere — release notes

## v0.1.0 — 2026-12-12

First public release candidate. *Elsewhere — Another version of here.*

### Highlights

- **Experiment without touching the live config.** `elsewhere fork` creates
  a named environment over selected directories: a stable copied snapshot
  (overlay lower) plus a persistent writable upper layer, mounted with
  bubblewrap's kernel OverlayFS at the live paths. Editors and compositors
  that hardcode `~/.config/...` see the experiment; live files are
  byte-identical afterwards.
- **Full loop in one CLI:** `fork → run → validate → diff → apply → discard`,
  plus `list`, `show`, and `restore` (recovery from an interrupted apply).
- **Validation in-view** for Niri (`niri validate`) and Hyprland
  (`Hyprland --verify-config`, Lua config on Hyprland ≥0.57, legacy
  `hyprland.conf` fallback in detection).
- **Selective apply** with per-path conflict detection (concurrent live
  edits are conflicts, never silent overwrites), timestamped backups,
  atomic per-file writes, full rollback on any failure, and an
  interrupted-apply journal with a `restore` recovery command.
- **Hardened by independent adversarial reviews** (48 tests: 17 original
  acceptance + 31 regression/falsification), including symlink-chain escape rejection,
  file↔dir type changes, opaque-directory semantics, TOCTOU narrowing,
  and host-session isolation (no session bus, no compositor control
  sockets inside the sandbox).
- **Optional Omarchy Quickshell panel** (`plugin/strangeinstruments.elsewhere`):
  bar widget + keyboard panel driving the same CLI — list, fork, validate,
  diff with per-file selection, confirmed apply/discard, shell and nested
  preview launches. The CLI works fully without it.

### Nested compositor

Demonstrated with Niri on disposable fixtures: a broken experimental
config is caught by in-view validation and does not disturb the host
desktop; a valid alternative previews in a nested window and terminates
cleanly; live configuration hashes are identical before and after.
Nested Hyprland is deferred to a follow-up (validation covers Hyprland
today). See `docs/nested-niri-evidence.md`.

### Requirements / supported versions

- bubblewrap ≥ 0.11 (with `--overlay`; tested on 0.13.1)
- Python ≥ 3.10 (no third-party dependencies)
- Tested on Omarchy 4.6.1 / Arch, kernel 7.3.6, systemd 262
- Niri: current `niri validate` behaviour; Hyprland: 0.57.2
  (`hyprland.lua`). Older compositor versions are best-effort.

### Known limitations

- Accident-prevention tool, **not a security boundary** and not a daemon.
- Directories only (no single-file forks); trees over 1 GiB are refused.
- Fork the specific app directories, not all of `~/.config` (app state
  pollutes the experiment diff).
- Validation is parse-level; runtime behaviour needs the nested preview.
- Snapshots and apply backups retain whatever was in the forked trees
  (including any credentials) until the environment is discarded.
  Filenames matching `.elsewhere-tmp-<digits>` are reserved for atomic
  writes. Applying while another process writes to the same tree can
  lose that process's newest files in rollback edge cases. Files over
  1 GiB cannot be fingerprinted reliably: diff reports them modified
  and apply fails closed (conflict) for affected paths.

