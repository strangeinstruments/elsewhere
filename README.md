# Elsewhere

**Elsewhere — another version of here.**

*A Strange Instruments project — Tools for possible worlds.*

Branch and experiment with your Linux desktop configuration *before*
applying changes to your actual environment.

```sh
elsewhere fork niri-test ~/.config/niri   # experiment in an overlay view
elsewhere validate niri-test              # broken configs fail here, safely
elsewhere diff niri-test                  # see exactly what would change
elsewhere apply niri-test --only niri/personal.kdl   # apply selectively…
elsewhere discard niri-test               # …or throw it all away
```

Editors and compositors that hardcode `~/.config/...` see your experiment
at the real paths; the live files are never touched until you apply.
No daemon, no root, no new isolation engine — just bubblewrap's kernel
OverlayFS over a stable snapshot of the tree you forked.

![Elsewhere bar widget](docs/assets/bar-widget.png)

The optional Omarchy panel, live against a disposable fixture environment:

![Elsewhere panel](docs/assets/panel-open.png)

Elsewhere is an **accident-prevention tool, not a security boundary**. It
protects your live configuration from your experiments; it is not a
sandbox for hostile code.

## Install

Requirements: Python ≥ 3.10 and `bubblewrap` ≥ 0.11 (`bwrap --overlay`).
Optional validators: `niri` and/or `Hyprland` on PATH.

### pip (any distro)

```sh
python3 -m pip install --user .
elsewhere --help
```

### Arch / Omarchy

```sh
makepkg -si        # uses the PKGBUILD in this repo (AUR submission prepared, not yet published)
```

### Remove

```sh
python3 -m pip uninstall elsewhere   # or: sudo pacman -R elsewhere
rm -rf ~/.local/share/elsewhere      # environments + apply backups (copy out anything you need first)
```

Removal never touches the live configuration trees you forked.

## Omarchy panel (optional)

A Quickshell bar widget + keyboard panel ships in `plugin/` — list and
fork environments, validate, inspect diffs with per-file selection,
confirm apply/discard, open an in-view shell, preview in nested niri.
The CLI above is the sole backend; everything works without the panel.

```sh
cp -r plugin/strangeinstruments.elsewhere ~/.config/omarchy/plugins/
omarchy plugin validate ~/.config/omarchy/plugins/strangeinstruments.elsewhere
omarchy bar put strangeinstruments.elsewhere --section right
```

Remove the panel: remove the bar entry, then
`rm -rf ~/.config/omarchy/plugins/strangeinstruments.elsewhere`.

## Quick start

```sh
# 1. Fork the directories you want to experiment with (live tree read-only):
elsewhere fork niri-test ~/.config/niri ~/.config/hypr

# 2. Work in the experimental view:
elsewhere run niri-test                        # shell in-view
elsewhere run niri-test -- "$EDITOR" ~/.config/niri/personal.kdl

# 3. Validate compositor config inside the same view:
elsewhere validate niri-test

# 4. Preview a valid config in a nested compositor (your terminal):
elsewhere run niri-test --share-display -- niri

# 5. Review, then apply selectively (with backup) or discard:
elsewhere diff niri-test
elsewhere apply niri-test --dry-run
elsewhere apply niri-test --only niri/personal.kdl
elsewhere discard niri-test
```

If an apply is ever interrupted, the environment is journal-blocked until
you recover explicitly:

```sh
elsewhere restore niri-test        # latest backup; or: elsewhere restore niri-test <stamp>
```

30-second demo storyboard: [docs/demo-storyboard.md](docs/demo-storyboard.md).
Nested-Niri demonstration evidence: [docs/nested-niri-evidence.md](docs/nested-niri-evidence.md).

## How it works

Each environment under `~/.local/share/elsewhere/<name>/` (override with
`ELSEWHERE_HOME`) holds, per forked directory:

- `lower/` — a **stable copied snapshot** of the live tree at fork time,
  fingerprinted per file. A live lower that changes mid-experiment would
  make diffs meaningless; the copy makes concurrent edits detectable
  conflicts instead.
- `upper/` — the persistent writable overlay layer (experiment writes,
  including deletions as OverlayFS whiteouts).
- `work/` — the overlay work directory.

`run` executes under bubblewrap with fresh pid/ipc/uts/user namespaces, a
whitelisted environment (no session bus, no `SSH_AUTH_SOCK`, private
`XDG_RUNTIME_DIR` — so no `niri msg`/`hyprctl` sockets), read-only root,
and each live path overlaid. `--share-display` additionally binds only
the single host Wayland socket for a nested compositor preview.

`apply` checks every touched path against the current live tree
(unchanged since fork = safe; changed = conflict, refused before any
write), backs up affected paths with timestamps, writes atomically, and
rolls everything back on any failure. Unrelated concurrent changes
elsewhere in the tree do not block applying your paths.

## Supported versions

Tested on Omarchy 4.6.1 / Arch (kernel 7.3.6, systemd 262) with
bubblewrap 0.13.1, Niri (current `niri validate`), and Hyprland 0.57.2
(`hyprland.lua` via `--verify-config`; older `hyprland.conf` setups are
detected as a fallback but not verified on current Hyprland). Nested
preview is demonstrated for Niri; nested Hyprland is planned.

## Limitations

- **Not a security boundary** — accident prevention only.
- **Selected paths only.** Absolute includes outside the forked tree
  (`/var/lib/omarchy-niri/...`, fonts, `/etc`) stay live and read-only.
- **Fork app directories, not all of `~/.config`** — app caches/sockets
  pollute the experiment diff.
- Directories only (no single-file forks); trees over 1 GiB are refused.
  Symlinks resolving outside the tree, FIFOs/sockets/devices, and
  hardlinked-file semantics (links become independent copies) are
  rejected or warned about at fork.
- Validation is parse-level. Runtime behaviour needs the nested preview.
- Snapshots and apply backups retain whatever was in the forked trees —
  including any credentials — until you discard the environment. Diffs
  print file contents (and warn about it), so treat shared logs/screens
  accordingly. Filenames matching `.elsewhere-tmp-<digits>` inside a
  forked tree are reserved for Elsewhere's atomic writes.
- External editors don't take Elsewhere's lock: a file created by another
  process inside a directory being deleted/replaced *during* an apply can
  still be lost in rollback edge cases. Apply when nothing else is writing
  to the tree (re-verification catches edits to tracked paths).
- Files over 1 GiB (hash-skipped): diff always reports them modified, and
  **apply fails closed** for any affected file that cannot be reliably
  fingerprinted (treated as a conflict, nothing written). Config trees
  that large are outside v0.1.0's scope.

## Development

```sh
python3 -m unittest discover -s tests -v    # 48 tests, disposable fixtures only
```

The suite never touches real configuration and covers the full
fork/run/validate/diff/apply/discard loop plus the regression set from
the independent adversarial review of v0.1.0. Release notes:
[CHANGELOG.md](CHANGELOG.md).

## Support

Elsewhere is a [Strange Instruments](https://github.com/strangeinstruments) project — the
umbrella name for a small collection of independent desktop utilities.
Strange Instruments is branding, not a runtime: Elsewhere is one self-contained
CLI (plus an optional panel) with no dependencies beyond bubblewrap.

Elsewhere is free and open source (MIT). If it saved your desktop once,
support links will appear here once they exist.

## Licence

MIT — see [LICENSE](LICENSE). bubblewrap is LGPL-2.1+ and is invoked as
a subprocess; no code is vendored.
