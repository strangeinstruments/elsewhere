# Omarchy plugin registry submission — prepared, not submitted

Prepared 2026-12-12 for v0.1.0. **No submission has been made.** To submit,
follow the current upstream registry process (confirm the receiving repo /
form at submission time — Omarchy plugin distribution details change).

## Submission metadata

- **Plugin id:** `strangeinstruments.elsewhere`
- **Display name:** Elsewhere
- **Version:** 0.1.0
- **Author:** Strange Instruments
- **Category:** Tools
- **Kinds:** bar-widget (keyboard panel popup)
- **Description:** Branch and experiment with desktop configuration
  (fork → validate → diff → selective apply → discard) in bubblewrap
  overlay environments, driven by the `elsewhere` CLI.
- **Runtime dependency:** the `elsewhere` CLI on PATH (Python ≥3.10,
  bubblewrap ≥0.11). The panel degrades to a clear CLI error if absent;
  it never duplicates CLI logic.
- **Source:** `plugin/strangeinstruments.elsewhere/` in this repository
  (`manifest.json`, `BarWidget.qml`, `Panel.qml`, `i18n/en.json`).
- **Validation:** `omarchy plugin validate` passes (rc=0); widget
  rendered with `omarchy agent look plugin` (screenshot:
  `docs/assets/bar-widget.png`).
- **Safety notes for reviewers:**
  - All CLI output is rendered `textFormat: PlainText`, size-bounded.
  - Commands are argv arrays via `Quickshell.Io.Process`; the only shell
    strings are two fixed launcher forms interpolating a regex-validated
    environment name.
  - Apply and discard require an explicit second-step confirmation in
    the panel; the CLI itself backs up and conflict-checks.
  - No network access in the plugin. No timers except on demand.

## Manual install (pre-registry, for testers)

```sh
pip install --user .            # or: sudo pacman -U elsewhere-*.pkg.tar.zst
cp -r plugin/strangeinstruments.elsewhere ~/.config/omarchy/plugins/
omarchy plugin validate ~/.config/omarchy/plugins/strangeinstruments.elsewhere
omarchy bar put strangeinstruments.elsewhere --section right
```

Removal: remove the bar entry, then
`rm -rf ~/.config/omarchy/plugins/strangeinstruments.elsewhere`, then uninstall
the CLI (see README) and optionally `rm -rf ~/.local/share/elsewhere`.
