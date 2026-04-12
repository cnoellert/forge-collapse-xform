"""
forge_collapse_xform.action_builder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Builds a Flame Action setup text file (``_action.action``) that chains
Resize and 2D-Transform effects as Action axes.

Exported:
    build_collapsed_action(resize, t2d, existing_action) -> str

Coordinate notes (from CONTEXT.md):
    - Action axis position/y uses Y-up convention — negate from standard image coords
    - Resize Position/x,y: pixels from centre in *output* space
    - T2D Position: pixels from centre (standard image — negate Y for Action)
    - All scaling values are stored as percentages (100 = identity)
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

# Allow running directly from scripts/ dir without package install
_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)

from parsers import ResizeTransform, T2DTransform, ActionSetup, ActionNode, ChannelData, Keyframe


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_INDENT = "    "


def _fmt_value(v: float) -> str:
    """Format a float for Action text — strip unnecessary decimals."""
    if v == int(v):
        return str(int(v))
    return f"{v:g}"


def _channel_block(name: str, ch: ChannelData, negate_y: bool = False) -> str:
    """Render a Channel ... End block in Flame Action text format."""
    lines = []
    lines.append(f"{_INDENT}Channel {name}")
    lines.append(f"{_INDENT}{_INDENT}Extrapolation constant")

    if ch.keyframes:
        # Negated static value (default/fallback)
        static_val = -ch.value if negate_y else ch.value
        lines.append(f"{_INDENT}{_INDENT}Value {_fmt_value(static_val)}")
        lines.append(f"{_INDENT}{_INDENT}Size {len(ch.keyframes)}")
        lines.append(f"{_INDENT}{_INDENT}KeyVersion 2")
        for idx, kf in enumerate(ch.keyframes):
            kv = -kf.value if negate_y else kf.value
            lines.append(f"{_INDENT}{_INDENT}Key {idx}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}Frame {kf.frame}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}Value {_fmt_value(kv)}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}RHandle_dX {_fmt_value(kf.r_handle_dx)}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}RHandle_dY {_fmt_value(kf.r_handle_dy)}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}LHandle_dX {_fmt_value(kf.l_handle_dx)}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}LHandle_dY {_fmt_value(kf.l_handle_dy)}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}CurveMode {kf.curve_mode}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}CurveOrder {kf.curve_order}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}TangentMode {kf.tangent_mode}")
            lines.append(f"{_INDENT}{_INDENT}{_INDENT}End")
    else:
        val = -ch.value if negate_y else ch.value
        lines.append(f"{_INDENT}{_INDENT}Value {_fmt_value(val)}")

    lines.append(f"{_INDENT}{_INDENT}End")
    return "\n".join(lines)


def _zero_channel(name: str) -> str:
    """Render a Channel block with a static zero value."""
    return _channel_block(name, ChannelData(name, 0.0, []))


def _render_axis_node(number: int, name: str, child: int,
                      pos_x: ChannelData, pos_y: ChannelData,
                      pos_z: ChannelData,
                      scale_x: ChannelData, scale_y: ChannelData,
                      rotation_z: ChannelData,
                      shear_x: ChannelData = None,
                      shear_y: ChannelData = None,
                      centre_x: ChannelData = None,
                      centre_y: ChannelData = None) -> str:
    """Render a complete Node Axis ... End block."""
    zero = ChannelData("", 0.0, [])
    shear_x = shear_x or zero
    shear_y = shear_y or zero
    centre_x = centre_x or zero
    centre_y = centre_y or zero

    lines = []
    lines.append(f"Node Axis")
    lines.append(f"{_INDENT}Number {number}")
    lines.append(f"{_INDENT}Name {name}")
    lines.append(f"{_INDENT}Child {child}")
    # position channels (Y negated via negate_y parameter)
    lines.append(_channel_block("position/x", pos_x))
    lines.append(_channel_block("position/y", pos_y, negate_y=True))
    lines.append(_channel_block("position/z", pos_z))
    lines.append(_channel_block("scaling/x", scale_x))
    lines.append(_channel_block("scaling/y", scale_y))
    lines.append(_channel_block("rotation/z", rotation_z))
    lines.append(_channel_block("shearing/x", shear_x))
    lines.append(_channel_block("shearing/y", shear_y))
    lines.append(_channel_block("centre/x", centre_x))
    lines.append(_channel_block("centre/y", centre_y, negate_y=True))
    lines.append(f"{_INDENT}End")
    return "\n".join(lines)


def _render_existing_node(node: ActionNode, number: int, child: int) -> str:
    """Re-render an existing ActionNode with a new number and child."""
    lines = []
    lines.append(f"Node {node.node_type}")
    lines.append(f"{_INDENT}Number {number}")
    lines.append(f"{_INDENT}Name {node.name}")
    lines.append(f"{_INDENT}Child {child}")
    for ch_name, ch_data in node.channels.items():
        lines.append(_channel_block(ch_name, ch_data))
    lines.append(f"{_INDENT}End")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Default minimal Action setup
# ---------------------------------------------------------------------------

def _minimal_nodes() -> list:
    """Return a minimal node list: scene(0) -> surface(1)."""
    return [
        ActionNode(number=0, node_type="scene", name="scene", channels={}, child=1),
        ActionNode(number=1, node_type="surface", name="surface1", channels={}, child=-1),
    ]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_collapsed_action(
    resize: ResizeTransform | None,
    t2d: T2DTransform | None,
    existing_action: ActionSetup | None,
) -> str:
    """Build a Flame Action text DB (_action.action content) that chains
    Resize and 2D-Transform effects as Action axes.

    Axis insertion order (effect application order in Flame):
        scene -> [resize_xform] -> [t2d_xform] -> existing_axes -> surface

    Y-axis negation is applied to position/y and centre/y channels because
    Action uses Y-up while Resize/T2D use standard image coordinates (Y-down).

    Args:
        resize: Parsed ResizeTransform, or None to skip resize_xform axis.
        t2d:    Parsed T2DTransform, or None to skip t2d_xform axis.
        existing_action: Parsed ActionSetup to chain below new axes.
                         If None, a minimal scene->surface hierarchy is used.

    Returns:
        String content for `_action.action`.
    """
    # Build the base node list to work with
    if existing_action is not None:
        base_nodes = list(existing_action.nodes)
    else:
        base_nodes = _minimal_nodes()

    # Split existing nodes into: non-surface (head) and surface (tail)
    surface_nodes = [n for n in base_nodes if n.node_type == "surface"]
    non_surface_nodes = [n for n in base_nodes if n.node_type != "surface"]

    # Separate scene from axis/other nodes
    scene_nodes = [n for n in non_surface_nodes if n.node_type == "scene"]
    other_nodes = [n for n in non_surface_nodes if n.node_type != "scene"]

    # Build list of new axis node specs to prepend
    new_axes = []  # list of (name, pos_x, pos_y, scale_x, scale_y, rot_z, shear_x, shear_y, centre_x, centre_y)

    if resize is not None:
        # Convert resize position from output-space to Action-space
        pos_x_val = resize.channels["Position/x"].value / resize.base_scale_x if resize.base_scale_x else 0.0
        pos_y_val = resize.channels["Position/y"].value / resize.base_scale_y if resize.base_scale_y else 0.0
        # Scale: base_scale * (channel_scaling / 100) -> back to percentage (* 100)
        scale_x_val = resize.base_scale_x * (resize.channels["Scaling/x"].value / 100.0) * 100.0
        scale_y_val = resize.base_scale_y * (resize.channels["Scaling/y"].value / 100.0) * 100.0

        new_axes.append({
            "name": "resize_xform",
            "pos_x": ChannelData("position/x", pos_x_val, resize.channels["Position/x"].keyframes),
            "pos_y": ChannelData("position/y", pos_y_val, resize.channels["Position/y"].keyframes),
            "pos_z": ChannelData("position/z", 0.0, []),
            "scale_x": ChannelData("scaling/x", scale_x_val, []),
            "scale_y": ChannelData("scaling/y", scale_y_val, []),
            "rotation_z": ChannelData("rotation/z", 0.0, []),
            "shear_x": ChannelData("shearing/x", 0.0, []),
            "shear_y": ChannelData("shearing/y", 0.0, []),
            "centre_x": ChannelData("centre/x", 0.0, []),
            "centre_y": ChannelData("centre/y", 0.0, []),
        })

    if t2d is not None:
        new_axes.append({
            "name": "t2d_xform",
            "pos_x": ChannelData("position/x", t2d.channels["Position/X"].value, t2d.channels["Position/X"].keyframes),
            "pos_y": ChannelData("position/y", t2d.channels["Position/Y"].value, t2d.channels["Position/Y"].keyframes),
            "pos_z": ChannelData("position/z", 0.0, []),
            "scale_x": ChannelData("scaling/x", t2d.channels["Scale/X"].value, []),
            "scale_y": ChannelData("scaling/y", t2d.channels["Scale/Y"].value, []),
            "rotation_z": ChannelData("rotation/z", t2d.channels["Rotation/Z"].value, []),
            "shear_x": ChannelData("shearing/x", t2d.channels["Shear/X"].value, []),
            "shear_y": ChannelData("shearing/y", t2d.channels["Shear/Y"].value, []),
            "centre_x": ChannelData("centre/x", t2d.channels["Centre/X"].value, []),
            "centre_y": ChannelData("centre/y", t2d.channels["Centre/Y"].value, t2d.channels["Centre/Y"].keyframes),
        })

    # Assign node numbers:
    # 0: scene
    # 1..len(new_axes): new axes
    # len(new_axes)+1..len(new_axes)+len(other_nodes): existing axes
    # last: surface (one per surface in base; keep all)
    n = 0
    rendered_parts = []

    # Header
    rendered_parts.append("Action")
    rendered_parts.append("Version 5")
    rendered_parts.append("")

    # Scene node (always first, number=0)
    scene = scene_nodes[0] if scene_nodes else ActionNode(0, "scene", "scene", {}, 1)
    n = 0
    # Scene's child is the first new axis (or first existing axis or surface)
    if new_axes:
        scene_child = n + 1
    elif other_nodes:
        scene_child = n + 1
    elif surface_nodes:
        scene_child = n + 1
    else:
        scene_child = -1

    scene_rendered = _render_existing_node(scene, number=n, child=scene_child)
    rendered_parts.append(scene_rendered)
    rendered_parts.append("")
    n += 1

    # New axes (resize_xform, t2d_xform)
    for axis_idx, axis_spec in enumerate(new_axes):
        is_last_new = (axis_idx == len(new_axes) - 1)
        if is_last_new:
            # Child is first existing other node, or surface, or -1
            if other_nodes:
                child = n + 1
            elif surface_nodes:
                child = n + 1
            else:
                child = -1
        else:
            child = n + 1  # next new axis

        axis_block = _render_axis_node(
            number=n,
            name=axis_spec["name"],
            child=child,
            pos_x=axis_spec["pos_x"],
            pos_y=axis_spec["pos_y"],
            pos_z=axis_spec["pos_z"],
            scale_x=axis_spec["scale_x"],
            scale_y=axis_spec["scale_y"],
            rotation_z=axis_spec["rotation_z"],
            shear_x=axis_spec["shear_x"],
            shear_y=axis_spec["shear_y"],
            centre_x=axis_spec["centre_x"],
            centre_y=axis_spec["centre_y"],
        )
        rendered_parts.append(axis_block)
        rendered_parts.append("")
        n += 1

    # Existing other nodes (Axis, etc.)
    for node_idx, node in enumerate(other_nodes):
        is_last = (node_idx == len(other_nodes) - 1)
        if is_last:
            child = n + 1 if surface_nodes else -1
        else:
            child = n + 1
        rendered_parts.append(_render_existing_node(node, number=n, child=child))
        rendered_parts.append("")
        n += 1

    # Surface nodes
    for node in surface_nodes:
        rendered_parts.append(_render_existing_node(node, number=n, child=-1))
        rendered_parts.append("")
        n += 1

    return "\n".join(rendered_parts)
