"""Regression tests for the independent adversarial review of 792decf.

Each test names the finding number from the review. Fixtures only.
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import elsewhere  # noqa: E402


def overlay_supported() -> bool:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False
    out = subprocess.run([bwrap, "--help"], capture_output=True, text=True)
    return "--overlay" in (out.stdout + out.stderr)


class RegressionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="elsewhere-reg-"))
        self.live = self.tmp / "live" / "niri"
        (self.live / "sub").mkdir(parents=True)
        (self.live / "config.kdl").write_text('output "DP-1" {\n    mode "1920x1200"\n}\n')
        (self.live / "personal.kdl").write_text("// personal v1\n")
        (self.live / "sub" / "nested.conf").write_text("nested v1\n")
        self.store = self.tmp / "store"
        self._old = os.environ.get("ELSEWHERE_HOME")
        os.environ["ELSEWHERE_HOME"] = str(self.store)
        self.addCleanup(self._tear)

    def _tear(self):
        if self._old is None:
            os.environ.pop("ELSEWHERE_HOME", None)
        else:
            os.environ["ELSEWHERE_HOME"] = self._old
        if self.tmp.exists():
            elsewhere._rmtree_robust(self.tmp)

    def fork(self, name="exp1", dest=None):
        self.assertEqual(elsewhere.main(
            ["fork", name, str(dest or self.live)]), 0, name)
        return self.store / name

    def upper(self, env="exp1", sid=0):
        return self.store / env / "sources" / str(sid) / "upper"

    def run_in(self, script, env="exp1"):
        rc = elsewhere.run_in_env(env, ["/usr/bin/bash", "-c", script])
        self.assertEqual(rc, 0, script)
        return rc

    def diff_out(self, env="exp1"):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = elsewhere.main(["diff", env])
        self.assertEqual(rc, 0)
        return buf.getvalue()

    # #1 pure-addition apply used to crash in _backup_live
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_add_only_apply(self):
        self.fork()
        self.run_in(f"printf 'brand new\\n' > {self.live}/added.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertEqual((self.live / "added.kdl").read_text(), "brand new\n")

    # #2 refresh failure rolled back writes, env not wedged
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_refresh_failure_rolls_back_and_retry_works(self):
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n")
        os.mkfifo(self.live / "unrelated-pipe")  # appears live, post-fork
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 2)
        self.assertEqual((self.live / "personal.kdl").read_text(),
                         "// personal v1\n")  # rolled back, not half-applied
        (self.live / "unrelated-pipe").unlink()
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)  # retry works
        self.assertIn("v2", (self.live / "personal.kdl").read_text())

    # #3 symlink-chain escape must be rejected before any write
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_symlink_chain_escape_rejected(self):
        self.fork()
        self.run_in(f"ln -s . {self.live}/dotlink\n"
                    f"ln -s dotlink/../outside-secret {self.live}/evil\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 2)
        self.assertFalse(os.path.lexists(self.live / "evil"))
        self.assertFalse(os.path.lexists(self.live / "dotlink"))

    # #4 type changes apply; diff shows subtree deletions; no stray tmps
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_file_to_dir_and_dir_to_file(self):
        self.fork()
        self.run_in(f"rm {self.live}/personal.kdl\n"
                    f"mkdir {self.live}/personal.kdl\n"
                    f"echo inside > {self.live}/personal.kdl/inner.txt\n"
                    f"rm -rf {self.live}/sub\n"
                    f"echo plain > {self.live}/sub\n")
        out = self.diff_out()
        self.assertIn("deleted", out)
        self.assertIn("sub/nested.conf", out)
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertTrue((self.live / "personal.kdl" / "inner.txt").is_file())
        self.assertEqual((self.live / "sub").read_text(), "plain\n")
        leftovers = [p.name for p in self.live.rglob("*")
                     if p.name.startswith(".elsewhere-tmp-")]
        self.assertEqual(leftovers, [])

    # #5 opaque-xattr dirs (rm -rf dir; mkdir dir) diff/apply honestly
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_opaque_dir_semantics(self):
        self.fork()
        self.run_in(f"rm -rf {self.live}/sub\n"
                    f"mkdir {self.live}/sub\n"
                    f"echo new > {self.live}/sub/new.conf\n")
        out = self.diff_out()  # must not crash on xattr-only opacity
        self.assertIn("sub/new.conf", out)
        if "deleted" not in out:
            # Kernel didn't mark opaque (different overlay impl): the
            # whiteout path covers this instead; only xattr path asserted
            # when the marker is present.
            up_sub = self.upper() / "sub"
            if up_sub.is_dir() and elsewhere._is_opaque(up_sub):
                self.fail("opaque dir diff missing deletion of sub/nested.conf")
            self.skipTest("no opaque marker produced by this overlay")
        self.assertIn("sub/nested.conf", out)
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertFalse((self.live / "sub" / "nested.conf").exists())
        self.assertTrue((self.live / "sub" / "new.conf").is_file())

    # #6b new live file inside pending-deleted dir is a conflict
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_new_file_in_pending_deleted_dir_conflicts(self):
        self.fork()
        self.run_in(f"rm -rf {self.live}/sub\n")
        (self.live / "sub" / "concurrent.txt").write_text("mine\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 2)
        self.assertEqual((self.live / "sub" / "concurrent.txt").read_text(),
                         "mine\n")

    # #7 KeyboardInterrupt mid-apply rolls back
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_interrupt_mid_apply_rolls_back(self):
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n"
                    f"echo v2 >> {self.live}/config.kdl\n")
        real = elsewhere._copy_in
        calls = {"n": 0}

        def flaky(src, dst, entry, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt
            return real(src, dst, entry, **kw)

        with mock.patch.object(elsewhere, "_copy_in", flaky):
            with self.assertRaises(KeyboardInterrupt):
                elsewhere.main(["apply", "exp1"])
        self.assertEqual((self.live / "personal.kdl").read_text(),
                         "// personal v1\n")
        self.assertNotIn("v2", (self.live / "config.kdl").read_text())
        # Marker cleaned by rollback: a fresh apply is not journal-blocked.
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)

    # #7b interrupted-apply journal blocks apply; restore recovers
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_journal_blocks_and_restore_recovers(self):
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        (self.live / "personal.kdl").write_text("// tampered after apply\n")
        stamp = sorted(os.listdir(self.store / "exp1" / "backups"))[-1]
        (self.store / "exp1" / "backups" / stamp / "in-progress").write_text("x")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 2)  # journal blocks
        self.assertEqual(elsewhere.main(["restore", "exp1"]), 0)
        self.assertEqual((self.live / "personal.kdl").read_text(),
                         "// personal v1\n")

    # #8 symlinked work dir is not traversed
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_symlinked_work_dir_not_traversed(self):
        env = self.fork()
        victim = self.tmp / "victim"
        victim.mkdir()
        (victim / "precious.txt").write_text("keep me\n")
        work = env / "sources" / "0" / "work"
        os.rmdir(work)
        os.symlink(victim, work)
        # Symlinked store components are now rejected at load, before
        # anything can traverse into the victim.
        with self.assertRaises(elsewhere.ElsewhereError):
            elsewhere.run_in_env("exp1", ["/usr/bin/bash", "-c", "true"])
        self.assertEqual((victim / "precious.txt").read_text(), "keep me\n")

    # #9 documented flag order: run <name> --share-net -- cmd
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_run_flags_before_separator(self):
        self.fork()
        rc = elsewhere.main(["run", "exp1", "--share-net", "--",
                             "/usr/bin/bash", "-c", "echo flagged-ok"])
        self.assertEqual(rc, 0)

    # #10 WAYLAND_DISPLAY '.'/'..'/regular-file rejected
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_share_display_name_validation(self):
        self.fork()
        rt = self.tmp / "rt"
        rt.mkdir()
        (rt / "notasock").write_text("regular file\n")
        saved = {k: os.environ.get(k) for k in
                 ("XDG_RUNTIME_DIR", "WAYLAND_DISPLAY")}
        try:
            os.environ["XDG_RUNTIME_DIR"] = str(rt)
            for bad in ("..", ".", "notasock"):
                os.environ["WAYLAND_DISPLAY"] = bad
                rc = elsewhere.main(["run", "exp1", "--share-display", "--",
                                     "/usr/bin/true"])
                self.assertEqual(rc, 2, bad)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    # #11 orphan dir does not brick a name; failed fork cleans up
    def test_orphan_dir_and_failed_fork_cleanup(self):
        (self.store / "ghost").mkdir(parents=True)
        self.assertEqual(elsewhere.main(
            ["fork", "ghost", str(self.live)]), 0)
        bad = self.tmp / "bad"
        bad.mkdir()
        os.mkfifo(bad / "pipe")
        self.assertEqual(elsewhere.main(["fork", "ghost2", str(bad)]), 2)
        self.assertFalse((self.store / "ghost2").exists())

    # #12 diff during an active churn run must not traceback
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_diff_during_run_no_crash(self):
        self.fork()
        errors = []

        def churn():
            try:
                elsewhere.run_in_env(
                    "exp1", ["/usr/bin/bash", "-c",
                             f"for i in $(seq 1 60); do echo $i >> {self.live}/personal.kdl; "
                             f"rm -f {self.live}/personal.kdl; echo y > {self.live}/personal.kdl; done"])
            except BaseException as e:  # noqa: BLE001
                errors.append(e)

        t = threading.Thread(target=churn)
        t.start()
        _d, manifest = elsewhere.load_manifest("exp1")
        for _ in range(25):
            try:
                _ = elsewhere.format_diff(self.store / "exp1", manifest)
            except FileNotFoundError as e:
                self.fail(f"diff traceback during run: {e}")
        t.join(timeout=60)
        self.assertFalse(errors, errors)

    # #14 fifo in upper: diff survives, apply rejects that entry only cleanly
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_fifo_in_upper_isolated(self):
        self.fork()
        self.run_in(f"mkfifo {self.live}/apipe\n"
                    f"echo v2 >> {self.live}/personal.kdl\n")
        out = self.diff_out()
        self.assertIn("apipe", out)
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 2)
        self.assertEqual((self.live / "personal.kdl").read_text(),
                         "// personal v1\n")  # nothing applied
        (self.upper() / "apipe").unlink()
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)

    # #15 same-second applies get distinct backups
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_backup_stamps_distinct(self):
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.run_in(f"echo v3 >> {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        stamps = os.listdir(self.store / "exp1" / "backups")
        self.assertEqual(len(set(stamps)), 2, stamps)

    # #16 corrupt backup manifest -> clean rc=2, no traceback
    def test_corrupt_backup_manifest_clean_error(self):
        self.fork()
        (self.upper() / "personal.kdl").write_text("// upper v2\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        bdir = self.store / "exp1" / "backups"
        stamp = sorted(os.listdir(bdir))[-1]
        (bdir / stamp / "backup-manifest.json").write_text("{corrupt")
        self.assertEqual(elsewhere.main(["restore", "exp1", stamp]), 2)

    # #17 mode-only diff line
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_mode_only_diff_line(self):
        self.fork()
        target = self.upper() / "personal.kdl"
        target.write_text("// personal v1\n")
        os.chmod(target, 0o600)
        out = self.diff_out()
        self.assertIn("mode", out)
        self.assertIn("personal.kdl", out)

    # #19 ancestor swap to identical-content copy is detected
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_ancestor_swap_detected(self):
        live_root = self.tmp / "live"
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n")
        shutil.move(str(live_root), str(self.tmp / "live-real"))
        shutil.copytree(self.tmp / "live-real", self.tmp / "live-copy",
                        symlinks=True)
        os.symlink(self.tmp / "live-copy", live_root)
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 2)
        # victim copy untouched
        self.assertEqual((self.tmp / "live-copy" / "niri" / "personal.kdl")
                         .read_text(), "// personal v1\n")

    # #20 --only <basename> selects whole source; bare rel ambiguous errors
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_only_whole_source_and_bare_ambiguous(self):
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(
            ["apply", "exp1", "--only", "niri"]), 0)
        self.assertIn("v2", (self.live / "personal.kdl").read_text())
        # dual-source bare-rel ambiguity
        hypr = self.tmp / "live2" / "niri"
        hypr.mkdir(parents=True)
        (hypr / "personal.kdl").write_text("// other v1\n")
        self.assertEqual(elsewhere.main(
            ["fork", "dual", str(self.live), str(hypr)]), 0)
        rc = elsewhere.run_in_env("dual", ["/usr/bin/bash", "-c",
            f"echo a >> {self.live}/personal.kdl\n"
            f"echo b >> {hypr}/personal.kdl\n"])
        self.assertEqual(rc, 0)
        self.assertEqual(elsewhere.main(
            ["apply", "dual", "--only", "personal.kdl"]), 2)

    # #21 250-char filename applies; no tmp litter
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_long_filename_apply(self):
        long_name = "x" * 250 + ".kdl"
        (self.live / long_name).write_text("v1\n")
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/{long_name}\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertTrue((self.live / long_name).read_text().endswith("v2\n"))
        self.assertEqual([p.name for p in self.live.iterdir()
                          if p.name.startswith(".elsewhere-tmp-")], [])

    # #32 read-only dir mode applied after children
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_readonly_dir_applied_after_children(self):
        self.fork()
        self.run_in(f"mkdir {self.live}/rodir\n"
                    f"echo inside > {self.live}/rodir/f.txt\n"
                    f"chmod 555 {self.live}/rodir\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        try:
            self.assertEqual((self.live / "rodir" / "f.txt").read_text(),
                             "inside\n")
            self.assertEqual(
                oct(os.stat(self.live / "rodir").st_mode)[-3:], "555")
        finally:
            os.chmod(self.live / "rodir", 0o755)

    # --- release-gate falsification regressions (2nd review) ---

    # §3 backup of a deleted dir CONTAINING a subdirectory (nested tree)
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_nested_dir_delete_backup_and_apply(self):
        deep = self.live / "sub" / "a" / "b"
        deep.mkdir(parents=True)
        (deep / "c.txt").write_text("deep\n")
        self.fork()
        self.run_in(f"rm -rf {self.live}/sub\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertFalse((self.live / "sub").exists())
        self.assertEqual(elsewhere.main(["restore", "exp1"]), 0)
        self.assertEqual((deep / "c.txt").read_text(), "deep\n")

    # §7 dir -> symlink-to-dir must not delete through the new symlink
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_dir_to_symlink_no_collateral(self):
        other = self.live / "other"
        other.mkdir()
        (other / "child.txt").write_text("keep child\n")
        self.fork()
        self.run_in(f"rm -rf {self.live}/sub\n"
                    f"ln -s other {self.live}/sub\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertTrue((self.live / "sub").is_symlink())
        self.assertEqual((other / "child.txt").read_text(), "keep child\n")

    # §1 (2nd review) file->dir parent containing a SUBDIR must apply:
    # modified-to-dir parents are ordered before their children.
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_file_to_dir_with_subdir(self):
        self.fork()
        self.run_in(f"rm {self.live}/personal.kdl\n"
                    f"mkdir -p {self.live}/personal.kdl/deep\n"
                    f"echo leaf > {self.live}/personal.kdl/deep/leaf.txt\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertEqual((self.live / "personal.kdl" / "deep" / "leaf.txt")
                         .read_text(), "leaf\n")

    # §7 symlink-to-dir -> real dir must replace, not write through
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_symlink_to_dir_replaced_by_dir(self):
        other = self.live / "other"
        other.mkdir()
        (other / "child.txt").write_text("keep child\n")
        link = self.live / "linksub"
        link.symlink_to("other")
        self.fork()
        self.run_in(f"rm {self.live}/linksub\n"
                    f"mkdir {self.live}/linksub\n"
                    f"echo new > {self.live}/linksub/newchild.txt\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertTrue((self.live / "linksub").is_dir())
        self.assertFalse((self.live / "linksub").is_symlink())
        self.assertEqual((self.live / "linksub" / "newchild.txt")
                         .read_text(), "new\n")
        self.assertEqual((other / "child.txt").read_text(), "keep child\n")
        self.assertFalse((other / "newchild.txt").exists())

    # §1 committed journal (kill after save, before unlink) is not undone
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_committed_journal_not_rolled_back(self):
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        stamp = sorted(os.listdir(self.store / "exp1" / "backups"))[-1]
        (self.store / "exp1" / "backups" / stamp / "in-progress").write_text("x")
        # restore must recognise the committed state and keep v2
        self.assertEqual(elsewhere.main(["restore", "exp1"]), 0)
        self.assertIn("v2", (self.live / "personal.kdl").read_text())
        # and a subsequent apply is not journal-blocked
        self.run_in(f"echo v3 >> {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)

    # §3 restore with externally flipped parent fails loudly, journal kept
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_restore_parent_flip_fails_loudly(self):
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/sub/nested.conf\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        # external flip: replace live sub/ with a regular file
        shutil.rmtree(self.live / "sub")
        (self.live / "sub").write_text("flipped\n")
        rc = elsewhere.main(["restore", "exp1"])
        # sub/nested.conf record's parent is covered by the sub dir record,
        # so restore recreates the tree — assert loud-or-correct either way:
        if rc == 0:
            self.assertEqual((self.live / "sub" / "nested.conf").read_text(),
                             "nested v1\n")
        else:
            self.assertEqual(rc, 2)

    # §8 tmp sweep must not delete user files merely sharing the prefix
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_tmp_sweep_pattern_exact(self):
        mine = self.live / ".elsewhere-tmp-notes"
        mine.write_text("user file\n")
        self.fork()
        self.run_in(f"echo v2 >> {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        self.assertEqual(elsewhere.main(["restore", "exp1"]), 0)
        self.assertTrue(mine.is_file())
        self.assertEqual(mine.read_text(), "user file\n")

    # Fail-closed: a >1 GiB file whose hash is skipped must refuse apply
    # once its fingerprint entry is hash-less (post-first-apply state).
    @unittest.skipUnless(overlay_supported(), "no overlay")
    def test_apply_fails_closed_for_unfingerprintable_file(self):
        self.fork()
        # Grow the file past the hashing limit inside the experiment
        # (sparse), apply once: fingerprint now records sha256=None.
        self.run_in(f"truncate -s 1100M {self.live}/personal.kdl\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 0)
        big = self.live / "personal.kdl"
        self.assertGreater(big.stat().st_size, 1024 * 1024 * 1024)
        # Second in-view edit: apply must fail closed (rc=2), live intact.
        self.run_in(f"printf X | dd of={self.live}/personal.kdl bs=1 seek=10 conv=notrunc 2>/dev/null\n")
        self.assertEqual(elsewhere.main(["apply", "exp1"]), 2)
        with open(big, "rb") as f:
            f.seek(10)
            self.assertNotEqual(f.read(1), b"X")

    # fork expands ~ paths (plugin/Process callers have no shell)
    def test_fork_tilde_path(self):
        home = self.tmp / "home"
        (home / "niri").mkdir(parents=True)
        (home / "niri" / "config.kdl").write_text("// tilde\n")
        saved = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            self.assertEqual(elsewhere.main(
                ["fork", "tilde", "~/niri"]), 0)
        finally:
            if saved is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = saved

    # #25 detection from merged view (unit-level, no compositor needed)
    def test_detect_kind_merged_view(self):
        self.assertEqual(elsewhere._detect_kind(
            "/x/niri-backup", {"hyprland.lua": {"type": "file"}}), "hyprland")
        self.assertEqual(elsewhere._detect_kind(
            "/x/weird", {"config.kdl": {"type": "file"}}), "niri")
        self.assertEqual(elsewhere._hypr_config(
            "/x/hypr", {"hyprland.lua": {}}), "/x/hypr/hyprland.lua")
        self.assertEqual(elsewhere._hypr_config(
            "/x/hypr", {"hyprland.conf": {}}), "/x/hypr/hyprland.conf")


if __name__ == "__main__":
    unittest.main()
