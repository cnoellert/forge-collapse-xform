# FORGE Collapse Transforms

Flame Python hook that collapses Resize and 2D Transform timeline effects into a single Action effect with chained axes.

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
