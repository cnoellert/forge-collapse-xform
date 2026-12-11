# FORGE Collapse Transforms

Flame Python hook that collapses Resize and 2D Transform timeline effects into a single Action effect with chained axes, and flattens chains of Axis nodes inside an Action into a single Axis.

## What it does

Iterates selected segments, reads their Resize and/or 2D Transform effect setups, computes equivalent Action axis transforms, and injects them into the segment's Action effect. Original effects are bypassed (not deleted, which would crash Flame).

Handles all combinations:
- Resize only
- Resize + 2D Transform
- Resize + existing Action (artist transforms preserved)
- Resize + 2D Transform + existing Action

When an existing Action is present, artist axes are preserved in their original position. Collapsed transform axes are inserted between the artist's work and the surface node, maintaining correct transform evaluation order.

## Requirements

- Autodesk Flame 2025+
- No external dependencies (pure stdlib + Flame Python API)

## Install

```bash
# Deploy to all known targets (or interactively choose)
bash install.sh

# Deploy globally (shared across all Flame projects)
bash install.sh --global

# Deploy to a specific Flame project
bash install.sh --project /path/to/flame/project

# Redeploy after code changes (fast)
bash install.sh --deploy-only
```

## Uninstall

```bash
bash uninstall.sh
```

## Menu

Right-click timeline segments:

```
FORGE
 > Transforms
    > Collapse Transforms
    > Flatten Axes
```

## How it works

1. Saves each effect's setup to a temp directory
2. Parses Resize XML and 2D Transform XML for channel values (position, scale, rotation, shear, centre)
3. Converts to Action axis coordinate space (Y-up, negated positions, base scale from crop mode)
4. Creates or reuses an Action effect on the segment
5. Saves the Action's default setup (gets Flame's full boilerplate)
6. Injects new Axis nodes into the `_action.action` text file:
   - Axes are inserted at the leaf of the existing chain (between last axis and surface)
   - All template channels are reset to defaults to prevent value leakage
   - Schematic positions are set for clean node layout
7. Loads the modified setup back onto the Action
8. Bypasses the original Resize/2D Transform effects

### Axis chain order

Timeline effects process in stack order: Resize first, then 2D Transform, then Action. In Action's scene graph, parent transforms multiply into children. The first-applied effect must be closest to surface:

```
scene -> [existing artist axes] -> [t2d_xform] -> [resize_xform] -> surface
```

## Flatten Axes

Merges each chain of Axis nodes inside a segment's Action effect into one Axis. Works on any Action, including one built by Collapse Transforms (as long as its axes carry no shear).

A chain `A1 -> A2 -> ... -> An` qualifies when every axis but the last has exactly one child and every axis but the first has exactly one parent. After flattening:

- `A1` stays (same name, number, parents and centre/pivot) and carries the combined transform
- `An`'s children are re-parented onto `A1`
- `A2..An` are removed; node numbers are not compacted

An axis is left alone, which splits the chain around it, when it:

- uses shear, `reference*`, `offset` or `lookAt` (non-default by more than 1e-4)
- has an expression, or its name appears anywhere else in the Action (expressions, links)
- follows a motion path, looks at or tracks a node, or is a look-at/tracking target
- has an animated channel that extrapolates past its keys (a bake over the key span would be wrong outside it)
- has a key whose CurveMode isn't bezier (hermite, say) on a cubic segment: only the bezier reading of handles is modelled
- has `InvertMode` or `Global` switched on

Two linked axes are only merged when their node settings match: motion blur (`MBlur`), visibility (`Flags HIDDEN`), the shadow switches, `IsLocked` and every other line an Axis carries besides its name, number, children, schematic position, import path and channels. Otherwise the removed axis's setting would be lost. The chain splits at that link, and the dialog names the setting that differs.

A whole chain is left alone when the combined transform needs shear: a non-uniform scale on a parent of a rotated child. One Axis cannot hold that.

**Animation.** If anything in the chain is keyed, the merged axis gets a key on every frame across the span of all the chain's keys. Channels that come out constant are written static. Rotations are kept continuous frame to frame (no wrap at 360).

Each baked key is cubic with manual tangents set to the merged channel's own rate of change, so the frames in between, which motion blur samples, follow the chain too. Flame keeps a key's two handles in line, so each key gets one slope: the first key takes the outgoing rate, the last key the incoming, and the keys between take the mean of the two. Between frames the result is within about 0.0001 px of the chain at a few degrees of rotation a frame, and a few px at 40 or more degrees a frame. A sharp corner in a source curve between its ends (a linear key) is rounded over the frame on either side. A stepped key (one after a `constant` segment) is baked as a jump: an extra key 0.01 frame before it holds the value from before the step. Checked live with motion blur against the original chain: within 0.016 everywhere for steps of 0.5 and 200 units.

**The maths.** Row-vector, per axis:

```
M = T(-centre) . S . Rz . Ry . Rx . T(centre) . T(position)
world = M_n . ... . M_1        (An is closest to the geometry)
```

Flame applies an axis's Z rotation first, then Y, then X. The merged axis keeps `A1`'s centre; its position is solved so the pivot doesn't move the result.

**Verified live** on Flame 2027.1 (2026-12-09). Each chain and its flattened axis were rendered in Batch and differenced:
- chaining, scale before rotation, and centre as a rotation and scale pivot (on the parent and the child): pixel-identical;
- combined rotations: pixel-identical once the order was Z-Y-X, the only one of the six Euler orders that matched;
- a combined chain (pivots, non-uniform scale, three-axis rotation on both axes): largest difference 0.0005;
- an animated chain, frames 1-10: largest difference 0.0005 on every frame;
- a flattened Action whose node numbers have a gap: loads and renders normally.

The timeline path was then run on a segment's Action (`_flatten_segment`, through `save_setup`/`load_setup` on the effect), with a fast animated chain (about 44 degrees a frame) exported over frames 1-10:
- without motion blur: largest difference 0.0018 (half-float rounding), silhouettes identical on every frame;
- with motion blur (16 samples): largest difference 0.06. The earlier smooth-tangent bake was off by up to 0.44 there, with 10 times as many pixels off by more than 0.01.

## Tests

```bash
cd scripts && python3 -m unittest test_parsers test_axis_flatten
```

Every flatten test checks that the merged axis's matrix equals the original chain's world matrix, frame by frame. When `forge-rays` is checked out next to this repo, the tests also merge axes inside a real Flame-written Action.

## License

MIT. See [LICENSE](LICENSE).
