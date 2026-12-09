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

A whole chain is left alone when the combined transform needs shear: a non-uniform scale on a parent of a rotated child. One Axis cannot hold that.

**Animation.** If anything in the chain is keyed, the merged axis gets a key on every frame across the span of all the chain's keys, cubic with smooth (chord-slope) tangents. Channels that come out constant are written static. Rotations are kept continuous frame to frame (no wrap at 360).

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

Not covered: motion-blur subframes between the baked keys, and the timeline (segment) path, which uses `save_setup`/`load_setup` on the effect instead of a Batch node.

## Tests

```bash
cd scripts && python3 -m unittest test_parsers test_axis_flatten
```

Every flatten test checks that the merged axis's matrix equals the original chain's world matrix, frame by frame. When `forge-rays` is checked out next to this repo, the tests also merge axes inside a real Flame-written Action.
