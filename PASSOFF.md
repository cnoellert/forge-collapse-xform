# Passoff — Flatten Axes (2026-12-09, session 2)

## State
- **FORGE › Transforms › Flatten Axes** merges each linear chain of Axis nodes in a segment's Action into one Axis.
  - `scripts/axis_flatten.py` is the engine; `scripts/forge_collapse_xform.py` holds the handler and menu entries.
- Branch `feat/flatten-axes`: `100e403` (feature) plus this session's commit (manual-tangent bake + timeline verification). Not merged or pushed.
- 56 unit tests pass: `cd scripts && python3 -m unittest test_parsers test_axis_flatten`.

## Verified live (Flame 2027.1)
- Session 1 (Batch A/B): the axis model `M = T(-c)·S·Rz·Ry·Rx·T(c)·T(p)`, rotation order **Z→Y→X**, static/combined/animated/gap cases all match.
- Session 2 (**timeline path**): `_flatten_segment` on a real segment's Action, exported, A vs B:
  - no motion blur: max 0.0018 over frames 1–10, identical silhouettes;
  - motion blur on: the old `TangentMode smooth` bake was ignored by Flame (it recomputes smooth handles), so subframes were off (max 0.44). The bake now writes `TangentMode manual` + `*AutomaticSlope no` with each key's slope set to the chain's own derivative (outgoing slope at the first key, incoming at the last, the mean between). Flame keeps those handles but forces them collinear, so a key can't be a corner. Result: max 0.06 on a 44°/frame spin; at a few °/frame the offline model is about 1e-4 px.

## Not yet done
1. **The KB entry is drafted, not applied:** `/var/tmp/forge_flatten_ab/KB_DRAFT_action_axis_maths.md`, now including the tangent findings. forge-flame-kb is on branch `flame-2027.2.1-deltas`. Decide where it lands, then `bash scripts/refresh.sh`.
2. **forge-rays `forge_rays/axes.py` and forge-flame-usd `animation.py` use X-Y-Z rotation order**, which is wrong for multi-axis rotations. They need their own fix.
3. Merge or open a PR for `feat/flatten-axes`, then delete this file.

## Left in Flame
- Batch group **`FORGE_flatten_AB`** (project `forge_takes_2027`, from session 1) is still there and can be deleted. Session 2's test sequence and clip were deleted.
- Probe material is in `/var/tmp/forge_flatten_ab/`: session 1's Batch rig, plus `tl/` (timeline setups, renders) and `build_tl.py`.

## Gotchas
- A single bridge call that created a batch group, nodes and `add_media()` together hung the bridge. Keep Flame probe calls to one small step each.
- `PyTimelineFX.save_setup` must run on the main thread (`main_thread=True`).
- Re-importing the repo module inside Flame: `sys.modules.pop("axis_flatten")` first, or the old engine is reused.
