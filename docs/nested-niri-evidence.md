# Nested Niri demonstration — evidence (2026-12-12)

Run by the implementer with explicit user approval ("Niri only, subject to
the independent adversarial review"), on **disposable fixtures only**
(`/tmp/opencode/elsewhere-niri-demo/live/niri`), after the Phase-1 fixes
(commit `11c5d27`). Bounded with `systemd-run --user --scope`
(MemoryMax=512M, TasksMax=64, CPUQuota=100%) and `timeout`. The nested
process ran with `--share-display` (only the host Wayland display socket
bound; no session D-Bus, no host runtime directory, no compositor control
socket). All fixtures were removed afterwards.

## Results

| Check | Result |
|---|---|
| Host responsive before (`niri msg version`) | ✅ |
| Fork fixture `~`-equivalent dir | ✅ rc=0 |
| **Broken** experimental config (`{{{ broken kdl` in upper) | `elsewhere validate` → rc=1 in-view; nested niri stayed alive until the 10 s demo timeout (niri runs its fallback config on parse error — validation is the gate that catches this) |
| Host responsive after broken attempt | ✅ (`niri msg version` ok, process count unchanged: 3) |
| **Valid** alternative config | `elsewhere validate` → rc=0 ("config is valid", loaded from the overlay path) |
| Valid nested preview | Ran until the 15 s timeout terminated it (rc=124 = still running at deadline) |
| Host responsive after preview | ✅ process count back to 3 |
| Fixture live tree SHA-256 | identical before/after (`ec13647347cd906a…`) |
| Real `~/.config/niri` SHA-256 | identical before/after (`7843ec1a6b5eaffe…`) |
| Diff showed the experimental change | ✅ (one added comment line) |
| Discard + fixture removal | ✅, no leftover niri processes |

## Honest nuances

- Nested Niri does **not** exit on a broken config; it falls back to a
  default config. Elsewhere's protection is the in-view validate step
  (which caught it) plus the fact that nothing live was touched either way.
- Nested **Hyprland** was not run (deferred per approval). Hyprland
  support today is in-view `--verify-config` on `hyprland.lua`
  (Hyprland 0.57.2), covered by tests.
- The preview window appears on the host display because
  `--share-display` binds the single Wayland socket; the nested instance
  cannot reach the host session bus or `niri msg` socket (private
  runtime dir), which the test suite also asserts.
