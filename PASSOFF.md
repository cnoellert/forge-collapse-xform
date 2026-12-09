# Passoff — Flatten Axes (2026-12-09)

## State
- New menu item **FORGE › Transforms › Flatten Axes** merges each linear chain of Axis nodes in a segment's Action into one Axis.
  - `scripts/axis_flatten.py` is the pure-Python engine.
  - `scripts/forge_collapse_xform.py` holds the hook handler and menu entries.
  - `install.sh` now ships the new module; the README documents the feature.
- 54 unit tests pass: `cd scripts && python3 -m unittest test_parsers test_axis_flatten`.
- **Nothing is committed** (branch `main`, 3 modified + 2 new files).

## Verified live (Flame 2027.1, Batch A/B renders)
- The axis model is right: `M = T(-c)·S·Rz·Ry·Rx·T(c)·T(p)` (row-vector), chains multiply child first.
- **Rotation order is Z→Y→X.** The first version used X→Y→Z (copied from forge-rays) and failed. Of the six Euler orders, only Z-Y-X was pixel-identical. That's fixed and pinned by `TestFlameRotationOrder`.
- Static, combined, animated (frames 1–10) and gap-numbered cases all match to within 0.0005. Flame loads an Action whose node numbers have a gap.

## Not yet done
1. **The timeline path is untested live.** The test used Batch `save_node_setup`/`load_node_setup`. The menu item uses `PyTimelineFX.save_setup`/`load_setup` on a segment's Action. Run it on a real segment with an axis chain.
2. Motion-blur subframes between baked keys are unchecked.
3. **The KB entry is drafted, not applied:** `/var/tmp/forge_flatten_ab/KB_DRAFT_action_axis_maths.md`. forge-flame-kb is mid-branch on `flame-2027.2.1-deltas`, so decide where it lands, then `bash scripts/refresh.sh`.
4. **forge-rays `forge_rays/axes.py` and forge-flame-usd `animation.py` use X-Y-Z rotation order.** That's wrong for any axis rotated about more than one axis. They weren't touched; it needs its own fix.
5. Commit this work (and maybe delete `PASSOFF.md`).

## Left in Flame
- Batch group **`FORGE_flatten_AB`** (project `forge_takes_2027`) is probably the current group. It holds `gradient1`, `media1`, `act_chain` and `ab_write`, its duration was set to 10, and it can be deleted.
- Renders, A/B setups and probe scripts are in `/var/tmp/forge_flatten_ab/`. Rerun with `build_cases.py`, `build_ab.py <dir> static|anim|gap`, `build_orders.py` and `compare.py`.

## Gotcha
A single bridge call that created a batch group, nodes and `add_media()` together hung the bridge for minutes (no dialog). Keep Flame probe calls to one small step each.
