# Elsewhere — 30-second demonstration storyboard

**Tagline:** Elsewhere — another version of here. *Branch and experiment
with your Linux desktop configuration before applying changes to your
actual environment.*

Total runtime ≈30 s. Terminal narration on-screen; no voice-over needed.

| Time | Shot | On screen / action |
|---:|---|---|
| 0:00–0:04 | **The fear** | Caption: *"Your desktop config is one bad edit from a broken login."* Terminal: `elsewhere fork niri-test ~/.config/niri` |
| 0:04–0:09 | **Break it safely** | Editor opens `personal.kdl` **inside the view**; type a broken line. `elsewhere validate niri-test` → **FAILED** (in-view error). Cut to untouched live config: `niri validate` on the real file still passes. |
| 0:09–0:15 | **See it before you ship it** | Fix the line in-view → `validate` ✅. `elsewhere run niri-test --share-display -- niri` → nested window previews the new binds; real desktop calm behind it. |
| 0:15–0:21 | **Review the experiment** | `elsewhere diff niri-test` — clean unified diff, 3 lines. Caption: *"Exactly what will change. Nothing else."* |
| 0:21–0:26 | **Apply selectively** | `elsewhere apply niri-test --only niri/personal.kdl` → *"Applied. Backup saved."* (Or, alternate take: `elsewhere discard niri-test` — *"Or throw it all away."*) |
| 0:26–0:30 | **End card** | Bar widget `elsewhere` + panel glance. Caption: **Elsewhere — another version of here.** `github.com/strangeinstruments/elsewhere` |

Terminal transcript (verified shape, fixtures):

```
$ elsewhere fork niri-test ~/.config/niri
$ elsewhere validate niri-test        # broken experiment caught in-view
--- source 0: FAILED
$ elsewhere run niri-test --share-display -- niri   # nested preview…
$ elsewhere diff niri-test
--- a/personal.kdl
+++ b/personal.kdl
@@ …
+binds { Mod+T { spawn "foot"; } }
$ elsewhere apply niri-test --only niri/personal.kdl
applied. Backup of previous live paths: …
```

Screenshots: bar widget — `docs/assets/bar-widget.png` (rendered with
`omarchy agent look plugin`). A panel screenshot should be captured by a
human at a real session before posting publicly; the panel is
keyboard-driven and its text content is the CLI's own output.
