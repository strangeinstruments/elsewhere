# Publishing Elsewhere v0.1.0 — exact commands for the maintainer

Prepared 2026-12-13. **None of these commands have been executed.** Run
them yourself from this repository directory, in order. Prerequisites:
GitHub account `brack6` (org admin of `strangeinstruments`), GitHub CLI
authenticated.

## 0. Authenticate and verify (interactive, yours only)

```sh
gh auth login                      # browser/device flow as brack6
gh api user --jq .login            # expect: brack6
gh api orgs/strangeinstruments/memberships/brack6 --jq '{state, role}'
# expect state=active; role=admin (org owner) or member with repo-create rights
```

## 1. Create the public repository and push

```sh
cd ~/projects/elsewhere            # this repo (adjust to your clone path)
gh repo create strangeinstruments/elsewhere \
  --public \
  --source=. \
  --remote=origin \
  --push \
  --description "Branch and experiment with your Linux desktop configuration before applying changes — bubblewrap overlay environments for Niri/Hyprland configs"
git push origin v0.1.0
gh repo edit strangeinstruments/elsewhere \
  --add-topic omarchy,niri,hyprland,wayland,bubblewrap,overlayfs,desktop-configuration,dotfiles,linux,quickshell
```

## 2. Publish the release

```sh
gh release create v0.1.0 \
  --title "v0.1.0 — Another version of here" \
  --notes-file docs/release-notes-v0.1.0.md
```

## 3. Verify

```sh
gh repo view strangeinstruments/elsewhere
gh release view v0.1.0
git ls-remote origin
# in a scratch dir: clone, run the test suite, install per README
git clone https://github.com/strangeinstruments/elsewhere /tmp/elsewhere-check
cd /tmp/elsewhere-check && python3 -m unittest discover -s tests
```

## 4. Optional follow-ups after the release exists

```sh
# AUR: fill the real checksum into PKGBUILD, commit, push; then AUR submit
curl -L https://github.com/strangeinstruments/elsewhere/archive/refs/tags/v0.1.0.tar.gz -o elsewhere-0.1.0.tar.gz
sha256sum elsewhere-0.1.0.tar.gz   # paste into PKGBUILD sha256sums, commit + push
# PyPI name `elsewhere` is free (checked 2026-12-13):
python3 -m build && python3 -m twine upload dist/*
```

Registry submission metadata: `docs/registry-submission.md`.
Launch post draft: `docs/launch-post.md`.
