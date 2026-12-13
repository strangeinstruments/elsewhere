"""Elsewhere acceptance tests: disposable fixtures only, never live config."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import elsewhere  # noqa: E402


def overlay_supported() -> bool:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False
    out = subprocess.run([bwrap, "--help"], capture_output=True, text=True)
    return "--overlay" in (out.stdout + out.stderr)


class ElsewhereTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="elsewhere-test-"))
        self.live = self.tmp / "live" / "niri"
        (self.live / "sub").mkdir(parents=True)
        (self.live / "config.kdl").write_text(
            'output "DP-1" {\n    mode "1920x1200"\n}\n')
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
        elsewhere._rmtree_robust(self.tmp) if self.tmp.exists() else None

    # --- helpers -----------------------------------------------------------
    def cli(self, *a, expect=0):
        rc = elsewhere.main(list(a))
        self.assertEqual(rc, expect, f"elsewhere {' '.join(a)} -> {rc}, want {expect}")
        return rc

    def fork(self, name="exp1"):
        self.cli("fork", name, str(self.live))
        return self.store / name

    def upper(self, env="exp1"):
        return self.store / env / "sources" / "0" / "upper"

    def run_in(self, script, env="exp1", extra=()):
        return elsewhere.run_in_env(
            env, ["/usr/bin/bash", "-c", script], share_display=False,
            share_net=False) if not extra else elsewhere.main(
            ["run", env, *extra, "--", "/usr/bin/bash", "-c", script])

    # --- fork --------------------------------------------------------------
    def test_fork_snapshots_and_leaves_live_untouched(self):
        env = self.fork()
        self.assertTrue((env / "manifest.json").is_file())
        self.assertEqual((self.live / "personal.kdl").read_text(), "// personal v1\n")
        self.assertFalse(any(self.upper().iterdir()))

    def test_fork_rejects_bad_inputs(self):
        bad = self.tmp / "bad"
        bad.mkdir()
        os.mkfifo(bad / "pipe")
        cases = [
            ("fork", "../escape", str(self.live)),
            ("fork", "x1", str(self.tmp / "missing")),
            ("fork", "x2", str(self.live / "config.kdl")),          # a file
            ("fork", "x3", str(bad)),                                # fifo inside
            ("fork", "x4", str(self.live), str(self.live / "sub")),  # nested
            ("fork", "x5", "/"),
            ("fork", "x6", str(self.live), str(self.live)),          # duplicate
        ]
        for argv in cases:
            self.assertEqual(elsewhere.main(list(argv)), 2, msg=str(argv))
        # Symlink as the destination itself.
        link = self.tmp / "linkdir"
        os.symlink(self.live, link)
        self.assertEqual(elsewhere.main(["fork", "x7", str(link)]), 2)
        self.assertFalse((self.store / "x1").exists())

    def test_fork_rejects_escaping_symlink(self):
        (self.live / "escape").symlink_to("/home/someone/secret")
        self.assertEqual(elsewhere.main(["fork", "esc", str(self.live)]), 2)
        self.assertFalse((self.store / "esc").exists())
        (self.live / "escape").unlink()
        rel = self.live / "rel-escape"
        rel.symlink_to("../../outside")
        self.assertEqual(elsewhere.main(["fork", "esc", str(self.live)]), 2)

    # --- run / isolation ---------------------------------------------------
    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_run_confines_writes_and_env(self):
        self.fork()
        script = (
            "echo EXP >> \"$HOME/.config-does-not-matter\" 2>/dev/null || true\n"
            f"echo edited >> {self.live}/personal.kdl\n"
            f"echo new > {self.live}/added.kdl\n"
            f"rm {self.live}/sub/nested.conf\n"
            "echo WAYLAND=[$WAYLAND_DISPLAY] DBUS=[$DBUS_SESSION_BUS_ADDRESS] "
            "RT=[$XDG_RUNTIME_DIR]\n"
            "ls /run/user 2>&1 | head -1\n"
            "compgen -G \"$XDG_RUNTIME_DIR/niri*\" || echo NO-COMPOSITOR-SOCKET\n"
            "compgen -G \"$XDG_RUNTIME_DIR/hypr*\" || echo NO-HYPRLAND-SOCKET\n"
        )
        rc = self.run_in(script)
        self.assertEqual(rc, 0)
        # Live tree byte-identical.
        self.assertEqual((self.live / "personal.kdl").read_text(), "// personal v1\n")
        self.assertTrue((self.live / "sub" / "nested.conf").exists())
        self.assertFalse((self.live / "added.kdl").exists())
        # Upper captured edit + addition; deletion is a whiteout.
        up = self.upper()
        self.assertIn("edited", (up / "personal.kdl").read_text())
        self.assertEqual((up / "added.kdl").read_text(), "new\n")
        self.assertTrue((up / "sub" / "nested.conf").exists())  # whiteout char dev

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_diff_shows_edit_add_delete(self):
        self.fork()
        self.run_in(
            f"echo edited >> {self.live}/personal.kdl\n"
            f"printf 'brand new\\n' > {self.live}/added.kdl\n"
            f"rm {self.live}/sub/nested.conf\n")
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = elsewhere.main(["diff", "exp1"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("+edited", out.replace(" ", ""))
        self.assertIn("added.kdl", out)
        self.assertIn("deleted:", out)
        self.assertIn("nested.conf", out)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(elsewhere.main(["diff", "exp1", "--exit-code"]), 1)

    # --- validate ----------------------------------------------------------
    def test_validate_niri_good_and_broken_in_view_only(self):
        self.fork()
        if not shutil.which("niri"):
            self.skipTest("niri not installed")
        self.assertEqual(elsewhere.main(["validate", "exp1"]), 0)
        # Break only the experimental copy.
        (self.upper() / "config.kdl").write_text("this is {{{ not kdl\n")
        self.assertEqual(elsewhere.main(["validate", "exp1"]), 1)
        # Live config still validates.
        r = subprocess.run(["niri", "validate", "-c", str(self.live / "config.kdl")],
                           capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr.decode())

    # --- apply -------------------------------------------------------------
    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_apply_only_and_backup(self):
        self.fork()
        self.run_in(
            f"echo edited >> {self.live}/personal.kdl\n"
            f"echo other >> {self.live}/config.kdl\n")
        self.cli("apply", "exp1", "--only", "niri/personal.kdl")
        self.assertIn("edited", (self.live / "personal.kdl").read_text())
        self.assertNotIn("other", (self.live / "config.kdl").read_text())
        backups = list((self.store / "exp1" / "backups").glob("*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(
            (backups[0] / "files" / "0" / "personal.kdl").read_text(),
            "// personal v1\n")
        # Unapplied change remains pending in the experiment.
        self.assertEqual(elsewhere.main(["diff", "exp1", "--exit-code"]), 1)

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_apply_deletion_and_full_apply_clears_diff(self):
        self.fork()
        self.run_in(f"rm {self.live}/sub/nested.conf\n"
                    f"echo v2 >> {self.live}/personal.kdl\n")
        self.cli("apply", "exp1")
        self.assertFalse((self.live / "sub" / "nested.conf").exists())
        self.assertIn("v2", (self.live / "personal.kdl").read_text())
        self.assertEqual(elsewhere.main(["diff", "exp1", "--exit-code"]), 0)

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_concurrent_live_change_is_conflict(self):
        self.fork()
        self.run_in(f"echo edited >> {self.live}/personal.kdl\n")
        # Concurrent modification of the *same* file on the live tree.
        (self.live / "personal.kdl").write_text("// concurrent live edit\n")
        rc = elsewhere.main(["apply", "exp1"])
        self.assertEqual(rc, 2)
        # Live concurrent edit preserved; experiment not applied.
        self.assertEqual((self.live / "personal.kdl").read_text(),
                         "// concurrent live edit\n")
        backups = list((self.store / "exp1" / "backups").glob("*")) \
            if (self.store / "exp1" / "backups").exists() else []
        self.assertEqual(backups, [])

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_unrelated_live_change_does_not_block(self):
        self.fork()
        self.run_in(f"echo edited >> {self.live}/personal.kdl\n")
        # Concurrent change to a *different* file.
        (self.live / "config.kdl").write_text('output "DP-1" { scale 2 }\n')
        self.cli("apply", "exp1", "--only", "niri/personal.kdl")
        self.assertIn("edited", (self.live / "personal.kdl").read_text())
        self.assertIn("scale 2", (self.live / "config.kdl").read_text())

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_apply_rejects_escaping_symlink(self):
        self.fork()
        self.run_in(f"ln -s /etc/passwd {self.live}/evil-link\n")
        rc = elsewhere.main(["apply", "exp1"])
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.lexists(self.live / "evil-link"))

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_apply_dry_run_changes_nothing(self):
        self.fork()
        self.run_in(f"echo edited >> {self.live}/personal.kdl\n")
        self.cli("apply", "exp1", "--dry-run")
        self.assertEqual((self.live / "personal.kdl").read_text(), "// personal v1\n")
        self.assertFalse((self.store / "exp1" / "backups").exists())

    # --- discard / list ------------------------------------------------------
    def test_discard_removes_env_only(self):
        self.fork()
        self.cli("discard", "exp1")
        self.assertFalse((self.store / "exp1").exists())
        self.assertTrue((self.live / "config.kdl").exists())
        self.assertEqual(elsewhere.main(["run", "exp1", "--", "true"]), 2)

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_discard_after_run_with_overlay_leftovers(self):
        self.fork()
        self.run_in(f"echo x >> {self.live}/personal.kdl\n")
        self.cli("discard", "exp1")  # must survive mode-000 overlay workdirs
        self.assertFalse((self.store / "exp1").exists())

    @unittest.skipUnless(overlay_supported(), "bwrap --overlay unavailable")
    def test_two_sources_overlay_independently(self):
        hypr = self.tmp / "live" / "hypr"
        hypr.mkdir()
        (hypr / "hyprland.conf").write_text("# hypr v1\n")
        self.cli("fork", "dual", str(self.live), str(hypr))
        rc = elsewhere.run_in_env(
            "dual", ["/usr/bin/bash", "-c",
                     f"echo a >> {self.live}/personal.kdl\n"
                     f"echo b >> {hypr}/hyprland.conf\n"])
        self.assertEqual(rc, 0)
        self.assertTrue((self.live / "personal.kdl").read_text()
                        .endswith("// personal v1\n"))
        self.assertTrue((hypr / "hyprland.conf").read_text()
                        .endswith("# hypr v1\n"))
        up0 = (self.store / "dual" / "sources" / "0" / "upper" / "personal.kdl")
        up1 = (self.store / "dual" / "sources" / "1" / "upper" / "hyprland.conf")
        self.assertTrue(up0.exists() and up1.exists())

    def test_validate_hyprland_lua_good_and_broken_in_view_only(self):
        hypr = self.tmp / "live" / "hypr"
        hypr.mkdir()
        (hypr / "hyprland.lua").write_text("-- fixture\n")
        if not (shutil.which("Hyprland") or shutil.which("hyprland")):
            self.skipTest("Hyprland not installed")
        self.cli("fork", "hyexp", str(hypr))
        self.assertEqual(elsewhere.main(["validate", "hyexp"]), 0)
        upper_conf = self.store / "hyexp" / "sources" / "0" / "upper" / "hyprland.lua"
        upper_conf.write_text("this is not lua (((\n")
        self.assertEqual(elsewhere.main(["validate", "hyexp"]), 1)
        r = subprocess.run(
            ["Hyprland", "--verify-config", "-c", str(hypr / "hyprland.lua")],
            capture_output=True)
        self.assertEqual(r.returncode, 0, r.stdout.decode(errors="replace"))

    def test_list_and_show(self):
        self.fork()
        self.assertEqual(elsewhere.main(["list"]), 0)
        self.assertEqual(elsewhere.main(["show", "exp1"]), 0)
        self.assertEqual(elsewhere.main(["show", "nope"]), 2)


if __name__ == "__main__":
    unittest.main()
