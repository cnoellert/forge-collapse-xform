"""
forge_collapse_xform.parsers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Pure-Python parsers for Flame setup files used by Collapse Transforms.

Exported parsers:
    parse_resize_setup(xml_path)    -> ResizeTransform
    parse_t2d_setup(xml_path)       -> T2DTransform
    parse_action_setup(action_dir)  -> ActionSetup

All parsing is done with stdlib only (xml.etree.ElementTree + plain text).
No Flame API imports — safe to run in unit tests.
"""

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Shared data classes
# ---------------------------------------------------------------------------

@dataclass
class Keyframe:
    """A single animation keyframe."""
    frame: int
    value: float
    r_handle_dx: float = 0.0
    r_handle_dy: float = 0.0
    l_handle_dx: float = 0.0
    l_handle_dy: float = 0.0
    curve_mode: str = "bezier"
    curve_order: str = "cubic"
    tangent_mode: str = "smooth"


@dataclass
class ChannelData:
    """A single named channel with either a static value or keyframe list."""
    name: str           # e.g. "position/x", "Scaling/x", "Position/X"
    value: float        # static value (default or from Value tag)
    keyframes: list     # list of Keyframe — empty if static


# ---------------------------------------------------------------------------
# Resize setup data class
# ---------------------------------------------------------------------------

@dataclass
class ResizeTransform:
    """Parsed data from a Flame Resize effect setup file."""
    resize_type: int     # 0=Centre Crop, 1=Letterbox, 2=Crop Edges, 3=Fill
    src_width: int
    src_height: int
    dest_width: int
    dest_height: int
    base_scale_x: float  # computed from mode (see CONTEXT.md)
    base_scale_y: float
    channels: dict       # channel_name -> ChannelData


# ---------------------------------------------------------------------------
# 2D Transform setup data class
# ---------------------------------------------------------------------------

@dataclass
class T2DTransform:
    """Parsed data from a Flame 2D Transform effect setup file."""
    channels: dict       # channel_name -> ChannelData


# ---------------------------------------------------------------------------
# Action setup data classes
# ---------------------------------------------------------------------------

@dataclass
class ActionNode:
    """A single node parsed from an _action.action text DB."""
    number: int
    node_type: str       # "scene", "Axis", "surface"
    name: str
    channels: dict       # channel_name -> ChannelData
    child: int           # child node number, -1 if none


@dataclass
class ActionSetup:
    """Parsed Action setup: node hierarchy + original text."""
    nodes: list          # list of ActionNode
    raw_text: str        # original file content for round-trip


# ---------------------------------------------------------------------------
# Resize parser
# ---------------------------------------------------------------------------

def parse_resize_setup(xml_path: str) -> ResizeTransform:
    """Parse a Flame Resize effect setup file (.resize_node) into ResizeTransform.

    Computes base_scale_x/y from the ResizeType mode:
        0 (Centre Crop): 1.0 / 1.0
        1 (Letterbox):   min(dest_w/src_w, dest_h/src_h) for both axes
        2 (Crop Edges):  max(dest_w/src_w, dest_h/src_h) for both axes
        3 (Fill):        dest_w/src_w / dest_h/src_h (independent)

    Channel defaults (when absent from XML): Position=0, Scaling=100.
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()

    # Fields are under <State>, not directly under <Setup>
    resize_type = int(root.findtext(".//ResizeType", "0"))
    src_w = int(root.findtext(".//ResUnscaledWidth", "1920"))
    src_h = int(root.findtext(".//ResUnscaledHeight", "1080"))
    dest_w = int(root.findtext(".//DestinationWidth", "1920"))
    dest_h = int(root.findtext(".//DestinationHeight", "1080"))

    # Compute base scale from mode
    if resize_type == 0:  # Centre Crop
        base_scale_x = 1.0
        base_scale_y = 1.0
    elif resize_type == 1:  # Letterbox
        s = min(dest_w / src_w, dest_h / src_h)
        base_scale_x = base_scale_y = s
    elif resize_type == 2:  # Crop Edges
        s = max(dest_w / src_w, dest_h / src_h)
        base_scale_x = base_scale_y = s
    else:  # 3 — Fill
        base_scale_x = dest_w / src_w
        base_scale_y = dest_h / src_h

    # Channel defaults
    channel_defaults = {
        "Position/x": 0.0,
        "Position/y": 0.0,
        "Scaling/x": 100.0,
        "Scaling/y": 100.0,
    }

    channels = {name: ChannelData(name, default, [])
                for name, default in channel_defaults.items()}

    # Parse ResizeChannels section (nested under <State>)
    resize_channels = root.find(".//ResizeChannels")
    if resize_channels is not None:
        for ch_elem in resize_channels.findall("Channel"):
            name = ch_elem.get("Name", "")
            if name not in channel_defaults:
                continue
            keyframes = _parse_xml_keyframes(ch_elem)
            if keyframes:
                value = float(ch_elem.findtext("Value", str(channel_defaults[name])))
                channels[name] = ChannelData(name, value, keyframes)
            else:
                value_text = ch_elem.findtext("Value")
                if value_text is not None:
                    channels[name] = ChannelData(name, float(value_text), [])
                # else keep default

    return ResizeTransform(
        resize_type=resize_type,
        src_width=src_w,
        src_height=src_h,
        dest_width=dest_w,
        dest_height=dest_h,
        base_scale_x=base_scale_x,
        base_scale_y=base_scale_y,
        channels=channels,
    )


def _parse_xml_keyframes(channel_elem) -> list:
    """Extract keyframes from an XML Channel element.

    Supports both <Key Index="N"> (attribute-indexed) and sequential <Key> elements.
    Returns list of Keyframe, empty if no Size > 0 or no Key children.
    """
    size_text = channel_elem.findtext("Size")
    if size_text is None or int(size_text) == 0:
        return []

    keyframes = []
    # Keys may be direct children or nested inside <KFrames>
    kframes_elem = channel_elem.find("KFrames")
    key_parent = kframes_elem if kframes_elem is not None else channel_elem
    for key_elem in key_parent.findall("Key"):
        frame = int(key_elem.findtext("Frame", "0"))
        value = float(key_elem.findtext("Value", "0"))
        r_dx = float(key_elem.findtext("RHandle_dX", "0"))
        r_dy = float(key_elem.findtext("RHandle_dY", "0"))
        l_dx = float(key_elem.findtext("LHandle_dX", "0"))
        l_dy = float(key_elem.findtext("LHandle_dY", "0"))
        mode = key_elem.findtext("CurveMode", "bezier")
        order = key_elem.findtext("CurveOrder", "cubic")
        tangent = key_elem.findtext("TangentMode", "smooth")
        keyframes.append(Keyframe(
            frame=frame, value=value,
            r_handle_dx=r_dx, r_handle_dy=r_dy,
            l_handle_dx=l_dx, l_handle_dy=l_dy,
            curve_mode=mode, curve_order=order, tangent_mode=tangent,
        ))
    return keyframes


# ---------------------------------------------------------------------------
# 2D Transform parser
# ---------------------------------------------------------------------------

# Channels to extract from 2D Transform XML (under scene/2D Transform/AxisTransform/)
_T2D_CHANNEL_NAMES = [
    "Position/X", "Position/Y",
    "Scale/X", "Scale/Y",
    "Rotation/Z",
    "Shear/X", "Shear/Y",
    "Centre/X", "Centre/Y",
]

_T2D_DEFAULTS = {
    "Position/X": 0.0, "Position/Y": 0.0,
    "Scale/X": 100.0, "Scale/Y": 100.0,
    "Rotation/Z": 0.0,
    "Shear/X": 0.0, "Shear/Y": 0.0,
    "Centre/X": 0.0, "Centre/Y": 0.0,
}


def parse_t2d_setup(xml_path: str) -> T2DTransform:
    """Parse a Flame 2D Transform effect setup file (.2dtransform_node) into T2DTransform.

    The XML stores channels in individual wrapper elements inside
    <TwoDTransformsState>, e.g.:
        <TwoDTransScaleX>
            <Channel Name="scene/2D Transform/AxisTransform/Scale/X">
                <Value>104</Value>
                ...
            </Channel>
        </TwoDTransScaleX>

    We find all Channel elements in the tree and match by the last two
    path components of their Name attribute (e.g. "Scale/X").
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()

    channels = {name: ChannelData(name, default, [])
                for name, default in _T2D_DEFAULTS.items()}

    # Find all Channel elements anywhere in the tree
    for ch_elem in root.iter("Channel"):
        full_name = ch_elem.get("Name", "")
        # Extract last two path components: "scene/.../Scale/X" -> "Scale/X"
        parts = full_name.split("/")
        if len(parts) >= 2:
            short_name = parts[-2] + "/" + parts[-1]
        else:
            short_name = full_name

        if short_name not in _T2D_DEFAULTS:
            continue

        keyframes = _parse_xml_keyframes(ch_elem)
        if keyframes:
            value = float(ch_elem.findtext("Value", str(_T2D_DEFAULTS[short_name])))
            channels[short_name] = ChannelData(short_name, value, keyframes)
        else:
            value_text = ch_elem.findtext("Value")
            if value_text is not None:
                channels[short_name] = ChannelData(short_name, float(value_text), [])

    return T2DTransform(channels=channels)


# ---------------------------------------------------------------------------
# Action setup parser
# ---------------------------------------------------------------------------

def parse_action_setup(action_dir: str) -> ActionSetup:
    """Parse a Flame Action setup directory into ActionSetup.

    Reads `{action_dir}/_action.action` (text-based node database).
    Returns ActionSetup with list of ActionNode and original raw_text.
    """
    action_file = os.path.join(action_dir, "_action.action")
    with open(action_file, "r") as f:
        raw_text = f.read()

    nodes = _parse_action_text(raw_text)
    return ActionSetup(nodes=nodes, raw_text=raw_text)


def _parse_action_text(text: str) -> list:
    """Parse the text-based _action.action node database into ActionNode list."""
    lines = text.splitlines()
    nodes = []
    i = 0

    while i < len(lines):
        line = lines[i].strip()

        if line.startswith("Node "):
            node_type = line[5:].strip()
            node = _parse_action_node_block(lines, i + 1, node_type)
            nodes.append(node)
            # Advance past the node block
            i = _find_node_end(lines, i + 1) + 1
        else:
            i += 1

    return nodes


def _parse_action_node_block(lines, start, node_type):
    """Parse a single Node block starting at `start` (after the Node line)."""
    number = 0
    name = node_type
    child = -1
    channels = {}

    i = start
    while i < len(lines):
        line = lines[i].strip()

        if line == "End" and _is_node_end(lines, i):
            break
        elif line.startswith("Number "):
            number = int(line[7:].strip())
        elif line.startswith("Name "):
            name = line[5:].strip()
        elif line.startswith("Child "):
            child = int(line[6:].strip())
        elif line.startswith("Channel "):
            ch_name = line[8:].strip()
            ch_data, i = _parse_channel_block(lines, i + 1, ch_name)
            channels[ch_name] = ch_data
            # i now points at the channel's End line; advance past it
            i += 1
            continue
        i += 1

    return ActionNode(
        number=number,
        node_type=node_type,
        name=name,
        channels=channels,
        child=child,
    )


def _parse_channel_block(lines, start, ch_name):
    """Parse a Channel ... End block. Returns (ChannelData, last_line_index)."""
    value = 0.0
    keyframes = []
    size = 0
    i = start

    while i < len(lines):
        line = lines[i].strip()
        if line == "End":
            break
        elif line.startswith("Value "):
            value = float(line[6:].strip())
        elif line.startswith("Size "):
            size = int(line[5:].strip())
        elif line.startswith("Key "):
            kf, i = _parse_key_block(lines, i + 1)
            keyframes.append(kf)
            # i points at the key's End line; advance past it
            i += 1
            continue
        i += 1

    return ChannelData(name=ch_name, value=value, keyframes=keyframes), i


def _parse_key_block(lines, start):
    """Parse a Key ... End block. Returns (Keyframe, last_line_index)."""
    frame = 0
    value = 0.0
    r_dx = 0.0
    r_dy = 0.0
    l_dx = 0.0
    l_dy = 0.0
    curve_mode = "bezier"
    curve_order = "cubic"
    tangent_mode = "smooth"
    i = start

    while i < len(lines):
        line = lines[i].strip()
        if line == "End":
            break
        elif line.startswith("Frame "):
            frame = int(line[6:].strip())
        elif line.startswith("Value "):
            value = float(line[6:].strip())
        elif line.startswith("RHandle_dX "):
            r_dx = float(line[11:].strip())
        elif line.startswith("RHandle_dY "):
            r_dy = float(line[11:].strip())
        elif line.startswith("LHandle_dX "):
            l_dx = float(line[11:].strip())
        elif line.startswith("LHandle_dY "):
            l_dy = float(line[11:].strip())
        elif line.startswith("CurveMode "):
            curve_mode = line[10:].strip()
        elif line.startswith("CurveOrder "):
            curve_order = line[11:].strip()
        elif line.startswith("TangentMode "):
            tangent_mode = line[12:].strip()
        i += 1

    return Keyframe(
        frame=frame, value=value,
        r_handle_dx=r_dx, r_handle_dy=r_dy,
        l_handle_dx=l_dx, l_handle_dy=l_dy,
        curve_mode=curve_mode, curve_order=curve_order, tangent_mode=tangent_mode,
    ), i


def _is_node_end(lines, idx):
    """True if the End at idx is a top-level Node End (no nested context)."""
    # Simple heuristic: the line is just "End" with no extra indentation beyond strip
    return lines[idx].strip() == "End"


def _find_node_end(lines, start):
    """Find the index of the End line that closes the current Node block."""
    depth = 0
    for i in range(start, len(lines)):
        line = lines[i].strip()
        if line in ("Channel", "Node scene", "Node Axis", "Node surface"):
            depth += 1
        if line == "End":
            if depth == 0:
                return i
            depth -= 1
    return len(lines) - 1
