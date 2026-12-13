#!/usr/bin/env python3
"""Elsewhere: experiment with desktop configuration without modifying the live tree.

Elsewhere forks one or more configuration directories into named experimental
environments. Each environment has a *stable copied snapshot* of the live tree
(its overlay lower), a persistent writable upper layer, and an overlay work
directory. Commands run under bubblewrap with those directories overlaid at
their live paths, so processes that hardcode ``~/.config/...`` see the
experimental view while the live configuration is untouched.

This is an accident-prevention tool, not an adversarial security boundary.
"""
from __future__ import annotations

import argparse
import difflib
import fcntl
import getpass
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = 1
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Symlinks resolving into these read-only system areas are tolerated at fork
# time (writes through them fail inside the sandbox, where they are ro-bound).
# Symlinks resolving anywhere else outside the tree are rejected.
RO_SYSTEM_ROOTS = ("/usr", "/etc")
MAX_SNAPSHOT_BYTES = 1024 * 1024 * 1024
TEXT_DIFF_LIMIT = 1024 * 1024
BIN = Path(__file__).resolve()


class ElsewhereError(Exception):
    pass


# --------------------------------------------------------------------------
# Store layout helpers
# --------------------------------------------------------------------------

def store_root() -> Path:
    override = os.environ.get("ELSEWHERE_HOME")
    if override:
        p = Path(override)
        if not p.is_absolute():
            raise ElsewhereError("ELSEWHERE_HOME must be an absolute path")
        return p
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "elsewhere"


def env_dir(name: str) -> Path:
    if not NAME_RE.match(name or ""):
        raise ElsewhereError(f"invalid environment name: {name!r} "
                             "(1-64 chars: letters, digits, '.', '_', '-')")
    root = store_root()
    d = (root / name).resolve()
    if d.parent != root.resolve() or d == root.resolve():
        raise ElsewhereError("environment path escapes the Elsewhere store")
    return d


def load_manifest(name: str) -> tuple[Path, dict]:
    d = env_dir(name)
    mf = d / "manifest.json"
    if not mf.is_file():
        raise ElsewhereError(f"no such Elsewhere environment: {name!r} "
                             "(see 'elsewhere list')")
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ElsewhereError(f"cannot read manifest for {name!r}: {e}")
    if data.get("schema") != SCHEMA:
        raise ElsewhereError(f"unsupported manifest schema in {name!r}")
    # Defence in depth against a tampered manifest: source subpaths must be
    # relative and contained in the environment directory.
    root_real = os.path.realpath(d)
    for s in data.get("sources", []):
        for key in ("lower", "upper", "work"):
            rel = s.get(key, "")
            # Lexical containment (no symlink following of the final
            # path): absolute/`..` manifest paths are rejected here.
            joined = os.path.normpath(os.path.join(root_real, rel)) \
                if rel and not os.path.isabs(rel) else None
            if joined is None or not _under(joined, (root_real,)):
                raise ElsewhereError(
                    f"manifest for {name!r} has unsafe source path {key}={rel!r}")
            # Intermediate symlink components under the env dir are also
            # rejected: lexical containment alone would let a planted
            # `sources -> /victim` symlink redirect overlay work dirs.
            cur = d
            for part in rel.split("/"):
                cur = cur / part
                if os.path.islink(cur):
                    raise ElsewhereError(
                        f"manifest for {name!r} has symlinked store path "
                        f"{key}={rel!r}; refusing to follow it")
    return d, data


def verify_dest_roots(manifest: dict) -> None:
    """Refuse if a live destination root was swapped (ancestor symlink to a
    byte-identical tree, bind alias, …) since fork. Forks from v0.1.0
    record (st_dev, st_ino); older manifests skip the check."""
    for s in manifest.get("sources", []):
        ino = s.get("live_ino")
        if not ino:
            continue
        live = s["live_path"]
        try:
            st = os.lstat(live)
        except FileNotFoundError:
            raise ElsewhereError(f"live destination no longer exists: {live}")
        if [st.st_dev, st.st_ino] != list(ino):
            raise ElsewhereError(
                f"live destination identity changed since fork: {live} "
                "(ancestor swapped?); refusing to operate on a different tree")


def save_manifest(d: Path, data: dict) -> None:
    tmp = d / "manifest.json.tmp"
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, d / "manifest.json")


@contextmanager
def env_lock(d: Path):
    d.mkdir(parents=True, exist_ok=True)
    for p in (d, d.parent):
        try:
            os.chmod(p, 0o700)  # explicit: mkdir modes are umask-masked
        except OSError:
            pass
    fd = os.open(d / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ElsewhereError(
                "this environment is in use by another Elsewhere process")
        yield
    finally:
        os.close(fd)


# --------------------------------------------------------------------------
# Tree scanning / fingerprints
# --------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _under(path: str, roots) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def _classify_symlink(root_real: str, full: Path) -> str:
    """Return 'internal' or 'system-ro'; raise on escapes/dangling-external."""
    resolved = os.path.realpath(full)
    if _under(resolved, (root_real,)):
        return "internal"
    if _under(resolved, RO_SYSTEM_ROOTS):
        return "system-ro"
    raise ElsewhereError(
        f"symlink escape rejected: {full} -> {resolved} "
        "(resolves outside the selected tree and read-only system areas)")


def scan_tree(root: Path, *, strict: bool = True, upper: bool = False) -> dict:
    """Map relpath -> entry {type, mode, [sha256|target]} for a tree.

    strict=True rejects unsupported file types and escaping symlinks.
    strict=False (live conflict checks) records everything leniently.
    upper=True additionally understands OverlayFS whiteouts/opaque dirs and
    returns the *merged view* (lower entries are merged by the caller via
    merge_upper(); here whiteout markers are returned as pseudo-entries).
    """
    root = Path(root)
    root_real = os.path.realpath(root)
    entries: dict[str, dict] = {}
    problems: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        for name in dirnames + filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            try:
                st = os.lstat(full)
            except FileNotFoundError:
                continue  # vanished mid-scan (e.g. diff during a live run)
            mode = stat.S_IMODE(st.st_mode)
            if stat.S_ISLNK(st.st_mode):
                try:
                    target = os.readlink(full)
                except FileNotFoundError:
                    continue
                if strict and not upper:
                    try:
                        _classify_symlink(root_real, full)
                    except ElsewhereError as e:
                        problems.append(str(e))
                        continue
                entries[rel] = {"type": "symlink", "mode": mode, "target": target}
            elif stat.S_ISDIR(st.st_mode):
                e = {"type": "dir", "mode": mode}
                if upper and _is_opaque(full):
                    e["opaque"] = True
                entries[rel] = e
            elif stat.S_ISREG(st.st_mode):
                try:
                    digest = _sha256(full) if _looks_hashable(st) else None
                except FileNotFoundError:
                    continue
                entries[rel] = {"type": "file", "mode": mode,
                                "sha256": digest, "size": st.st_size}
            elif stat.S_ISCHR(st.st_mode) and st.st_rdev == 0 and upper:
                entries[rel] = {"type": "whiteout", "mode": mode}
            elif upper:
                # Unsupported objects in the *upper* layer are recorded,
                # not fatal: one fifo dropped by an app must not brick
                # diff/apply for unrelated paths. Apply rejects them
                # per-entry before writing anything.
                entries[rel] = {"type": "other", "mode": mode}
            else:
                if strict:
                    problems.append(
                        f"unsupported file type at {full} "
                        f"(mode {oct(st.st_mode)}); only files, dirs and symlinks "
                        "can be forked")
                else:
                    entries[rel] = {"type": "other", "mode": mode}
    if problems:
        raise ElsewhereError("unsafe tree:\n  " + "\n  ".join(problems[:20]))
    return entries


def _is_opaque(dirpath: Path) -> bool:
    """True if an upper dir carries the overlayfs opaque xattr.

    Bubblewrap's kernel overlay marks recreated dirs opaque via
    ``user.overlay.opaque=y`` (not a ``.wh..wh..opq`` file); both spellings
    are honoured by merge_upper()."""
    try:
        names = os.listxattr(dirpath)
    except OSError:
        return False
    for key in ("user.overlay.opaque", "trusted.overlay.opaque"):
        if key in names:
            try:
                return os.getxattr(dirpath, key) == b"y"
            except OSError:
                return False
    return False


def _looks_hashable(st) -> bool:
    return st.st_size <= MAX_SNAPSHOT_BYTES


def fingerprint(root: Path) -> dict:
    """Lenient fingerprint used for live-tree conflict detection."""
    return scan_tree(root, strict=False)


def merge_upper(lower: dict, upper_entries: dict) -> tuple[dict, list[str]]:
    """Compute the merged view: lower entries overlaid with upper changes."""
    merged = dict(lower)
    problems: list[str] = []

    def _purge_under(d: str) -> None:
        prefix = "" if d == "." else d + "/"
        for k in [k for k in merged if k.startswith(prefix) and k != d]:
            del merged[k]

    # Opaque directories (.wh..wh..opq file, or user.overlay.opaque xattr
    # as set by bubblewrap's kernel overlay) hide all lower contents.
    for rel, e in list(upper_entries.items()):
        if Path(rel).name == ".wh..wh..opq":
            _purge_under(Path(rel).parent.as_posix())
        elif e.get("type") == "dir" and e.get("opaque"):
            _purge_under(rel)
    for rel in sorted(upper_entries):
        e = upper_entries[rel]
        name = Path(rel).name
        if name == ".wh..wh..opq":
            continue
        if e["type"] == "whiteout":
            # Character-device whiteout named after the deleted entry.
            for k in [k for k in merged if k == rel or k.startswith(rel + "/")]:
                del merged[k]
            continue
        if name.startswith(".wh.") and e["type"] == "file":
            target = (Path(rel).parent / name[4:]).as_posix()
            for k in [k for k in merged if k == target or k.startswith(target + "/")]:
                del merged[k]
            continue
        if e["type"] != "dir":
            # A non-dir replacing a lower dir hides the whole subtree
            # (rm -rf sub; echo x > sub). Purge it so the diff is honest.
            for k in [k for k in merged if k.startswith(rel + "/")]:
                del merged[k]
        merged[rel] = e
    return merged, problems


def _entries_equal(a, b, *, optimistic: bool = False) -> bool:
    """Fingerprint equality. Two regular-file entries whose hashes were
    skipped (>1 GiB) are never equal by default: diff stays conservative
    (a same-size byte-flip must not read as 'no change') and *conflict
    checks fail closed* — an affected file that cannot be reliably
    fingerprinted is treated as changed/conflicting, never applied.
    (optimistic=True exists only for callers that explicitly want
    size+mode equality; apply does not use it.)"""
    if a is None or b is None:
        return a is b
    if a == b:
        if a.get("type") == "file" and a.get("sha256") is None \
                and b.get("sha256") is None:
            return optimistic
        return True
    return False


def compute_changes(lower: dict, merged: dict) -> list[dict]:
    changes = []
    for rel in sorted(set(lower) | set(merged)):
        before, after = lower.get(rel), merged.get(rel)
        if before is None:
            changes.append({"rel": rel, "kind": "added", "after": after})
        elif after is None:
            changes.append({"rel": rel, "kind": "deleted", "before": before})
        elif not _entries_equal(before, after):
            changes.append({"rel": rel, "kind": "modified",
                            "before": before, "after": after})
    return changes


# --------------------------------------------------------------------------
# Fork
# --------------------------------------------------------------------------

def _entry_bytes(entries: dict) -> int:
    return sum(e.get("size", 0) for e in entries.values() if e["type"] == "file")


def validate_destination(path: Path, root: Path) -> Path:
    dest = Path(os.path.realpath(path))
    if not dest.is_absolute():
        raise ElsewhereError(f"destination must be absolute: {path}")
    if os.path.islink(path) or not os.path.lexists(dest):
        if os.path.islink(path):
            raise ElsewhereError(f"destination is a symlink, refusing: {path}")
        raise ElsewhereError(f"destination does not exist: {path}")
    if not dest.is_dir():
        raise ElsewhereError(f"destination is not a directory (files are not "
                             f"supported in Elsewhere v1): {path}")
    forbidden = {"/", "/usr", "/etc", "/home", str(Path.home()),
                 str(store_root().resolve())}
    if str(dest) in forbidden:
        raise ElsewhereError(f"refusing to fork system/home root: {dest}")
    store = store_root().resolve()
    if _under(str(dest), (str(store),)) or _under(str(store), (str(dest),)):
        raise ElsewhereError("destination and Elsewhere store must not overlap: "
                             f"{dest} vs {store}")
    return dest


def _tree_bytes_light(root: Path) -> tuple[int, int]:
    """(total bytes, hardlink count) without hashing — cheap size guard."""
    total = 0
    hardlinked = 0
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            try:
                st = os.lstat(Path(dirpath) / name)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
                if st.st_nlink > 1:
                    hardlinked += 1
    return total, hardlinked


def cmd_fork(args) -> int:
    name = args.name
    d = env_dir(name)
    dests: list[Path] = []
    seen_inodes: dict[tuple[int, int], Path] = {}
    for raw in args.paths:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = (Path.cwd() / p)
        dest = validate_destination(p, store_root())
        st = os.stat(dest)
        inode = (st.st_dev, st.st_ino)
        if inode in seen_inodes:
            raise ElsewhereError(
                f"duplicate destination (same inode): {dest} duplicates "
                f"{seen_inodes[inode]} (aliases/bind mounts count once)")
        seen_inodes[inode] = dest
        for other in dests:
            if _under(str(dest), (str(other),)) or _under(str(other), (str(dest),)):
                raise ElsewhereError(
                    f"destinations must not nest inside each other: {dest} / {other}")
        dests.append(dest)
    # Cheap size guard before the hashing scan rejects oversize trees.
    for dest in dests:
        total, hardlinked = _tree_bytes_light(dest)
        if total > MAX_SNAPSHOT_BYTES:
            raise ElsewhereError(
                f"{dest} is {total/1e6:.0f} MB; Elsewhere forks refuse trees "
                f"over {MAX_SNAPSHOT_BYTES/1e6:.0f} MB (select subdirectories)")
        if hardlinked:
            print(f"warning: {dest} contains {hardlinked} hardlinked file(s); "
                  "Elsewhere snapshots copy content, so hardlinks become "
                  "independent files in the experiment", file=sys.stderr)
    # Strict scan before copying anything, so a bad tree fails cleanly.
    for dest in dests:
        scan_tree(dest, strict=True)

    # Claim the name under the env lock; on any failure remove the partial
    # environment so the name is not bricked by an orphan directory.
    with env_lock(d):
        if (d / "manifest.json").exists():
            raise ElsewhereError(f"environment {name!r} already exists "
                                 "(discard it first, or pick another name)")
        try:
            sources = []
            for i, dest in enumerate(dests):
                lower = d / "sources" / str(i) / "lower"
                upper = d / "sources" / str(i) / "upper"
                work = d / "sources" / str(i) / "work"
                upper.mkdir(parents=True, mode=0o700)
                work.mkdir(parents=True, mode=0o700)
                for sub in (upper, work, upper.parent):
                    os.chmod(sub, 0o700)
                shutil.copytree(dest, lower, symlinks=True,
                                copy_function=shutil.copy2)
                # Re-scan the copy: this fingerprint is the
                # conflict-detection base. Re-check size post-copy too
                # (tree may have grown during the copy window).
                snap_entries = scan_tree(lower, strict=True)
                if _entry_bytes(snap_entries) > MAX_SNAPSHOT_BYTES:
                    raise ElsewhereError(
                        f"{dest} grew past {MAX_SNAPSHOT_BYTES/1e6:.0f} MB "
                        "during snapshotting; fork aborted")
                st = os.stat(dest)
                sources.append({
                    "id": i,
                    "live_path": str(dest),
                    "live_ino": [st.st_dev, st.st_ino],
                    "lower": f"sources/{i}/lower",
                    "upper": f"sources/{i}/upper",
                    "work": f"sources/{i}/work",
                    "fingerprint": snap_entries,
                })
            manifest = {"schema": SCHEMA, "name": name,
                        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "sources": sources}
            save_manifest(d, manifest)
        except BaseException as e:
            _rmtree_robust(d)
            if isinstance(e, ElsewhereError):
                raise
            if isinstance(e, (OSError, shutil.Error, RecursionError)):
                raise ElsewhereError(
                    f"fork failed, environment cleaned up: {e}")
            raise
    for s in sources:
        print(f"forked {s['live_path']} -> {name} (source {s['id']})")
    print("warning: the snapshot copies the full tree, including any "
          "credentials or tokens present; snapshots and apply backups keep "
          "them until you discard the environment.")
    print("Live trees were only read. Experiment with: "
          f"elsewhere run {name} -- <command>")
    return 0


# --------------------------------------------------------------------------
# Sandbox execution (bubblewrap)
# --------------------------------------------------------------------------

def _sane_env_value(name: str, default=None):
    v = os.environ.get(name, "")
    if re.fullmatch(r"[A-Za-z0-9_.+\-/:]{1,80}", v or "") \
            and not v.startswith("-") and ".." not in v.split("/"):
        return v
    return default


def _rmtree_robust(p: Path) -> None:
    """Remove a tree that may contain mode-000 dirs left by overlayfs
    (the kernel creates the overlay work/<work> dir with mode 000; the
    owner can chmod it back). Iterative post-order walk with an explicit
    stack (no recursion limit), chmodding each dir before scanning it."""
    if not os.path.lexists(p):
        return
    if not stat.S_ISDIR(os.lstat(p).st_mode):
        os.unlink(p)
        return
    stack: list[Path] = [Path(p)]
    order: list[Path] = []
    while stack:
        cur = stack.pop()
        try:
            os.chmod(cur, 0o700)
        except OSError:
            pass
        order.append(cur)
        with os.scandir(cur) as it:
            for entry in it:
                ep = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    stack.append(ep)
                else:
                    os.unlink(ep)
    for cur in reversed(order):
        os.rmdir(cur)


def _clear_dir(p: Path) -> None:
    """Clear a directory's contents. A symlinked target is unlinked and
    recreated, never traversed (a planted symlink must not redirect the
    deletion outside the store)."""
    if os.path.islink(p):
        os.unlink(p)
        p.mkdir(parents=True, mode=0o700)
        return
    if not p.exists():
        p.mkdir(parents=True, mode=0o700)
        return
    for child in list(p.iterdir()):
        if child.is_dir() and not child.is_symlink():
            _rmtree_robust(child)
        else:
            child.unlink()


def build_bwrap(name: str, manifest: dict, env_root: Path, command: list[str],
                *, share_display: bool, share_net: bool) -> list[str]:
    verify_dest_roots(manifest)
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise ElsewhereError("bubblewrap (bwrap) not found on PATH")
    a = [bwrap, "--die-with-parent", "--new-session",
         "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-user"]
    if not share_net:
        a.append("--unshare-net")
    a += ["--clearenv",
          "--proc", "/proc", "--dev", "/dev",
          "--ro-bind", "/usr", "/usr",
          "--symlink", "usr/lib", "/lib",
          "--symlink", "usr/lib64", "/lib64",
          "--symlink", "usr/bin", "/bin",
          "--size", "1048576", "--tmpfs", "/etc",
          "--ro-bind-try", "/etc/ssl", "/etc/ssl",
          "--ro-bind-try", "/etc/ca-certificates", "/etc/ca-certificates",
          "--ro-bind-try", "/etc/passwd", "/etc/passwd",
          "--ro-bind-try", "/etc/group", "/etc/group",
          "--ro-bind-try", "/etc/hosts", "/etc/hosts",
          "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf",
          "--ro-bind-try", "/etc/localtime", "/etc/localtime",
          "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
          "--size", "1073741824", "--tmpfs", "/tmp",
          "--hostname", "elsewhere"]
    # Private runtime dir: no host session bus, no compositor control sockets
    # (niri msg / hyprctl sockets live under the *host* XDG_RUNTIME_DIR and
    # are simply not bound here).
    runtime = "/tmp/elsewhere-runtime"
    display_name = None
    if share_display:
        host_rt = os.environ.get("XDG_RUNTIME_DIR", "")
        display_name = os.environ.get("WAYLAND_DISPLAY", "")
        if not host_rt or not display_name or "/" in display_name \
                or display_name in (".", "..") or display_name.startswith(".") \
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", display_name):
            raise ElsewhereError("--share-display needs XDG_RUNTIME_DIR and a "
                                 "plain WAYLAND_DISPLAY socket name on the host")
        sock = Path(host_rt) / display_name
        try:
            sock_mode = os.lstat(sock).st_mode
        except FileNotFoundError:
            raise ElsewhereError(f"host Wayland socket not found: {sock}")
        if not stat.S_ISSOCK(sock_mode):
            raise ElsewhereError(
                f"WAYLAND_DISPLAY path is not a socket, refusing to bind: {sock}")
        a += ["--dir", runtime, "--bind", str(sock), f"{runtime}/{display_name}"]
    else:
        a += ["--dir", runtime]
    # Overlay pairs, one per source, at their live paths.
    for s in manifest["sources"]:
        lower = env_root / s["lower"]
        upper = env_root / s["upper"]
        work = env_root / s["work"]
        _clear_dir(work)  # overlay workdirs must start empty; lock excludes peers
        a += ["--overlay-src", str(lower),
              "--overlay", str(upper), str(work), s["live_path"]]
    # Read-only root mount, like a normal host root. Overlay mounts above
    # stay writable, and /tmp is its own tmpfs. This matters in practice:
    # Hyprland --verify-config segfaults (139) in a writable bwrap root
    # when it creates and reopens /hyprland.log; verified locally.
    a += ["--remount-ro", "/"]
    try:
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USER", "user")
    env = {
        "HOME": str(Path.home()),
        "USER": user,
        "LOGNAME": user,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": _sane_env_value("LANG", "C.UTF-8"),
        "TERM": _sane_env_value("TERM", "xterm-256color"),
        "TMPDIR": "/tmp",
        "XDG_RUNTIME_DIR": runtime,
    }
    tz = _sane_env_value("TZ")
    if tz:
        env["TZ"] = tz
    lc = _sane_env_value("LC_ALL")
    if lc:
        env["LC_ALL"] = lc
    if display_name:
        env["WAYLAND_DISPLAY"] = display_name
    # Deliberately absent: DBUS_SESSION_BUS_ADDRESS, SSH_AUTH_SOCK, all other
    # inherited variables (bwrap --clearenv + explicit whitelist above).
    for k, v in env.items():
        a += ["--setenv", k, v]
    a += ["--", *command]
    return a


def run_in_env(name: str, command: list[str], *, share_display=False,
               share_net=False) -> int:
    d, manifest = load_manifest(name)
    if not command:
        command = [shutil.which("bash") or "/usr/bin/bash"]
    with env_lock(d):
        argv = build_bwrap(name, manifest, d, command,
                           share_display=share_display, share_net=share_net)
        try:
            return subprocess.run(argv).returncode
        except FileNotFoundError as e:
            raise ElsewhereError(f"failed to execute sandbox: {e}")


def cmd_run(args) -> int:
    command = list(args.command or [])
    if command and command[0] == "--":
        command = command[1:]
    return run_in_env(args.name, command, share_display=args.share_display,
                      share_net=args.share_net)


# --------------------------------------------------------------------------
# Validation (Niri / Hyprland) inside the overlay view
# --------------------------------------------------------------------------

def _detect_kind(dest: str, merged: dict) -> str | None:
    """Detect the compositor from the *merged* (experimental) view, so a
    config added/deleted in the upper layer counts. File presence beats
    directory-name hints."""
    if "config.kdl" in merged:
        return "niri"
    if "hyprland.lua" in merged or "hyprland.conf" in merged:
        return "hyprland"
    base = Path(dest).name.lower()
    if base == "niri" or base.endswith("-niri"):
        return "niri"
    if base == "hypr" or base == "hyprland" or base.endswith("-hypr"):
        return "hyprland"
    return None


def _hypr_config(dest: str, merged: dict) -> str:
    # Hyprland >=0.57 uses Lua config (hyprland.lua); older setups use
    # hyprland.conf. Prefer whichever the merged view actually contains.
    for name in ("hyprland.lua", "hyprland.conf"):
        if name in merged:
            return str(Path(dest) / name)
    return str(Path(dest) / "hyprland.lua")


def cmd_validate(args) -> int:
    d, manifest = load_manifest(args.name)
    plan: list[tuple[int, list[str]]] = []
    for s in manifest["sources"]:
        _lower, merged = _merged_for_source(d, s)
        detected = _detect_kind(s["live_path"], merged)
        kind = args.kind or detected
        if args.kind and detected and detected != args.kind:
            continue  # explicit --kind: only matching sources are validated
        if kind == "niri":
            cfg = str(Path(s["live_path"]) / "config.kdl")
            binary = shutil.which("niri")
            if not binary:
                raise ElsewhereError("niri validator not found on PATH")
            plan.append((s["id"], [binary, "validate", "-c", cfg]))
        elif kind == "hyprland":
            cfg = _hypr_config(s["live_path"], merged)
            binary = shutil.which("Hyprland") or shutil.which("hyprland")
            if not binary:
                raise ElsewhereError("Hyprland validator not found on PATH")
            plan.append((s["id"], [binary, "--verify-config", "-c", cfg]))
        else:
            print(f"source {s['id']} ({s['live_path']}): no validator detected, skipping")
    if not plan:
        raise ElsewhereError("no Niri/Hyprland configuration found in this "
                             "environment (use --kind niri|hyprland)")
    rc = 0
    with env_lock(d):
        for sid, argv in plan:
            print(f"--- source {sid}: {' '.join(argv)}")
            r = subprocess.run(
                build_bwrap(args.name, manifest, d, argv,
                            share_display=False, share_net=False))
            print(f"--- source {sid}: {'OK' if r.returncode == 0 else 'FAILED'}")
            if r.returncode != 0:
                rc = 1
    return rc


# --------------------------------------------------------------------------
# Diff
# --------------------------------------------------------------------------

def _merged_for_source(d: Path, s: dict) -> tuple[dict, dict]:
    lower_entries = s["fingerprint"]
    upper_entries = scan_tree(d / s["upper"], strict=True, upper=True)
    # Whiteout character devices demoted to strict errors elsewhere; here the
    # scanner already recorded them (upper=True). Other specials raise.
    merged, _ = merge_upper(lower_entries, upper_entries)
    return lower_entries, merged


def _is_text(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
    except OSError:
        return False
    if b"\x00" in chunk:
        return False
    try:
        chunk.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _source_changes(d: Path, s: dict) -> list[dict]:
    lower_entries, merged = _merged_for_source(d, s)
    return compute_changes(lower_entries, merged)


def format_diff(d: Path, manifest: dict, *, stat_only=False) -> str:
    lines: list[str] = []
    total = 0
    for s in manifest["sources"]:
        changes = _source_changes(d, s)
        if not changes:
            continue
        live = Path(s["live_path"])
        lines.append(f"# source {s['id']}: {live}")
        for ch in changes:
            total += 1
            rel = ch["rel"]
            if stat_only:
                lines.append(f"{ch['kind']:8} {rel}")
                continue
            if ch["kind"] == "deleted":
                lines.append(f"deleted:    {rel}")
                continue
            after = ch["after"]
            if after["type"] == "dir":
                lines.append(f"{ch['kind']:8} dir {rel}/")
                continue
            if after["type"] == "symlink":
                lines.append(f"{ch['kind']:11} symlink {rel} -> {after['target']}")
                continue
            if after["type"] != "file":
                lines.append(f"{ch['kind']:11} {rel} ({after['type']})")
                continue
            upper_path = d / s["upper"] / rel
            lower_path = d / s["lower"] / rel
            before = ch.get("before") or {}
            if after.get("size", 0) > TEXT_DIFF_LIMIT \
                    or before.get("size", 0) > TEXT_DIFF_LIMIT \
                    or not _is_text(upper_path):
                lines.append(f"{ch['kind']:11} binary {rel}")
                continue
            if ch["kind"] == "modified" and before.get("type") == "file" \
                    and before.get("sha256") == after.get("sha256") \
                    and before.get("mode") != after.get("mode"):
                lines.append(f"mode      {rel}: "
                             f"{oct(before['mode'])} -> {oct(after['mode'])}")
                continue
            before_lines = []
            if ch["kind"] == "modified" and lower_path.is_file() \
                    and not lower_path.is_symlink():
                before_lines = lower_path.read_text(
                    encoding="utf-8", errors="replace").splitlines(keepends=True)
            after_lines = upper_path.read_text(
                encoding="utf-8", errors="replace").splitlines(keepends=True)
            diff = difflib.unified_diff(
                before_lines, after_lines,
                fromfile=f"a/{rel}", tofile=f"b/{rel}")
            lines.extend(l.rstrip("\n") for l in diff)
    return ("\n".join(lines) + "\n") if lines else ""


def cmd_diff(args) -> int:
    d, manifest = load_manifest(args.name)
    out = format_diff(d, manifest, stat_only=args.stat)
    sys.stdout.write(out if out else "# no changes\n")
    if out and not args.stat:
        print("note: diff shows file contents and may include secrets "
              "from config files; treat shared logs accordingly",
              file=sys.stderr)
    changed = bool(out)
    return 1 if (args.exit_code and changed) else 0


# --------------------------------------------------------------------------
# Apply (selective, conflict-checked, backed up)
# --------------------------------------------------------------------------

def _only_filter(args_only, manifest) -> set[tuple[int | None, str]] | None:
    """Parse --only specs into (source_id|None, rel) pairs.

    ``<basename>/<rel>`` pins a source; ``<basename>`` alone selects the
    whole source (rel=""). A bare ``<rel>`` gets sid=None and is resolved
    against the concrete changes in cmd_apply (ambiguous across sources
    is an error, never a silent both)."""
    if not args_only:
        return None
    out: set[tuple[int | None, str]] = set()
    by_base: dict[str, list[dict]] = {}
    for s in manifest["sources"]:
        by_base.setdefault(Path(s["live_path"]).name, []).append(s)
    for spec in args_only:
        matched = False
        for base, srcs in by_base.items():
            if spec == base or spec.startswith(base + "/"):
                rel = spec[len(base):].lstrip("/").rstrip("/")
                if len(srcs) > 1 and rel:
                    present = [s["id"] for s in srcs
                               if rel in s["fingerprint"]
                               or any(k.startswith(rel + "/")
                                      for k in s["fingerprint"])]
                    if len(present) > 1:
                        raise ElsewhereError(
                            f"--only {spec!r} is ambiguous across sources "
                            f"{present} sharing basename {base!r}; "
                            "rename one destination or apply separately")
                for s in srcs:
                    out.add((s["id"], rel))
                matched = True
        if not matched:
            out.add((None, spec.rstrip("/")))
    return out


def _resolve_only(only, per_source_changes) -> set[tuple[int, str]] | None:
    """Resolve bare (None, rel) specs: exactly one source may match."""
    if only is None:
        return None
    out = set()
    for sid, rel in only:
        if sid is not None:
            out.add((sid, rel))
            continue
        hits = [i for i, changes in per_source_changes.items()
                if any(c["rel"] == rel or c["rel"].startswith(rel + "/")
                       for c in changes)]
        if len(hits) > 1:
            raise ElsewhereError(
                f"--only {rel!r} matches changes in multiple sources "
                f"{hits}; prefix it with a source basename")
        if hits:
            out.add((hits[0], rel))
        else:
            out.add((-1, rel))  # matches nothing anywhere; reported by caller
    return out


def _selected(changes, only, sid):
    if only is None:
        return [c for c in changes]
    return [c for c in changes
            if any(r == "" or c["rel"] == r or c["rel"].startswith(r + "/")
                   for (i, r) in only if i == sid)]


def _resolve_through_tree(merged: dict, parent_rel: str, target: str) -> str:
    """Resolve a symlink target through the merged tree, following
    intermediate symlink components exactly as the kernel would.
    Raises ElsewhereError if resolution ever leaves the tree."""
    if os.path.isabs(target):
        raise ElsewhereError("absolute symlink target")
    stack = parent_rel.split("/") if parent_rel and parent_rel != "." else []
    queue = target.split("/")
    hops = 0
    while queue:
        comp = queue.pop(0)
        if comp in ("", "."):
            continue
        if comp == "..":
            if not stack:
                raise ElsewhereError("symlink target escapes the tree")
            stack.pop()
            continue
        stack.append(comp)
        entry = merged.get("/".join(stack))
        if entry and entry.get("type") == "symlink":
            hops += 1
            if hops > 40:
                raise ElsewhereError("symlink loop in target resolution")
            inner = entry["target"]
            if os.path.isabs(inner):
                raise ElsewhereError(
                    "symlink target resolves through an absolute symlink")
            stack.pop()  # replace the link component with its target
            queue = inner.split("/") + queue
    return "/".join(stack)


def _check_upper_symlinks(merged: dict, changes) -> None:
    """New/modified symlinks must be relative and, resolved through the
    whole merged tree (chains included), stay inside it. Unsupported
    object types in the upper layer are also rejected here, per-entry."""
    for ch in changes:
        after = ch.get("after") or {}
        if ch["kind"] == "deleted":
            continue
        if after.get("type") not in ("file", "dir", "symlink"):
            raise ElsewhereError(
                f"refusing to apply {ch['rel']}: unsupported type "
                f"{after.get('type')!r} in the experimental layer "
                "(remove it from the experiment first)")
        if after.get("type") != "symlink":
            continue
        target = after["target"]
        parent = os.path.dirname(ch["rel"])
        try:
            _resolve_through_tree(merged, parent, target)
        except ElsewhereError:
            raise ElsewhereError(
                f"refusing to apply escaping symlink {ch['rel']} -> {target} "
                "(resolves outside the tree, chains included)")


def _entry_at(root: Path, rel: str) -> dict | None:
    """Lenient fingerprint of one live path (for touched-only conflicts)."""
    full = Path(root) / rel
    try:
        st = os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return None  # absent, or a parent component is not a directory
    mode = stat.S_IMODE(st.st_mode)
    if stat.S_ISLNK(st.st_mode):
        return {"type": "symlink", "mode": mode, "target": os.readlink(full)}
    if stat.S_ISDIR(st.st_mode):
        return {"type": "dir", "mode": mode}
    if stat.S_ISREG(st.st_mode):
        return {"type": "file", "mode": mode,
                "sha256": _sha256(full) if _looks_hashable(st) else None,
                "size": st.st_size}
    return {"type": "other", "mode": mode}


def _backup_live(d: Path, plan, stamp: str) -> Path:
    bdir = d / "backups" / stamp
    files_root = bdir / "files"
    # Create unconditionally: an add-only plan has no existed-paths, and
    # the manifest write below must not depend on the loop body.
    files_root.mkdir(parents=True, exist_ok=True)
    os.chmod(bdir, 0o700)
    os.chmod(files_root, 0o700)
    records = []
    try:
        for sid, s, ch in plan:
            rel = ch["rel"]
            live_path = Path(s["live_path"]) / rel
            rec = {"source": sid, "rel": rel, "existed": os.path.lexists(live_path)}
            if rec["existed"]:
                dest = files_root / str(sid) / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                st = os.lstat(live_path)
                if stat.S_ISLNK(st.st_mode):
                    if os.path.lexists(dest):
                        dest.unlink()  # already copied via an ancestor dir record
                    os.symlink(os.readlink(live_path), dest)
                    rec["type"] = "symlink"
                elif stat.S_ISDIR(st.st_mode):
                    # dirs_exist_ok: a parent dir record may already have
                    # copied this subtree (nested deleted/replaced dirs).
                    shutil.copytree(live_path, dest, symlinks=True,
                                    dirs_exist_ok=True)
                    rec["type"] = "dir"
                elif stat.S_ISREG(st.st_mode):
                    shutil.copy2(live_path, dest)
                    rec["type"] = "file"
                else:
                    raise ElsewhereError(
                        f"live path has unsupported type: {live_path}")
            records.append(rec)
    except ElsewhereError:
        _rmtree_robust(bdir)
        raise
    except (OSError, shutil.Error) as e:
        _rmtree_robust(bdir)  # no orphan backup dirs from failed backups
        raise ElsewhereError(f"backup failed before any writes: {e}")
    tmp = bdir / "backup-manifest.json.tmp"
    tmp.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, bdir / "backup-manifest.json")
    return bdir


def _restore_backup(d: Path, bdir: Path, manifest: dict) -> list[str]:
    """Restore recorded live paths from a backup. Returns failed rels.

    Two passes: first remove live objects whose *type* differs from the
    backed-up type at any recorded path (this defuses dir→file and
    dir→symlink flips, including externally flipped parents, before any
    child write can travel through a symlink), then restore deepest
    paths first so parent dir records overwrite children consistently."""
    mf = bdir / "backup-manifest.json"
    try:
        records = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ElsewhereError(f"backup manifest unreadable ({mf}): {e}")
    by_id = {s["id"]: s for s in manifest["sources"]}
    failures: list[str] = []
    record_rels = {(r.get("source"), r.get("rel")) for r in records}

    def _live(sid, rel):
        return Path(by_id[sid]["live_path"]) / rel

    def _ancestor_blocked(sid, rel) -> bool:
        """A parent component is a symlink/non-dir not covered by any
        backup record: touching anything below it would write through."""
        root = Path(by_id[sid]["live_path"])
        cur = root
        parts = rel.split("/")[:-1]
        for i, part in enumerate(parts):
            cur = cur / part
            crel = "/".join(parts[:i + 1])
            if os.path.islink(cur):
                if (sid, crel) in record_rels:
                    continue  # its own pass-1 record clears it (shallow first)
                return True
            if os.path.lexists(cur) and not cur.is_dir():
                if (sid, crel) in record_rels:
                    continue
                return True
        return False

    # Pass 1 (shallow first): clear type-mismatched live objects at
    # recorded paths so nothing below is written through a symlink/file.
    # Never clear *through* a blocked ancestor either.
    for rec in sorted(records, key=lambda r: r["rel"].count("/")):
        sid = rec.get("source")
        if sid not in by_id:
            raise ElsewhereError(f"backup refers to unknown source {rec!r}")
        live_path = _live(sid, rec["rel"])
        if not os.path.lexists(live_path):
            continue
        if _ancestor_blocked(sid, rec["rel"]):
            failures.append(rec["rel"])
            print(f"warning: rollback of {live_path} skipped: parent "
                  "chain is flipped and not covered by this backup",
                  file=sys.stderr)
            continue
        st = os.lstat(live_path)
        want_dir = rec.get("type") == "dir" and rec.get("existed")
        is_real_dir = stat.S_ISDIR(st.st_mode)  # lstat: symlink-to-dir is not S_ISDIR
        if rec.get("existed") and is_real_dir != want_dir:
            try:
                if is_real_dir:
                    _rmtree_robust(live_path)
                else:
                    live_path.unlink()
            except OSError as e:
                print(f"warning: rollback clear of {live_path} incomplete: {e}",
                      file=sys.stderr)
                failures.append(rec["rel"])

    def _ensure_parent(sid, rel) -> bool:
        """Make the parent chain real directories. Components flipped to
        a symlink/file are replaced only if a backup record covers that
        component; otherwise fail this record loudly."""
        root = Path(by_id[sid]["live_path"])
        cur = root
        parts = rel.split("/")[:-1]
        for i, part in enumerate(parts):
            cur = cur / part
            crel = "/".join(parts[:i + 1])
            if os.path.islink(cur):
                if (sid, crel) in record_rels:
                    cur.unlink()
                    cur.mkdir()
                else:
                    return False
            elif os.path.lexists(cur) and not cur.is_dir():
                if (sid, crel) in record_rels:
                    cur.unlink()
                    cur.mkdir()
                else:
                    return False
            elif not cur.exists():
                cur.mkdir()
        return True

    for rec in sorted(records, key=lambda r: r["rel"].count("/"),
                      reverse=True):
        sid = rec.get("source")
        live_path = _live(sid, rec["rel"])
        backed = bdir / "files" / str(sid) / rec["rel"]
        try:
            # Parent-chain check BEFORE touching live_path: unlink/rmtree
            # through a flipped symlink parent would destroy the victim.
            if (rec["existed"] or os.path.lexists(live_path)) \
                    and not _ensure_parent(sid, rec["rel"]):
                failures.append(rec["rel"])
                print(f"warning: rollback of {live_path} incomplete: "
                      "parent chain is not a real directory and is not "
                      "covered by this backup", file=sys.stderr)
                continue
            if live_path.is_dir() and not live_path.is_symlink():
                _rmtree_robust(live_path)
            elif os.path.lexists(live_path):
                live_path.unlink()
            if rec["existed"]:
                if rec.get("type") == "dir":
                    shutil.copytree(backed, live_path, symlinks=True)
                elif rec.get("type") == "symlink":
                    os.symlink(os.readlink(backed), live_path)
                else:
                    shutil.copy2(backed, live_path)
        except (OSError, shutil.Error) as e:
            failures.append(rec["rel"])
            print(f"warning: rollback of {live_path} incomplete: {e}",
                  file=sys.stderr)
    failures = list(dict.fromkeys(failures))  # dedupe, keep order
    # Sweep only our own temp files (exact pattern), never user files
    # that merely share the prefix.
    tmp_re = re.compile(r"^\.elsewhere-tmp-\d+$")
    for s in manifest["sources"]:
        root = Path(s["live_path"])
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if tmp_re.match(name):
                    try:
                        os.unlink(Path(dirpath) / name)
                    except OSError:
                        pass
    return failures


def _copy_in(src: Path, dst: Path, entry: dict, before_rmtree=None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Short fixed temp name: dst.name may be near NAME_MAX, and a failed
    # replace must never litter the live tree (finally-unlink below).
    tmp = dst.parent / f".elsewhere-tmp-{os.getpid()}"
    if os.path.lexists(tmp):
        tmp.unlink()
    try:
        if entry["type"] == "symlink":
            os.symlink(entry["target"], tmp)
        elif entry["type"] == "dir":
            tmp.mkdir()
            os.chmod(tmp, entry["mode"])
        else:
            shutil.copy2(src, tmp)
        if dst.is_dir() and not dst.is_symlink():
            # Re-check subtree *now* (after the copy): an external file
            # created during the copy window must abort, not be rmtree'd.
            if before_rmtree is not None:
                before_rmtree()
            _rmtree_robust(dst)  # dir -> file/symlink type change
        os.replace(tmp, dst)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _pending_journals(d: Path) -> list[Path]:
    bdir_root = d / "backups"
    if not bdir_root.is_dir():
        return []
    return sorted(p for p in bdir_root.glob("*/in-progress"))


def _cleanup_orphan_backups(d: Path) -> None:
    """Remove backup dirs that never reached a manifest (killed during
    backup, before any writes began — safe by construction)."""
    root = d / "backups"
    if not root.is_dir():
        return
    for child in root.iterdir():
        if child.is_dir() and not (child / "backup-manifest.json").exists() \
                and not (child / "in-progress").exists():
            _rmtree_robust(child)


def _is_committed(manifest: dict) -> bool:
    """True if live trees already match the manifest fingerprints exactly
    (e.g. killed after save_manifest but before journal unlink, or killed
    before any writes). Restore must then NOT roll back."""
    for s in manifest["sources"]:
        try:
            live_entries = scan_tree(Path(s["live_path"]), strict=True)
        except ElsewhereError:
            return False
        if live_entries != s["fingerprint"]:
            return False
    return True


def _unexpected_in_dir(live_root: Path, rel: str, source: dict,
                       plan_rels: set) -> list[str]:
    """Live entries under rel that are in neither the snapshot nor this
    apply's plan (i.e. created externally after backup)."""
    snap = source["fingerprint"]
    expected = {rel} | {r for r in snap if r.startswith(rel + "/")} \
        | {r for r in plan_rels if r.startswith(rel + "/")}
    live_sub = set()
    base = live_root / rel
    for dirpath, dirs, files in os.walk(base):
        for n in dirs + files:
            live_sub.add((Path(dirpath) / n)
                         .relative_to(live_root).as_posix())
    return sorted(live_sub - expected)


def _assert_real_parents(live_root: Path, rel: str) -> None:
    """Refuse to write/delete through a symlinked parent component
    inside the live tree (external flip or planned type change)."""
    cur = live_root
    for part in rel.split("/")[:-1]:
        cur = cur / part
        if os.path.islink(cur):
            raise ElsewhereError(
                f"parent component of {rel} is a symlink ({cur}); "
                "refusing to write through it")
        if os.path.lexists(cur) and not cur.is_dir():
            raise ElsewhereError(
                f"parent component of {rel} is not a directory ({cur})")


def cmd_apply(args) -> int:
    d, manifest = load_manifest(args.name)
    verify_dest_roots(manifest)
    only = _only_filter(args.only, manifest)
    # Everything below runs under the env lock: fingerprinting, backup,
    # writes and the manifest save are one critical section with respect
    # to other Elsewhere processes. (External editors do not take the
    # lock; per-path re-verification just before each write narrows the
    # remaining window, and the backup preserves whatever was read.)
    with env_lock(d):
        journals = _pending_journals(d)
        if journals and _is_committed(manifest):
            # Killed after the transaction committed (or before any
            # writes): the journal is stale, not a rollback request.
            for j in journals:
                j.unlink(missing_ok=True)
            print("note: previous apply had already committed; "
                  "stale journal cleared", file=sys.stderr)
            journals = []
        if journals and not args.dry_run:
            raise ElsewhereError(
                "an interrupted apply was detected "
                f"({journals[0].parent.name}); restore it first with: "
                f"elsewhere restore {args.name} {journals[0].parent.name}")
        _cleanup_orphan_backups(d)
        # ---- Build plan + preflight (no mutations yet) -------------------
        per_source: dict[int, list[dict]] = {}
        merged_by_id: dict[int, dict] = {}
        for s in manifest["sources"]:
            _lower, merged = _merged_for_source(d, s)
            merged_by_id[s["id"]] = merged
            per_source[s["id"]] = compute_changes(s["fingerprint"], merged)
        only = _resolve_only(only, per_source)
        if only is not None and any(sid == -1 for sid, _r in only):
            print("warning: an --only path matched no pending change",
                  file=sys.stderr)
        plan: list[tuple[int, dict, dict]] = []
        conflicts: list[str] = []
        for s in manifest["sources"]:
            changes = _selected(per_source[s["id"]], only, s["id"])
            if not changes:
                continue
            _check_upper_symlinks(merged_by_id[s["id"]], changes)
            snap = s["fingerprint"]
            live_root = Path(s["live_path"])
            for ch in changes:
                rel = ch["rel"]
                # Fail closed: a hash-skipped (>1 GiB) affected file is
                # never "equal" here, so apply refuses it as a conflict.
                if not _entries_equal(_entry_at(live_root, rel), snap.get(rel)):
                    conflicts.append(
                        f"source {s['id']} {rel}: live tree changed since "
                        "fork (concurrent modification is a conflict)")
                if ch["kind"] == "deleted" \
                        and (ch.get("before") or {}).get("type") == "dir":
                    # New live entries inside a pending-deleted dir are
                    # conflicts too, not silent casualties of the rmtree.
                    expected = {rel} | {r for r in snap
                                        if r.startswith(rel + "/")}
                    live_sub = set()
                    base = live_root / rel
                    if base.is_dir() and not base.is_symlink():
                        for dirpath, dirs, files in os.walk(base):
                            for n in dirs + files:
                                live_sub.add((Path(dirpath) / n)
                                             .relative_to(live_root).as_posix())
                    for extra in sorted(live_sub - expected):
                        conflicts.append(
                            f"source {s['id']} {extra}: new live file inside "
                            "a directory this experiment deletes")
                plan.append((s["id"], s, ch))
        if conflicts:
            for c in conflicts:
                print(f"conflict: {c}", file=sys.stderr)
            raise ElsewhereError("apply refused: resolve conflicts first "
                                 "(live tree changed under touched paths)")
        if not plan:
            print("nothing to apply")
            return 0
        print(f"apply plan ({len(plan)} change(s)):")
        for sid, s, ch in plan:
            print(f"  [{sid}] {ch['kind']:8} {ch['rel']}")
        if args.dry_run:
            print("dry-run: no changes made, no backup taken")
            return 0
        stamp = (time.strftime("%Y%m%dT%H%M%S")
                 + f"{time.time_ns() % 1_000_000:06d}-{os.getpid()}")
        bdir = _backup_live(d, plan, stamp)
        marker = bdir / "in-progress"
        marker.write_text("apply in progress; if this file remains, "
                          "run: elsewhere restore\n", encoding="utf-8")
        dir_modes: list[tuple[Path, int]] = []
        try:
            # Order: added dirs first; then deletions *under* a path this
            # apply replaces with a file/symlink (while the parent is
            # still a real directory — never delete through the new
            # symlink); then modifications; then remaining deletions.
            nondir_plan_rels = {
                c["rel"] for _sid, _s, c in plan
                if (c.get("after") or {}).get("type") in ("file", "symlink")}

            def _order_key(p):
                _sid, _s, c = p
                if (c.get("after") or {}).get("type") == "dir" \
                        and c["kind"] != "deleted":
                    group = 0  # added OR modified-to-dir: parents first
                elif c["kind"] == "deleted" and any(
                        c["rel"].startswith(a + "/")
                        for a in nondir_plan_rels):
                    group = 1
                elif c["kind"] == "deleted":
                    group = 3
                else:
                    group = 2
                return (group, c["rel"].count("/"), c["rel"])

            ordered = sorted(plan, key=_order_key)
            plan_rels = {c["rel"] for _sid, _s, c in plan}
            for sid, s, ch in ordered:
                rel = ch["rel"]
                live_root = Path(s["live_path"])
                live_path = live_root / rel
                # Re-verify just before writing this path: an external
                # edit after backup but before this write is a conflict
                # (and triggers rollback), not a silent overwrite. Paths
                # under a planned ancestor (e.g. children of a dir being
                # replaced by a file in this same apply) are covered by
                # the ancestor's own preflight+backup, so skip them.
                has_planned_ancestor = any(
                    rel.startswith(p + "/") for p in plan_rels if p != rel)
                if ch.get("after", {}).get("type") != "dir" \
                        and not has_planned_ancestor:
                    if not _entries_equal(_entry_at(live_root, rel),
                                          s["fingerprint"].get(rel)):
                        raise ElsewhereError(
                            f"live path changed during apply: {rel}")
                if ch["kind"] == "deleted":
                    _assert_real_parents(live_root, rel)
                    if live_path.is_dir() and not live_path.is_symlink():
                        # Re-check subtree just before rmtree: entries
                        # created externally after backup must abort,
                        # not be silently deleted.
                        extra = _unexpected_in_dir(live_root, rel, s,
                                                   plan_rels)
                        if extra:
                            raise ElsewhereError(
                                f"live path changed during apply: "
                                f"{extra[0]} (inside deleted dir)")
                        _rmtree_robust(live_path)
                    elif os.path.lexists(live_path):
                        live_path.unlink()
                elif ch["after"]["type"] == "dir":
                    _assert_real_parents(live_root, rel)
                    if os.path.lexists(live_path):
                        # lstat, not is_dir(): a symlink-to-dir must be
                        # replaced, never written through.
                        if not stat.S_ISDIR(os.lstat(live_path).st_mode):
                            live_path.unlink()
                    live_path.mkdir(parents=True, exist_ok=True)
                    dir_modes.append((live_path, ch["after"]["mode"]))
                else:
                    _assert_real_parents(live_root, rel)

                    def _recheck_replaced_dir(_root=live_root, _rel=rel,
                                              _s=s):
                        extra = _unexpected_in_dir(_root, _rel, _s,
                                                   plan_rels)
                        if extra:
                            raise ElsewhereError(
                                f"live path changed during apply: "
                                f"{extra[0]} (inside replaced dir)")

                    _copy_in(d / s["upper"] / rel, live_path, ch["after"],
                             before_rmtree=_recheck_replaced_dir)
            # Dir modes last: a read-only dir must not block its children.
            for path, mode in dir_modes:
                os.chmod(path, mode)
            # Refresh snapshot fingerprints from the new live trees, still
            # inside the rollback region: a strict-scan failure (e.g. an
            # unrelated fifo appeared in live) rolls the writes back
            # instead of leaving a wedged, half-applied environment.
            # Upper layers are kept: applied entries now match the new
            # fingerprint, unapplied ones remain effective as changes.
            refreshed = {}
            for s in manifest["sources"]:
                refreshed[s["id"]] = scan_tree(Path(s["live_path"]),
                                               strict=True)
            for s in manifest["sources"]:
                s["fingerprint"] = refreshed[s["id"]]
                _clear_dir(d / s["work"])
            save_manifest(d, manifest)
        except BaseException as e:
            print(f"apply failed ({e}); rolling back from {bdir}",
                  file=sys.stderr)
            try:
                failures = _restore_backup(d, bdir, manifest)
            except ElsewhereError as re_err:
                print(f"rollback incomplete: {re_err}; recovery: "
                      f"elsewhere restore {args.name} {stamp}",
                      file=sys.stderr)
                raise
            if failures:
                # Keep the journal: a later `restore` can retry once the
                # obstruction (e.g. flipped parent) is understood.
                raise ElsewhereError(
                    f"apply failed ({e}); rollback incomplete for "
                    f"{failures}; recovery: elsewhere restore "
                    f"{args.name} {stamp}") from e
            marker.unlink(missing_ok=True)
            if isinstance(e, ElsewhereError):
                raise
            if isinstance(e, OSError):
                raise ElsewhereError(f"apply failed and was rolled back: {e}")
            raise
        marker.unlink(missing_ok=True)
    print(f"applied. Backup of previous live paths: {bdir}")
    return 0


def cmd_restore(args) -> int:
    """Restore live paths from an apply backup (latest by default).

    This is the recovery path for an interrupted apply: the in-progress
    journal left in the backup dir blocks further applies until restored."""
    d, manifest = load_manifest(args.name)
    verify_dest_roots(manifest)
    with env_lock(d):
        root = d / "backups"
        if not root.is_dir():
            raise ElsewhereError("no backups exist for this environment")
        if args.stamp:
            bdir = root / args.stamp
            if not (bdir / "backup-manifest.json").is_file():
                raise ElsewhereError(f"no such backup: {args.stamp!r}")
        else:
            candidates = sorted(p for p in root.iterdir()
                                if (p / "backup-manifest.json").is_file())
            if not candidates:
                raise ElsewhereError("no backups exist for this environment")
            bdir = candidates[-1]
        if (bdir / "in-progress").exists() and _is_committed(manifest):
            # Killed after commit (or before any writes): restoring would
            # silently undo a completed apply. Clear the journal instead.
            # (No marker = clean completed apply; an explicit restore is
            # then an intentional undo and proceeds below.)
            for j in _pending_journals(d):
                j.unlink(missing_ok=True)
            print("previous apply had already committed; journal cleared, "
                  "nothing restored")
            return 0
        failures = _restore_backup(d, bdir, manifest)
        if failures:
            raise ElsewhereError(
                f"restore incomplete for {failures}; journal kept — "
                "fix the obstruction (e.g. flipped parent path) and retry")
        (bdir / "in-progress").unlink(missing_ok=True)
        # Reconcile fingerprints with the restored live trees so the
        # environment is usable again (lenient fallback keeps old base).
        try:
            for s in manifest["sources"]:
                s["fingerprint"] = scan_tree(Path(s["live_path"]),
                                             strict=True)
            save_manifest(d, manifest)
        except ElsewhereError as e:
            print(f"warning: live tree restored but fingerprint refresh "
                  f"failed ({e}); snapshot may be stale", file=sys.stderr)
    print(f"restored live paths from backup {bdir.name}")
    return 0


# --------------------------------------------------------------------------
# List / show / discard
# --------------------------------------------------------------------------

def cmd_list(args) -> int:
    root = store_root()
    if not root.is_dir():
        print("# no environments")
        return 0
    for child in sorted(root.iterdir()):
        if not (child / "manifest.json").is_file():
            continue
        try:
            data = json.loads((child / "manifest.json").read_text())
        except (OSError, json.JSONDecodeError):
            print(f"{child.name}: unreadable manifest")
            continue
        srcs = ", ".join(s["live_path"] for s in data.get("sources", []))
        print(f"{data.get('name', child.name)}  created {data.get('created','?')}  {srcs}")
    return 0


def cmd_show(args) -> int:
    d, manifest = load_manifest(args.name)
    print(json.dumps({k: v for k, v in manifest.items() if k != "sources"},
                     indent=2))
    for s in manifest["sources"]:
        n = len(_source_changes(d, s))
        print(f"source {s['id']}: {s['live_path']} "
              f"({len(s['fingerprint'])} entries, {n} pending change(s))")
    return 0


def cmd_discard(args) -> int:
    d = env_dir(args.name)
    if not (d / "manifest.json").is_file():
        raise ElsewhereError(f"no such Elsewhere environment: {args.name!r}")
    with env_lock(d):
        _rmtree_robust(d)
    print(f"discarded environment {args.name!r} (live configuration untouched)")
    return 0


# --------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="elsewhere",
        description="Experiment with desktop configuration in an overlay "
                    "view, without modifying the live configuration.")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fork", help="create an environment over selected dirs")
    f.add_argument("name")
    f.add_argument("paths", nargs="+", help="absolute (or cwd-relative) directories")
    f.set_defaults(fn=cmd_fork)

    r = sub.add_parser("run", help="run a command in the experimental view")
    r.add_argument("name")
    r.add_argument("--share-display", action="store_true",
                   help="bind only the host Wayland display socket (for a "
                        "nested compositor); never shares the session bus")
    r.add_argument("--share-net", action="store_true",
                   help="share the host network namespace (default: private)")
    r.add_argument("command", nargs=argparse.REMAINDER,
                   help="command after -- (default: interactive shell)")
    r.set_defaults(fn=cmd_run)

    v = sub.add_parser("validate", help="validate Niri/Hyprland config in-view")
    v.add_argument("name")
    v.add_argument("--kind", choices=["niri", "hyprland"])
    v.set_defaults(fn=cmd_validate)

    df = sub.add_parser("diff", help="human-readable diff of the experiment")
    df.add_argument("name")
    df.add_argument("--stat", action="store_true", help="summary lines only")
    df.add_argument("--exit-code", action="store_true",
                    help="exit 1 if there are changes")
    df.set_defaults(fn=cmd_diff)

    ap = sub.add_parser("apply", help="apply selected experiment changes live")
    ap.add_argument("name")
    ap.add_argument("--only", action="append", default=[],
                    metavar="PATH",
                    help="only apply this path (relative to a source root, "
                         "optionally prefixed with the source basename). "
                         "Repeatable.")
    ap.add_argument("--dry-run", action="store_true")
    ap.set_defaults(fn=cmd_apply)

    sub.add_parser("list", help="list environments").set_defaults(fn=cmd_list)

    sh = sub.add_parser("show", help="show environment details")
    sh.add_argument("name")
    sh.set_defaults(fn=cmd_show)

    di = sub.add_parser("discard", help="delete an environment (live tree safe)")
    di.add_argument("name")
    di.set_defaults(fn=cmd_discard)

    rs = sub.add_parser("restore", help="restore live paths from an apply backup")
    rs.add_argument("name")
    rs.add_argument("stamp", nargs="?", help="backup id (default: latest)")
    rs.set_defaults(fn=cmd_restore)

    argv = list(sys.argv[1:] if argv is None else argv)
    # `run` flags must work before the `--` separator (documented form:
    # `run <name> --share-display -- niri`). argparse's REMAINDER swallows
    # optionals appearing after the first positional into the command, so
    # split at the first `--`, lift the flags out of the head by hand,
    # parse the remainder, and hand the tail back as the command.
    tail_command = None
    lifted: dict[str, bool] = {}
    if argv[:1] == ["run"]:
        if "--" in argv:
            cut = argv.index("--")
            tail_command = argv[cut + 1:]
            argv = argv[:cut]
        for flag, attr in (("--share-display", "share_display"),
                           ("--share-net", "share_net")):
            if flag in argv:
                argv = [a for a in argv if a != flag]
                lifted[attr] = True
    args = p.parse_args(argv)
    if tail_command is not None:
        args.command = tail_command
    for attr, val in lifted.items():
        setattr(args, attr, val)
    try:
        return args.fn(args)
    except ElsewhereError as e:
        print(f"elsewhere: {e}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
