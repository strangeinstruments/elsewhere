# Elsewhere v0.1.0 — Another version of here

Branch and experiment with your Linux desktop configuration **before**
applying changes to your actual environment.

```sh
elsewhere fork niri-test ~/.config/niri   # experiment in an overlay view
elsewhere validate niri-test              # broken configs fail here, safely
elsewhere diff niri-test                  # see exactly what would change
elsewhere apply niri-test --only niri/personal.kdl
elsewhere discard niri-test               # …or throw it all away
```

## Highlights

- Named experimental environments over selected config directories:
  stable copied snapshot (overlay lower) + persistent writable upper,
  mounted by bubblewrap's kernel OverlayFS at the live paths — editors
  and compositors that hardcode `~/.config/...` see the experiment,
  live files stay byte-identical.
- Full loop: `fork → run → validate → diff → apply → discard`, plus
  `list`, `show`, and `restore` (interrupted-apply recovery journal).
- Validation in-view for Niri (`niri validate`) and Hyprland
  (`Hyprland --verify-config`, Lua config on Hyprland ≥0.57).
- Selective apply with per-path conflict detection, timestamped
  backups, atomic writes, full rollback on any failure. Files that
  cannot be reliably fingerprinted (>1 GiB) fail closed.
- Optional Omarchy Quickshell panel (`plugin/strangeinstruments.elsewhere`):
  bar widget + keyboard panel over the same CLI. The CLI works fully
  without it.
- Hardened by independent adversarial reviews (48 tests). Nested Niri
  preview demonstrated on disposable fixtures: broken configs are
  caught by in-view validation and never disturb the host desktop.

Screenshots: bar widget and panel renders are in the repository under
`docs/assets/`. Demo storyboard: `docs/demo-storyboard.md`.

## Install

```sh
python3 -m pip install --user .
# Arch: PKGBUILD in the repo root (AUR submission prepared)
```

## Requirements

bubblewrap ≥ 0.11, Python ≥ 3.10, no other dependencies. Tested on
Omarchy 4.6.1 / Arch, Niri (current), Hyprland 0.57.2.

## Known limitations

- Accident-prevention tool, **not a security boundary**.
- Selected paths only; directories only; trees over 1 GiB refused.
- Validation is parse-level; runtime behaviour needs the nested preview
  (tested for Niri; Hyprland validation in-view only).
- Snapshots/backups retain forked contents (including any credentials)
  until discard; diffs print contents.
- Concurrent external writes during apply: see README.

Full release notes: `CHANGELOG.md` in the repository.

— Strange Instruments · Tools for possible worlds.
