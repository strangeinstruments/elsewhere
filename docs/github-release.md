# GitHub release preparation — v0.1.0 (not yet published)

Prepared 2026-12-13. Nothing here has been created or uploaded; it needs
the account holder's actions (see checklist at the end).

## Repository

- **Owner/org:** `strangeinstruments` (confirmed 2026-12-13 via GitHub API:
  org id 368641832, created 2026-12-13, currently 0 public repos)
- **Organisation tagline:** Tools for possible worlds.
- **Repo name:** `elsewhere`
- **Description:** "Branch and experiment with your Linux desktop configuration before applying changes — bubblewrap overlay environments for Niri/Hyprland configs"
- **Homepage:** *(leave empty, or point at the Omarchy manual/discussion once listed)*
- **Topics:** `omarchy`, `niri`, `hyprland`, `wayland`, `bubblewrap`,
  `overlayfs`, `desktop-configuration`, `dotfiles`, `linux`, `quickshell`

## Release v0.1.0

- **Tag:** `v0.1.0` (local tag exists, points at the final gate commit)
- **Title:** `v0.1.0 — Another version of here`
- **Body:** the `CHANGELOG.md` v0.1.0 section verbatim, plus:
  - Screenshots: `docs/assets/bar-widget.png`, `docs/assets/panel-open.png`
  - Demo: `docs/demo-storyboard.md` (30-second storyboard)
  - Install: `python3 -m pip install --user .` or the Arch package
    (`PKGBUILD` in repo root; AUR name `elsewhere` checked free 2026-12-13)

## Assets checklist

- [x] Bar widget screenshot (rendered, real theme)
- [x] Panel screenshot (real, cropped from a live session on fixtures)
- [x] 30-second demo storyboard + terminal transcript
- [x] Nested-Niri evidence log (`docs/nested-niri-evidence.md`)
- [ ] Optional: screen recording of the storyboard (human, at a real session)

## Placeholders requiring the account holder

- [ ] Create public repo `strangeinstruments/elsewhere` under the confirmed
      org (holder account), push, create release
- [ ] PKGBUILD: maintainer email; replace `sha256sums=('SKIP')` with the
      real tarball hash after the GitHub release exists
- [ ] Donation links (Ko-fi / GitHub Sponsors) — intentionally unlinked in
      v0.1.0; add once accounts exist
- [ ] AUR submission (name `elsewhere` is free; PyPI name also free)
- [ ] Omarchy plugin registry submission (`docs/registry-submission.md`)
- [x] Git history author identity: rewritten to the public org identity
      `Strange Instruments <368641832+strangeinstruments@users.noreply.github.com>`
      (org id from the GitHub API) before first push; no personal
      name/email remains in history. Trees unchanged by the rewrite.
- [x] Research notes extracted to private storage before publication
      (`benchmarks/`, NeuDecide benchmark, research backlog, release-gate
      and live-test records live in the holder's private archive, not in
      this repo).
