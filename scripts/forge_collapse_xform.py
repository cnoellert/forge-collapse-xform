#!/usr/bin/env python3
# -------------------------------------------------------------------------- #
# forge_collapse_xform/scripts/forge_collapse_xform.py
#
# Flame Python hook: "FORGE > Transforms > Collapse Transforms" and
# "FORGE > Transforms > Flatten Axes"
#
# Collapse: iterates selected segments, reads Resize/2D Transform/Action
# effects, parses their setup files, builds a single collapsed Action with
# chained axes, loads it onto the segment, and bypasses the original effects.
#
# Flatten: merges each linear chain of Axis nodes inside a segment's Action
# into one Axis (see axis_flatten.py for what qualifies and the maths).
#
# Effect bypass (not delete) is used because flame.delete() on active
# timeline effects crashes Flame. bypass = True is safe.
# -------------------------------------------------------------------------- #

import datetime
import os
import shutil
import sys
import tempfile
import traceback

_LOG_PATH = "/tmp/forge_collapse_xform.log"


# ========================================================================== #
# Logging
# ========================================================================== #

def _log(msg):
    print(f"FORGE collapse_xform: {msg}")


def _flog(msg):
    line = f"{datetime.datetime.now().isoformat()}  {msg}\n"
    try:
        with open(_LOG_PATH, "a") as f:
            f.write(line)
    except Exception:
        pass
    _log(msg)


# ========================================================================== #
# Lazy imports for parsers/builder
# ========================================================================== #

def _get_parsers():
    """Lazy-load parsers and action_builder from the scripts/ directory."""
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from parsers import parse_resize_setup, parse_t2d_setup, parse_action_setup
    from action_builder import build_collapsed_action
    return parse_resize_setup, parse_t2d_setup, parse_action_setup, build_collapsed_action


# ========================================================================== #
# Effect extraction
# ========================================================================== #

def _extract_effects(seg):
    """Iterate seg.effects and classify by type.

    Returns:
        dict with keys:
            "resize":  PyTimelineFX or None
            "t2d":     PyTimelineFX or None
            "action":  PyTimelineFX or None
            "other":   list of PyTimelineFX
    """
    result = {"resize": None, "t2d": None, "action": None, "other": []}
    try:
        effects = seg.effects
        if not effects:
            return result
        for e in effects:
            try:
                etype = str(e.type).lower()
            except Exception:
                etype = ""
            _flog(f"  effect type={etype!r}")
            if "resize" in etype:
                result["resize"] = e
            elif "2d transform" in etype or "2dtransform" in etype:
                result["t2d"] = e
            elif etype == "action":
                result["action"] = e
            else:
                result["other"].append(e)
    except Exception as exc:
        _flog(f"_extract_effects error: {exc}")
    return result


# ========================================================================== #
# Per-segment collapse logic
# ========================================================================== #

def _collapse_segment(seg, temp_dir):
    """Collapse Resize + 2D Transform on a single segment into an Action.

    Strategy: create Action effect -> save its default setup (full Flame
    boilerplate) -> parse Resize/T2D setups for transform values -> inject
    channel data into axis1 of the saved _action.action text -> load modified
    setup back -> bypass originals.

    Returns:
        dict with:
            "status":   "ok" | "skipped" | "error"
            "reason":   str (if skipped/error)
            "bypassed": list[str] (if ok)
    """
    parse_resize_setup, parse_t2d_setup, _parse_action, _build = _get_parsers()

    effects = _extract_effects(seg)
    resize_fx = effects["resize"]
    t2d_fx = effects["t2d"]
    action_fx = effects["action"]

    if resize_fx is None and t2d_fx is None:
        return {"status": "skipped", "reason": "no Resize or 2D Transform effects found"}

    # ── Parse source effect setup files ─────────────────────────────── #
    resize_data = None
    t2d_data = None
    bypassed = []

    try:
        if resize_fx is not None:
            resize_path = os.path.join(temp_dir, "resize")
            _flog(f"  save_setup resize -> {resize_path}")
            resize_fx.save_setup(resize_path)
            resize_node = resize_path + ".resize_node"
            resize_data = parse_resize_setup(resize_node)
            _flog(f"  parsed resize: type={resize_data.resize_type} "
                  f"src={resize_data.src_width}x{resize_data.src_height} "
                  f"dest={resize_data.dest_width}x{resize_data.dest_height} "
                  f"base_scale={resize_data.base_scale_x:.4f},{resize_data.base_scale_y:.4f}")

        if t2d_fx is not None:
            t2d_path = os.path.join(temp_dir, "t2d")
            _flog(f"  save_setup t2d -> {t2d_path}")
            t2d_fx.save_setup(t2d_path)
            t2d_node = t2d_path + ".2dtransform_node"
            t2d_data = parse_t2d_setup(t2d_node)
            _flog(f"  parsed t2d: channels={list(t2d_data.channels.keys())}")

    except Exception as exc:
        tb = traceback.format_exc()
        _flog(f"  setup save/parse failed: {exc}\n{tb}")
        return {"status": "error", "reason": f"setup save/parse failed: {exc}"}

    # ── Create or reuse Action effect ───────────────────────────────── #
    target_fx = action_fx
    if target_fx is None:
        try:
            target_fx = seg.create_effect("Action")
            _flog("  created new Action effect on segment")
        except Exception as exc:
            _flog(f"  create_effect('Action') failed: {exc}")
            return {"status": "error", "reason": f"create_effect failed: {exc}"}

    # ── Save Action default setup (full Flame boilerplate) ──────────── #
    base_path = os.path.join(temp_dir, "action_base")
    try:
        target_fx.save_setup(base_path)
        _flog(f"  saved Action default setup -> {base_path}")
    except Exception as exc:
        _flog(f"  save_setup on Action failed: {exc}")
        return {"status": "error", "reason": f"Action save_setup failed: {exc}"}

    action_dir = base_path + ".action"
    action_db_path = os.path.join(action_dir, "_action.action")

    if not os.path.isfile(action_db_path):
        _flog(f"  ERROR: _action.action not found at {action_db_path}")
        return {"status": "error", "reason": "_action.action not found in saved setup"}

    # ── Inject transforms as separate axes ─────────────────────────── #
    # New axes are inserted at the LEAF of the existing axis chain
    # (between the last axis and surface).  This preserves any existing
    # artist transforms in their original position (closer to scene)
    # while our collapsed transforms go closest to surface.
    #
    # Timeline effect order: Resize → T2D → Action(artist)
    # Action axis chain:  scene → [existing axes] → [t2d] → [resize] → surface
    try:
        with open(action_db_path, "r") as f:
            lines = f.readlines()

        # Build axes in scene-graph order: T2D (outer) -> Resize (inner/leaf)
        # Parent transforms multiply into children, so the first-applied
        # effect (Resize) must be closest to surface.
        resize_axis = None
        t2d_axis = None

        if resize_data is not None:
            resize_ch = _compute_resize_channels(resize_data)
            resize_axis = ("resize_xform", resize_ch)
            _flog(f"  resize_xform axis: "
                  f"pos_x={resize_ch.get('position/x', _zero()).value:.2f} "
                  f"pos_y={resize_ch.get('position/y', _zero()).value:.2f} "
                  f"scale_x={resize_ch.get('scaling/x', _identity()).value:.2f}")

        if t2d_data is not None:
            t2d_ch = _compute_t2d_channels(t2d_data)
            has_values = any(
                v.value != 0 or v.keyframes
                for k, v in t2d_ch.items()
                if k not in ("scaling/x", "scaling/y")
            ) or any(
                v.value != 100.0 or v.keyframes
                for k, v in t2d_ch.items()
                if k in ("scaling/x", "scaling/y")
            )
            if has_values:
                t2d_axis = ("t2d_xform", t2d_ch)
                _flog(f"  t2d_xform axis: "
                      f"scale_x={t2d_ch.get('scaling/x', _identity()).value:.2f} "
                      f"rot_z={t2d_ch.get('rotation/z', _zero()).value:.2f}")

        # T2D first (parent/outer), then resize (child/inner, closer to axis1)
        axes_to_add = []
        if t2d_axis is not None:
            axes_to_add.append(t2d_axis)
        if resize_axis is not None:
            axes_to_add.append(resize_axis)

        if axes_to_add:
            lines = _insert_axes_at_leaf(lines, axes_to_add)

        with open(action_db_path, "w") as f:
            f.writelines(lines)
        _flog(f"  wrote modified _action.action ({len(lines)} lines)")

    except Exception as exc:
        tb = traceback.format_exc()
        _flog(f"  axis injection failed: {exc}\n{tb}")
        return {"status": "error", "reason": f"axis injection failed: {exc}"}

    # ── Load modified setup back onto the Action effect ──────────────── #
    try:
        target_fx.load_setup(base_path)
        _flog("  load_setup SUCCESS")
    except Exception as exc:
        tb = traceback.format_exc()
        _flog(f"  load_setup failed: {exc}\n{tb}")
        return {"status": "error", "reason": f"load_setup failed: {exc}"}

    # ── Bypass original effects ──────────────────────────────────────── #
    try:
        if resize_fx is not None:
            resize_fx.bypass = True
            bypassed.append("Resize")
            _flog("  bypassed Resize")
        if t2d_fx is not None:
            t2d_fx.bypass = True
            bypassed.append("2D Transform")
            _flog("  bypassed 2D Transform")
    except Exception as exc:
        _flog(f"  bypass failed: {exc}")

    return {"status": "ok", "bypassed": bypassed}


# ========================================================================== #
# Channel computation and injection
# ========================================================================== #

def _ensure_parsers():
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from parsers import ChannelData, Keyframe
    return ChannelData, Keyframe


def _zero():
    ChannelData, _ = _ensure_parsers()
    return ChannelData("", 0.0, [])


def _identity():
    ChannelData, _ = _ensure_parsers()
    return ChannelData("", 100.0, [])


def _compute_resize_channels(resize_data):
    """Compute Action axis channels for the Resize transform.

    Resize operates in source space before crop-edges, so:
    - Position is negated (crop window vs surface) and scaled by base_scale
    - Scale depends on resize mode:
        - Crop Edges (type 2): uniform base_scale on both axes. The
          Action's output resolution handles the crop automatically.
          Flame stores internal Scaling values != 100 for aspect
          compensation — these must NOT be applied as multiplicative
          factors or the image undersizes.
        - Other modes: base_scale * (Scaling/100) * 100
    - Keyframes pass through with same transforms applied to values only
      (handles stay as-is to preserve curve shape)
    """
    ChannelData, Keyframe = _ensure_parsers()
    bsx = resize_data.base_scale_x
    bsy = resize_data.base_scale_y
    is_crop_edges = (resize_data.resize_type == 2)

    ch = {}
    r_pos_x = resize_data.channels.get("Position/x")
    r_pos_y = resize_data.channels.get("Position/y")
    r_scale_x = resize_data.channels.get("Scaling/x")
    r_scale_y = resize_data.channels.get("Scaling/y")

    if r_pos_x:
        ch["position/x"] = ChannelData(
            "position/x", -r_pos_x.value * bsx,
            [Keyframe(kf.frame, -kf.value * bsx, kf.r_handle_dx,
                      -kf.r_handle_dy * bsx, kf.l_handle_dx,
                      -kf.l_handle_dy * bsx, kf.curve_mode,
                      kf.curve_order, kf.tangent_mode)
             for kf in r_pos_x.keyframes])

    if r_pos_y:
        ch["position/y"] = ChannelData(
            "position/y", -r_pos_y.value * bsy,
            [Keyframe(kf.frame, -kf.value * bsy, kf.r_handle_dx,
                      -kf.r_handle_dy * bsy, kf.l_handle_dx,
                      -kf.l_handle_dy * bsy, kf.curve_mode,
                      kf.curve_order, kf.tangent_mode)
             for kf in r_pos_y.keyframes])

    if is_crop_edges:
        # Crop Edges: Scaling pre-scales the effective source dimensions.
        # Recompute base_scale including Scaling to get the true fill ratio.
        # effective_scale = max(dest / (src * Scaling/100)) * 100
        src_w = resize_data.src_width
        src_h = resize_data.src_height
        dest_w = resize_data.dest_width
        dest_h = resize_data.dest_height
        sx_val = r_scale_x.value if r_scale_x else 100.0
        sy_val = r_scale_y.value if r_scale_y else 100.0

        def _crop_scale(sx_v, sy_v):
            return max(dest_w / (src_w * sx_v / 100.0),
                       dest_h / (src_h * sy_v / 100.0)) * 100.0

        static_scale = _crop_scale(sx_val, sy_val)

        # Convert Scaling keyframes to Action scale keyframes
        kfs = []
        if r_scale_x and r_scale_x.keyframes:
            for i, kf in enumerate(r_scale_x.keyframes):
                sy_kf = (r_scale_y.keyframes[i].value
                         if r_scale_y and i < len(r_scale_y.keyframes)
                         else sy_val)
                s = _crop_scale(kf.value, sy_kf)
                # Approximate handle scaling: ratio of new value to old
                v_ratio = s / static_scale if static_scale else 1.0
                kfs.append(Keyframe(
                    kf.frame, s,
                    kf.r_handle_dx, kf.r_handle_dy * v_ratio,
                    kf.l_handle_dx, kf.l_handle_dy * v_ratio,
                    kf.curve_mode, kf.curve_order, kf.tangent_mode))

        ch["scaling/x"] = ChannelData("scaling/x", static_scale, list(kfs))
        ch["scaling/y"] = ChannelData("scaling/y", static_scale, list(kfs))
        _flog(f"    crop edges: effective scale {static_scale:.2f}% "
              f"(Scaling={sx_val:.2f},{sy_val:.2f})")
    else:
        # Scaling pre-scales the source: effective = base / (Scaling/100)
        if r_scale_x:
            def _rsx(v):
                return bsx / (v / 100.0) * 100.0
            ch["scaling/x"] = ChannelData(
                "scaling/x", _rsx(r_scale_x.value),
                [Keyframe(kf.frame, _rsx(kf.value), kf.r_handle_dx,
                          -kf.r_handle_dy * bsx * 10000.0 / (kf.value ** 2),
                          kf.l_handle_dx,
                          -kf.l_handle_dy * bsx * 10000.0 / (kf.value ** 2),
                          kf.curve_mode, kf.curve_order, kf.tangent_mode)
                 for kf in r_scale_x.keyframes])

        if r_scale_y:
            def _rsy(v):
                return bsy / (v / 100.0) * 100.0
            ch["scaling/y"] = ChannelData(
                "scaling/y", _rsy(r_scale_y.value),
                [Keyframe(kf.frame, _rsy(kf.value), kf.r_handle_dx,
                          -kf.r_handle_dy * bsy * 10000.0 / (kf.value ** 2),
                          kf.l_handle_dx,
                          -kf.l_handle_dy * bsy * 10000.0 / (kf.value ** 2),
                          kf.curve_mode, kf.curve_order, kf.tangent_mode)
                 for kf in r_scale_y.keyframes])

    return ch


def _compute_t2d_channels(t2d_data):
    """Compute Action axis channels for the 2D Transform.

    T2D values pass through directly to their own axis.
    Position and Centre Y are negated for Action Y-up.
    """
    ChannelData, Keyframe = _ensure_parsers()
    ch = {}

    mapping = {
        "Position/X": ("position/x", True, False),   # (target, negate, is_scale)
        "Position/Y": ("position/y", True, False),
        "Scale/X": ("scaling/x", False, True),
        "Scale/Y": ("scaling/y", False, True),
        "Rotation/Z": ("rotation/z", False, False),
        "Shear/X": ("shearing/x", False, False),
        "Shear/Y": ("shearing/y", False, False),
        "Centre/X": ("centre/x", False, False),
        "Centre/Y": ("centre/y", True, False),
    }

    for src_name, (tgt_name, negate, is_scale) in mapping.items():
        src_ch = t2d_data.channels.get(src_name)
        if src_ch is None:
            continue
        default_val = 100.0 if is_scale else 0.0
        if src_ch.value == default_val and not src_ch.keyframes:
            continue

        sign = -1.0 if negate else 1.0
        ch[tgt_name] = ChannelData(
            tgt_name, sign * src_ch.value,
            [Keyframe(kf.frame, sign * kf.value, kf.r_handle_dx,
                      sign * kf.r_handle_dy, kf.l_handle_dx,
                      sign * kf.l_handle_dy, kf.curve_mode,
                      kf.curve_order, kf.tangent_mode)
             for kf in src_ch.keyframes])

    return ch


def _fmt_val(v):
    """Format float for Action text."""
    if v == int(v):
        return str(int(v))
    return f"{v:g}"


def _render_channel_block(indent, ch_name, ch_data):
    """Render a complete Channel ... End block in Action text format."""
    lines = []
    lines.append(f"{indent}Channel {ch_name}\n")
    inner = indent + "\t"
    lines.append(f"{inner}Extrapolation constant\n")
    lines.append(f"{inner}Value {_fmt_val(ch_data.value)}\n")

    if ch_data.keyframes:
        lines.append(f"{inner}Size {len(ch_data.keyframes)}\n")
        lines.append(f"{inner}KeyVersion 2\n")
        kf_indent = inner + "\t"
        kf_inner = kf_indent + "\t"
        for idx, kf in enumerate(ch_data.keyframes):
            lines.append(f"{kf_indent}Key {idx}\n")
            lines.append(f"{kf_inner}Frame {kf.frame}\n")
            lines.append(f"{kf_inner}Value {_fmt_val(kf.value)}\n")
            lines.append(f"{kf_inner}RHandle_dX {_fmt_val(kf.r_handle_dx)}\n")
            lines.append(f"{kf_inner}RHandle_dY {_fmt_val(kf.r_handle_dy)}\n")
            lines.append(f"{kf_inner}LHandle_dX {_fmt_val(kf.l_handle_dx)}\n")
            lines.append(f"{kf_inner}LHandle_dY {_fmt_val(kf.l_handle_dy)}\n")
            lines.append(f"{kf_inner}CurveMode {kf.curve_mode}\n")
            lines.append(f"{kf_inner}CurveOrder {kf.curve_order}\n")
            lines.append(f"{kf_inner}TangentMode {kf.tangent_mode}\n")
            lines.append(f"{kf_indent}End\n")

    lines.append(f"{inner}Uncollapsed\n")
    lines.append(f"{inner}End\n")
    return lines


def _channels_with_defaults(channels, template_block):
    """Return a complete channel dict covering ALL channels in the template.

    Scans the template block for every channel name in the Specifics
    section and builds defaults for each (100 for scaling/*, 0 for
    everything else).  Then overlays the specific values from `channels`.

    This ensures new axes cloned from an existing template don't inherit
    stale artist values — every channel gets reset.
    """
    import re
    ChannelData, _ = _ensure_parsers()

    # Scan template for all channel names inside Specifics
    all_channels = []
    in_specifics = False
    for line in template_block:
        stripped = line.strip()
        if stripped == "{" and in_specifics is False:
            in_specifics = True
        if in_specifics:
            m = re.match(r'\s+Channel (.+)', line)
            if m:
                all_channels.append(m.group(1).strip())

    full = {}
    for name in all_channels:
        if name in channels:
            full[name] = channels[name]
        else:
            # scaling channels default to 100, everything else to 0
            default = 100.0 if name.startswith("scaling/") or name.startswith("referenceScale/") else 0.0
            full[name] = ChannelData(name, default, [])
    return full


def _insert_axes_at_leaf(lines, axes_to_add):
    """Insert new Axis nodes between the leaf axis and surface.

    Finds the deepest axis in the chain (the one whose Child = surface),
    inserts new axes after it, and rewires the chain.  This preserves
    any existing artist axes in their original position while our
    collapsed transforms go closest to surface.

    For fresh Actions:    axis1(identity) → new_axes → surface
    For existing Actions: artist_axes → new_axes → surface

    All channels in new axes are reset to defaults before applying
    specific values, so nothing leaks from the template.
    """
    import re

    if not axes_to_add:
        return lines

    # ── Find surface node number ──────────────────────────────────── #
    # Flame Action uses "Node SurfaceSquare" (not "Node surface")
    surface_num = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("Node Surface") or stripped.startswith("Node surface"):
            for j in range(i + 1, min(i + 15, len(lines))):
                m = re.match(r'^\tNumber (\d+)', lines[j])
                if m:
                    surface_num = int(m.group(1))
                    break
            break

    if surface_num is None:
        _flog("    WARNING: surface node not found")
        return lines

    # ── Find the Axis node that parents surface ─────────────────── #
    # Action structure: scene → axis1 → surface1 → axis2 → shadow
    # axis2/shadow are for the light rig — we only care about the
    # axis chain ABOVE surface.  Find the Axis whose Child = surface.
    # For existing Actions with extra artist axes, walk the scene's
    # child chain to find the deepest Axis before surface.
    #
    # Strategy: find ALL Axis nodes, identify the one(s) in the
    # scene→surface chain, and pick the deepest (closest to surface).
    axis_blocks = []  # (start, end, number, name, child)
    i = 0
    while i < len(lines):
        if lines[i].strip() == "Node Axis":
            start = i
            number = name = child = None
            end = len(lines) - 1
            j = i + 1
            while j < len(lines):
                s = lines[j].strip()
                if s == "End" and not lines[j].startswith("\t"):
                    end = j
                    break
                m = re.match(r'^\tNumber (\d+)', lines[j])
                if m:
                    number = int(m.group(1))
                m2 = re.match(r'^\tName (.+)', lines[j])
                if m2:
                    name = m2.group(1).strip()
                m3 = re.match(r'^\tChild (\d+)', lines[j])
                if m3:
                    child = int(m3.group(1))
                j += 1
            axis_blocks.append((start, end, number, name, child))
            i = end + 1
        else:
            i += 1

    if not axis_blocks:
        _flog("    WARNING: no Axis nodes found")
        return lines

    # Build lookup: node_number -> axis block
    axis_by_num = {b[2]: b for b in axis_blocks}

    # Walk scene's children to find the axis chain leading to surface.
    # Scene lists children via multiple "Child N" lines — find the one
    # that leads to an Axis (not Camera/Light).
    scene_children = []
    in_scene = False
    for line in lines:
        if line.strip() == "Node Group":
            in_scene = True
        elif in_scene:
            m = re.match(r'^\tChild (\d+)', line)
            if m:
                scene_children.append(int(m.group(1)))
            if line.strip() == "End":
                break

    # Find the chain: scene → axis → ... → surface
    # Start from scene's Axis children and walk Child links
    leaf = None
    for sc in scene_children:
        if sc in axis_by_num:
            # Walk the chain from this axis
            current = axis_by_num[sc]
            while True:
                _, _, _, _, child = current
                if child == surface_num:
                    leaf = current
                    break
                elif child in axis_by_num:
                    current = axis_by_num[child]
                else:
                    break
            if leaf is not None:
                break

    if leaf is None:
        _flog(f"    WARNING: no axis chain to surface (num={surface_num})")
        return lines

    # Use axis1 as template (guaranteed to exist and have right structure)
    template_block = None
    for block in axis_blocks:
        if block[3] == "axis1":
            template_block = lines[block[0]:block[1] + 1]
            break
    if template_block is None:
        template_block = lines[axis_blocks[0][0]:axis_blocks[0][1] + 1]

    leaf_start, leaf_end, leaf_num, leaf_name, _ = leaf
    _flog(f"    leaf axis: {leaf_name} (Number={leaf_num}, "
          f"Child={surface_num}→surface)")

    # ── Read leaf and surface positions for schematic layout ───────── #
    def _read_node_pos(lines, block_start, block_end):
        """Extract PosX/PosY from a node block."""
        px, py = 0, 0
        for j in range(block_start, block_end + 1):
            m = re.match(r'^\tPosX (-?\d+)', lines[j])
            if m:
                px = int(m.group(1))
            m = re.match(r'^\tPosY (-?\d+)', lines[j])
            if m:
                py = int(m.group(1))
        return px, py

    leaf_px, leaf_py = _read_node_pos(lines, leaf_start, leaf_end)

    # Find surface block boundaries for its position
    surface_start = surface_end = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("Node Surface") or stripped.startswith("Node surface"):
            surface_start = i
        if surface_start is not None and surface_end is None and i > surface_start:
            if stripped == "End" and not line.startswith("\t"):
                surface_end = i
                break

    if surface_start is not None and surface_end is not None:
        surface_px, surface_py = _read_node_pos(lines, surface_start, surface_end)
    else:
        surface_px, surface_py = leaf_px, leaf_py - 150

    # ── Find max node number ──────────────────────────────────────── #
    max_node_num = 0
    for line in lines:
        m = re.match(r'^\tNumber (\d+)', line)
        if m:
            max_node_num = max(max_node_num, int(m.group(1)))

    num_new = len(axes_to_add)
    new_numbers = [max_node_num + 1 + idx for idx in range(num_new)]
    _flog(f"    inserting {num_new} axes with numbers {new_numbers}")

    # ── Shift surface + downstream nodes to make room ───────────── #
    # Default schematic spacing is ~125 between nodes (Y decreasing).
    # Push surface and everything below it down by num_new * 125.
    _NODE_SPACING = 125
    y_shift = num_new * _NODE_SPACING

    # Build a full child map: node_number -> [child_numbers]
    child_map = {}
    current_num = None
    for line in lines:
        m = re.match(r'^\tNumber (\d+)', line)
        if m:
            current_num = int(m.group(1))
            if current_num not in child_map:
                child_map[current_num] = []
        if current_num is not None:
            cm = re.match(r'^\tChild (\d+)', line)
            if cm:
                child_map[current_num].append(int(cm.group(1)))

    # Walk from surface downward to find all nodes to shift
    def _collect_descendants(start, cmap):
        visited = set()
        queue = [start]
        while queue:
            n = queue.pop(0)
            if n in visited:
                continue
            visited.add(n)
            queue.extend(cmap.get(n, []))
        return visited

    nodes_to_shift = _collect_descendants(surface_num, child_map)
    _flog(f"    shifting {len(nodes_to_shift)} nodes down by {y_shift}")

    # Find each node's PosY and shift it
    current_num = None
    for i, line in enumerate(lines):
        m = re.match(r'^\tNumber (\d+)', line)
        if m:
            current_num = int(m.group(1))
        if current_num in nodes_to_shift:
            m2 = re.match(r'^\tPosY (-?\d+)', line)
            if m2:
                old_y = int(m2.group(1))
                lines[i] = f"\tPosY {old_y - y_shift}\n"

    # ── Build new axis blocks ─────────────────────────────────────── #
    # Place new axes at 125px intervals below the leaf axis
    insert_lines = []
    for idx, (name, channels) in enumerate(axes_to_add):
        block = list(template_block)

        # Set Name
        for k, bline in enumerate(block):
            m = re.match(r'^\tName .+', bline)
            if m:
                block[k] = f"\tName {name}\n"
                break

        # Set Number
        for k, bline in enumerate(block):
            m = re.match(r'^\tNumber \d+', bline)
            if m:
                block[k] = f"\tNumber {new_numbers[idx]}\n"
                break

        # Set Child: next new axis, or surface for last one
        child_target = new_numbers[idx + 1] if idx < num_new - 1 else surface_num
        for k, bline in enumerate(block):
            m = re.match(r'^\tChild \d+', bline)
            if m:
                block[k] = f"\tChild {child_target}\n"
                break

        # Set schematic position below leaf
        new_py = leaf_py - _NODE_SPACING * (idx + 1)
        for k, bline in enumerate(block):
            m2 = re.match(r'^\tPosX -?\d+', bline)
            if m2:
                block[k] = f"\tPosX {leaf_px}\n"
            m3 = re.match(r'^\tPosY -?\d+', bline)
            if m3:
                block[k] = f"\tPosY {new_py}\n"

        # Reset ALL channels to defaults, then overlay specific values
        full_channels = _channels_with_defaults(channels, template_block)
        block = _replace_channels_in_block(block, full_channels)

        insert_lines.extend(block)
        insert_lines.append("\n")

    # ── Rewire leaf axis Child → first new axis ───────────────────── #
    first_new = new_numbers[0]
    for i in range(leaf_start, leaf_end + 1):
        m = re.match(r'^\tChild \d+', lines[i])
        if m:
            lines[i] = f"\tChild {first_new}\n"
            _flog(f"    rewired {leaf_name} Child {surface_num} -> {first_new}")
            break

    # ── Insert after leaf axis block ──────────────────────────────── #
    insert_pos = leaf_end + 1
    lines[insert_pos:insert_pos] = insert_lines

    return lines


def _replace_channels_in_block(block, channels):
    """Replace channel blocks within an axis block template."""
    import re
    i = 0
    in_specifics = False

    while i < len(block):
        line = block[i]
        stripped = line.strip()

        if stripped == "{" and i > 0 and block[i - 1].strip() == "Specifics":
            in_specifics = True

        if in_specifics:
            chan_match = re.match(r'(\t+)Channel (.+)', line)
            if chan_match:
                indent = chan_match.group(1)
                ch_name = chan_match.group(2).strip()

                if ch_name in channels:
                    ch_end = i + 1
                    depth = 0
                    while ch_end < len(block):
                        s = block[ch_end].strip()
                        if s.startswith("Key "):
                            depth += 1
                        if s == "End":
                            if depth > 0:
                                depth -= 1
                            else:
                                break
                        ch_end += 1

                    new_ch = _render_channel_block(indent, ch_name, channels[ch_name])
                    block[i:ch_end + 1] = new_ch
                    i += len(new_ch)
                    continue

        i += 1

    return block


# ========================================================================== #
# Scoping
# ========================================================================== #

def _scope_segments(selection):
    """Return True if selection contains any PySegment or PySequence."""
    import flame
    for item in selection:
        if isinstance(item, (flame.PySegment, flame.PySequence)):
            return True
    return False


# ========================================================================== #
# Dialog utilities
# ========================================================================== #

_DIALOG_SS = (
    "QDialog { background: #282c34; }"
    "QLabel { color: #ccc; font-size: 12px; }"
    "QTableWidget { background: #1e2028; color: #ccc; "
    "  border: none; font-size: 11px; gridline-color: #2e3240; }"
    "QTableWidget::item { padding: 2px 6px; }"
    "QTableWidget::item:selected { background: #2d4f7a; color: #fff; }"
    "QHeaderView::section { background: #23262f; color: #888; "
    "  border: none; border-right: 1px solid #3a3f4f; "
    "  border-bottom: 1px solid #3a3f4f; "
    "  padding: 5px 6px; font-size: 10px; font-weight: bold; }"
)


def _seg_name(seg):
    """Safely get segment name string."""
    try:
        return seg.name.get_value() if hasattr(seg.name, "get_value") else str(seg.name)
    except Exception:
        return "?"


def _build_segments_info(segments):
    """Build a list of dicts describing transform effects on each segment.

    Each dict:
        {
            "seg":      PySegment,
            "name":     str,
            "has_resize": bool,
            "has_t2d":  bool,
            "has_action": bool,
            "will_collapse": bool,
        }
    """
    info_list = []
    for seg in segments:
        effects = _extract_effects(seg)
        has_resize = effects["resize"] is not None
        has_t2d = effects["t2d"] is not None
        has_action = effects["action"] is not None
        will_collapse = has_resize or has_t2d
        info_list.append({
            "seg": seg,
            "name": _seg_name(seg),
            "has_resize": has_resize,
            "has_t2d": has_t2d,
            "has_action": has_action,
            "will_collapse": will_collapse,
        })
    return info_list


def _show_confirm_dialog(segments_info):
    """Show a confirmation dialog before applying the collapse operation.

    Args:
        segments_info: list of dicts from _build_segments_info

    Returns:
        True if user clicked Collapse, False if cancelled.
    """
    from PySide6.QtWidgets import (
        QDialog, QVBoxLayout, QHBoxLayout,
        QLabel, QPushButton,
        QTableWidget, QTableWidgetItem,
        QHeaderView,
    )
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor

    COL_NAME = 0
    COL_RESIZE = 1
    COL_T2D = 2
    COL_ACTION = 3
    COL_STATUS = 4

    dialog = QDialog()
    dialog.setWindowTitle("FORGE — Collapse Transforms")
    dialog.setMinimumSize(700, 380)
    dialog.setStyleSheet(_DIALOG_SS)

    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)

    # Header
    header = QLabel("Collapse Resize + 2D Transform into Action")
    header.setStyleSheet("color: #E87E24; font-weight: bold; font-size: 13px;")
    layout.addWidget(header)

    # Table
    table = QTableWidget()
    table.setColumnCount(5)
    table.setHorizontalHeaderLabels(
        ["Segment Name", "Resize", "2D Transform", "Action (existing)", "Status"]
    )
    hh = table.horizontalHeader()
    hh.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
    hh.setSectionResizeMode(COL_RESIZE, QHeaderView.ResizeToContents)
    hh.setSectionResizeMode(COL_T2D, QHeaderView.ResizeToContents)
    hh.setSectionResizeMode(COL_ACTION, QHeaderView.ResizeToContents)
    hh.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeToContents)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setRowCount(len(segments_info))

    color_yes = QColor("#8fbc8f")
    color_no = QColor("#888888")

    for row, info in enumerate(segments_info):
        name_item = QTableWidgetItem(info["name"])
        table.setItem(row, COL_NAME, name_item)

        for col, has_it in [
            (COL_RESIZE, info["has_resize"]),
            (COL_T2D, info["has_t2d"]),
            (COL_ACTION, info["has_action"]),
        ]:
            item = QTableWidgetItem("Yes" if has_it else "No")
            item.setForeground(color_yes if has_it else color_no)
            item.setTextAlignment(Qt.AlignCenter)
            table.setItem(row, col, item)

        if info["will_collapse"]:
            status_item = QTableWidgetItem("Will collapse")
            status_item.setForeground(color_yes)
        else:
            status_item = QTableWidgetItem("Skip (no transforms)")
            status_item.setForeground(color_no)
        status_item.setTextAlignment(Qt.AlignCenter)
        table.setItem(row, COL_STATUS, status_item)

    layout.addWidget(table, 1)

    # Summary label
    n_collapse = sum(1 for i in segments_info if i["will_collapse"])
    n_skip = len(segments_info) - n_collapse
    summary = QLabel(f"{n_collapse} segment(s) will be collapsed, {n_skip} will be skipped")
    summary.setStyleSheet("color: #888; font-size: 11px; font-style: italic;")
    layout.addWidget(summary)

    # Buttons
    btn_row = QHBoxLayout()
    btn_row.addStretch()

    btn_cancel = QPushButton("Cancel")
    btn_cancel.setMinimumWidth(80)
    btn_cancel.setStyleSheet(
        "QPushButton { background: #3a3f4f; color: #ddd; "
        "  border: 1px solid #555; border-radius: 4px; padding: 6px 16px; }"
        "QPushButton:hover { background: #4a5060; }"
    )
    btn_cancel.clicked.connect(dialog.reject)
    btn_row.addWidget(btn_cancel)

    btn_collapse = QPushButton("Collapse")
    btn_collapse.setMinimumWidth(100)
    btn_collapse.setStyleSheet(
        "QPushButton { background: #134d00; color: #fff; "
        "  border: 1px solid #1a6600; border-radius: 4px; padding: 6px 16px; "
        "  font-weight: bold; }"
        "QPushButton:hover { background: #1a6600; }"
    )
    btn_collapse.clicked.connect(dialog.accept)
    btn_row.addWidget(btn_collapse)

    layout.addLayout(btn_row)

    return dialog.exec() == QDialog.Accepted


# ========================================================================== #
# Action handler
# ========================================================================== #

def _collect_segments_from_selection(selection):
    """Extract individual PySegment objects from a selection.

    Handles direct PySegment selections and PySequence selections
    (iterates all tracks to find segments).
    """
    import flame
    segments = []
    seen_ids = set()

    for item in selection:
        if isinstance(item, flame.PySegment):
            uid = id(item)
            if uid not in seen_ids:
                seen_ids.add(uid)
                segments.append(item)

        elif isinstance(item, flame.PySequence):
            # Iterate all versions/tracks to collect segments
            try:
                for ver in item.versions:
                    for track in ver.tracks:
                        for seg in track.segments:
                            uid = id(seg)
                            if uid not in seen_ids:
                                seen_ids.add(uid)
                                segments.append(seg)
            except Exception as exc:
                _flog(f"  sequence iteration error: {exc}")

    return segments


def _collapse_action(selection):
    """Main action handler: show dialog and run collapse on selected segments."""
    import flame

    _flog("_collapse_action: ENTER")
    try:
        segments = _collect_segments_from_selection(selection)
        _flog(f"  {len(segments)} segment(s) in selection")

        if not segments:
            flame.messages.show_in_dialog(
                title="FORGE — Collapse Transforms",
                message="No segments found in selection.\nSelect timeline segments or a sequence.",
                type="error",
                buttons=["Ok"],
            )
            return

        # Build info for dialog
        segments_info = _build_segments_info(segments)

        # Show confirmation dialog
        if not _show_confirm_dialog(segments_info):
            _flog("  cancelled by user")
            return

        # Only process segments that have transforms
        to_process = [info for info in segments_info if info["will_collapse"]]
        _flog(f"  {len(to_process)} segment(s) to collapse")

        if not to_process:
            flame.messages.show_in_dialog(
                title="FORGE — Collapse Transforms",
                message="No segments with Resize or 2D Transform effects found.",
                type="info",
                buttons=["Ok"],
            )
            return

        # Create temp dir
        temp_root = tempfile.mkdtemp(prefix="forge_collapse_", dir="/var/tmp")
        _flog(f"  temp dir: {temp_root}")

        results = {"ok": 0, "skipped": 0, "errors": []}

        try:
            for info in to_process:
                seg = info["seg"]
                seg_name = info["name"]
                subdir = os.path.join(temp_root, _sanitize_name(seg_name))
                os.makedirs(subdir, exist_ok=True)
                _flog(f"  processing: {seg_name}")

                result = _collapse_segment(seg, subdir)
                _flog(f"  result: {result}")

                if result["status"] == "ok":
                    results["ok"] += 1
                elif result["status"] == "skipped":
                    results["skipped"] += 1
                    _flog(f"  skipped: {result.get('reason', '')}")
                else:
                    results["skipped"] += 1
                    results["errors"].append(f"{seg_name}: {result.get('reason', 'unknown error')}")

        finally:
            try:
                shutil.rmtree(temp_root)
            except Exception as exc:
                _flog(f"  cleanup failed: {exc}")

        errors_text = ""
        if results["errors"]:
            errors_text = "\n\nErrors:\n" + "\n".join(results["errors"])

        flame.messages.show_in_dialog(
            title="FORGE — Collapse Transforms",
            message=(
                f"Collapsed:  {results['ok']}\n"
                f"Skipped:    {results['skipped']}"
                f"{errors_text}"
            ),
            type="info",
            buttons=["Ok"],
        )

    except Exception:
        tb = traceback.format_exc()
        _flog(f"_collapse_action EXCEPTION:\n{tb}")
        try:
            flame.messages.show_in_dialog(
                title="FORGE — Collapse Transforms — Error",
                message=f"Unexpected error:\n{tb}",
                type="error",
                buttons=["Ok"],
            )
        except Exception:
            pass


# ========================================================================== #
# Flatten Axes
# ========================================================================== #

_FLATTEN_TITLE = "FORGE — Flatten Axes"


def _get_flattener():
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from axis_flatten import flatten_action_text
    return flatten_action_text


def _flatten_segment(seg, temp_dir):
    """Flatten the axis chains in one segment's Action effect.

    Saves the Action setup, rewrites _action.action, loads it back. If the
    load fails the original setup is written back and reloaded.

    Returns:
        dict with "status" ("ok" | "skipped" | "error"), "reason",
        "merged" (list of "a > b > c" strings) and "notes" (list of str).
    """
    flatten_action_text = _get_flattener()
    action_fx = _extract_effects(seg)["action"]
    if action_fx is None:
        return {"status": "skipped", "reason": "no Action effect"}

    base_path = os.path.join(temp_dir, "action_flatten")
    try:
        action_fx.save_setup(base_path)
    except Exception as exc:
        _flog(f"  save_setup on Action failed: {exc}")
        return {"status": "error", "reason": f"Action save_setup failed: {exc}"}

    action_db_path = os.path.join(base_path + ".action", "_action.action")
    if not os.path.isfile(action_db_path):
        return {"status": "error", "reason": "_action.action not found in saved setup"}

    with open(action_db_path, "r") as f:
        original = f.read()

    try:
        result = flatten_action_text(original)
    except Exception as exc:
        tb = traceback.format_exc()
        _flog(f"  flatten failed: {exc}\n{tb}")
        return {"status": "error", "reason": f"flatten failed: {exc}"}

    for note in result.skipped:
        _flog(f"  left alone: {note}")

    if not result.changed:
        reason = "no axis chains to merge"
        if result.skipped:
            reason += " (" + "; ".join(result.skipped) + ")"
        return {"status": "skipped", "reason": reason}

    merged = []
    for run in result.merged:
        desc = " > ".join(run.names)
        if run.baked_frames:
            desc += f" (baked {run.baked_frames[0]}-{run.baked_frames[1]})"
        merged.append(desc)
        _flog(f"  merged: {desc}")

    with open(action_db_path, "w") as f:
        f.write(result.text)

    try:
        action_fx.load_setup(base_path)
        _flog("  load_setup SUCCESS")
    except Exception as exc:
        tb = traceback.format_exc()
        _flog(f"  load_setup failed, restoring original: {exc}\n{tb}")
        try:
            with open(action_db_path, "w") as f:
                f.write(original)
            action_fx.load_setup(base_path)
            _flog("  original setup restored")
            restored = "original restored"
        except Exception as exc2:
            _flog(f"  RESTORE FAILED: {exc2}")
            restored = f"restore ALSO failed: {exc2}"
        return {"status": "error", "reason": f"load_setup failed ({restored}): {exc}"}

    return {"status": "ok", "merged": merged, "notes": result.skipped}


def _flatten_action(selection):
    """Menu handler: flatten axis chains in the selected segments' Actions."""
    import flame

    _flog("_flatten_action: ENTER")
    try:
        segments = _collect_segments_from_selection(selection)
        with_action = [s for s in segments if _extract_effects(s)["action"] is not None]
        _flog(f"  {len(segments)} segment(s), {len(with_action)} with an Action")

        if not with_action:
            flame.messages.show_in_dialog(
                title=_FLATTEN_TITLE,
                message="None of the selected segments has an Action effect.",
                type="info",
                buttons=["Ok"],
            )
            return

        answer = flame.messages.show_in_dialog(
            title=_FLATTEN_TITLE,
            message=(
                f"Merge each chain of Axis nodes into a single Axis in "
                f"{len(with_action)} Action(s)?\n\n"
                "Chains using shear, expressions, motion paths, look-at or "
                "tracking are left alone. Animated chains are baked to a key "
                "on every frame."
            ),
            type="question",
            buttons=["Flatten"],
            cancel_button="Cancel",
        )
        if answer != "Flatten":
            _flog("  cancelled by user")
            return

        temp_root = tempfile.mkdtemp(prefix="forge_flatten_", dir="/var/tmp")
        lines_ok, lines_skip, errors = [], [], []
        try:
            for index, seg in enumerate(with_action):
                name = _seg_name(seg)
                # Segments often share a name (the same source cut in twice):
                # give each its own folder so setups never mix.
                subdir = os.path.join(temp_root, f"{index:04d}_{_sanitize_name(name)}")
                os.makedirs(subdir)
                _flog(f"  processing: {name}")
                result = _flatten_segment(seg, subdir)
                _flog(f"  result: {result}")
                if result["status"] == "ok":
                    lines_ok.append(f"{name}: " + ", ".join(result["merged"]))
                    lines_ok += [f"    left alone: {note}" for note in result["notes"]]
                elif result["status"] == "skipped":
                    lines_skip.append(f"{name}: {result['reason']}")
                else:
                    errors.append(f"{name}: {result['reason']}")
        finally:
            try:
                shutil.rmtree(temp_root)
            except Exception as exc:
                _flog(f"  cleanup failed: {exc}")

        parts = [f"Flattened:  {len(lines_ok)}", f"Unchanged:  {len(lines_skip)}"]
        if lines_ok:
            parts += ["", "Merged:"] + lines_ok
        if lines_skip:
            parts += ["", "Unchanged:"] + lines_skip
        if errors:
            parts += ["", "Errors:"] + errors
        flame.messages.show_in_dialog(
            title=_FLATTEN_TITLE,
            message="\n".join(parts),
            type="error" if errors else "info",
            buttons=["Ok"],
        )

    except Exception:
        tb = traceback.format_exc()
        _flog(f"_flatten_action EXCEPTION:\n{tb}")
        try:
            flame.messages.show_in_dialog(
                title=f"{_FLATTEN_TITLE} — Error",
                message=f"Unexpected error:\n{tb}",
                type="error",
                buttons=["Ok"],
            )
        except Exception:
            pass


def _sanitize_name(name):
    """Make a string safe to use as a directory name."""
    return "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name)


# ========================================================================== #
# Flame menu registration
# ========================================================================== #

def get_timeline_custom_ui_actions():
    return [
        {"name": "FORGE", "hierarchy": [], "actions": []},
        {
            "name": "Transforms",
            "hierarchy": ["FORGE"],
            "actions": [
                {
                    "name": "Collapse Transforms",
                    "order": 1,
                    "isVisible": _scope_segments,
                    "execute": _collapse_action,
                    "minimumVersion": "2025",
                },
                {
                    "name": "Flatten Axes",
                    "order": 2,
                    "isVisible": _scope_segments,
                    "execute": _flatten_action,
                    "minimumVersion": "2025",
                },
            ],
        },
    ]


def get_media_panel_custom_ui_actions():
    return [
        {"name": "FORGE", "hierarchy": [], "actions": []},
        {
            "name": "Transforms",
            "hierarchy": ["FORGE"],
            "actions": [
                {
                    "name": "Collapse Transforms",
                    "order": 1,
                    "isVisible": _scope_segments,
                    "execute": _collapse_action,
                    "minimumVersion": "2025",
                },
                {
                    "name": "Flatten Axes",
                    "order": 2,
                    "isVisible": _scope_segments,
                    "execute": _flatten_action,
                    "minimumVersion": "2025",
                },
            ],
        },
    ]
