"""
forge_collapse_xform.axis_flatten
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Flatten linear chains of Axis nodes in an Action setup into single axes.

Pure Python, stdlib only, no Flame imports: safe to unit test.

Entry point:
    flatten_action_text(text) -> FlattenResult

What gets merged
----------------
A *run* is a chain A1 -> A2 -> ... -> An (n >= 2) of Axis nodes where every
axis but the last has exactly one child (the next one), and every axis but
the first has exactly one parent (the previous one). Such a run is replaced
by A1 alone, carrying the combined transform, with An's children re-parented
onto it. A1 keeps its Number, Name, parents and centre (pivot); A2..An are
removed. Node numbers are NOT compacted, so nothing that points at a node by
number has to be rewritten.

Axis maths
----------
Row-vector convention (p' = p . M), Flame frame, in raw channel units:

    M = T(-centre) . S . Rz . Ry . Rx . T(centre) . T(position)

with scaling in percent (100 = identity) and rotation in degrees: Flame
applies an axis's Z rotation first, then Y, then X. A chain composes child
first: world = M_n . ... . M_1 (An is closest to the geometry).

Verified on Flame 2027.1 (2026-12-09) by rendering a two-axis chain and its
flattened single axis and differencing them: identical for chaining, scale
before rotation, centre as rotation and scale pivot on parent and child, and
combined rotations. The rotation order was found the same way: of the six
Euler orders only Z-Y-X rendered identical. (forge-rays' axes.py used
X-Y-Z until b73d78a, which is wrong for an axis rotated about more than one axis.)
Channels this does not model (shear, reference*, offset, lookAt) make an
axis ineligible rather than being guessed at, as do keys whose CurveMode
isn't bezier on a cubic segment (only the bezier reading of handles is
modelled) and an axis with InvertMode or Global switched on.

Node settings
-------------
A2..An are deleted, so anything they carry besides their transform would be
lost: motion blur, visibility (Flags HIDDEN), shadow casting and so on. Two
axes are only merged when every such setting matches; see _node_settings.

The combined linear part is decomposed back into S . Rz . Ry . Rx. That is
only possible when the rows of the 3x3 are orthogonal; a non-uniform scale
under a rotation produces shear, and such a run is skipped with a reason.

Animation
---------
If any channel in a run is keyed, the merged axis is baked with one key per
frame over the span of all the run's keys. Each key is cubic with manual
tangents set from the merged channel's own derivative, so frames in between
(which motion blur samples) follow the chain too: ~1e-4 px at a few degrees a
frame, a few px at 40+ a frame.

Flame keeps a key's handles collinear (it turns the left handle onto the right
handle's slope on load, live 2027.1), so a key has one slope: the first key
takes the outgoing derivative, the last the incoming, and the keys between
take the mean of the two. A corner in a source curve between the ends (a
linear key) is therefore rounded over the frame either side of it. Where a
derivative can't be trusted (near gimbal lock, or an Euler branch flip inside
the step) that side is dropped: the key takes the other side's slope, or the
chord slope if it has none.

A stepped source key (a jump after a CurveOrder constant segment) is baked
as a jump: an extra key _STEP_GAP (0.01 frame) before the step holds the
value from before it, and each key's tangent comes from its own side. Flame
lengthens handles shorter than about 0.001 frame on load (live 2027.1: a
0.00033 handle came back 0.001, which bent the key's slope), so the gap is
0.01, not smaller. Rendered with motion blur against the chain: 9 px over
0.01 for a 0.5 step, 27 px for a 200 step.

Channels that come out constant are written static. Runs with animated
channels that extrapolate non-constantly are skipped: a bake over the key
span would be wrong outside it.
"""

import bisect
import math
import re
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Channel vocabulary
# ---------------------------------------------------------------------------

POSITION = ("position/x", "position/y", "position/z")
ROTATION = ("rotation/x", "rotation/y", "rotation/z")
SCALING = ("scaling/x", "scaling/y", "scaling/z")
CENTRE = ("centre/x", "centre/y", "centre/z")

TRANSFORM_CHANNELS = POSITION + ROTATION + SCALING + CENTRE
WRITTEN_CHANNELS = POSITION + ROTATION + SCALING

_DEFAULTS = {name: 0.0 for name in TRANSFORM_CHANNELS}
_DEFAULTS.update({name: 100.0 for name in SCALING})

# Channels the matrix composition does not model, with their defaults.
# Any non-default value (static or keyed) makes the axis ineligible.
UNMODELED_CHANNELS = {
    "shearing/x": 0.0,
    "shearing/y": 0.0,
    "shearing/z": 0.0,
    "offset": 0.0,
    "lookAt": 0.0,
    "referencePosition/x": 0.0,
    "referencePosition/y": 0.0,
    "referencePosition/z": 0.0,
    "referenceRotation/x": 0.0,
    "referenceRotation/y": 0.0,
    "referenceRotation/z": 0.0,
    "referenceScale/x": 100.0,
    "referenceScale/y": 100.0,
    "referenceScale/z": 100.0,
}

_LINEAR_EXTRAP = frozenset({"linear", "EXTRAP_LINEAR"})

# Node-level lines that identify or place an axis rather than change what it
# renders; every other line must match for two axes to merge.
_IGNORED_NODE_LINES = frozenset({
    "Name", "Number", "Child", "PosX", "PosY", "OutputsSize",
    "IsSoftImported", "ImportPath", "Specifics", "{", "}", "0",
})
# Specifics-level lines that are UI state only.
_IGNORED_SPECIFICS_LINES = frozenset({"Collapsed", "ChannelEnd", "Path"})
# Settings that change the axis maths itself: anything but the default makes
# the axis ineligible.
_REQUIRED_SETTINGS = {"InvertMode": "no", "Global": "no"}

_ORTHO_TOL = 1e-6      # |dot| between normalised rows before we call it shear
_CONST_TOL = 1e-7      # relative tolerance for "this channel is constant"
_GIMBAL_TOL = 1e-7     # |cos(ry)| below this is treated as gimbal lock
# Flame leaves float noise in channels nobody touched (shearing/x of
# -1.5e-05 on an untouched axis in a real Action); below this an unmodeled
# channel still counts as default.
_UNMODELED_TOL = 1e-4


class NotRepresentable(Exception):
    """The combined transform cannot be held by a single Axis."""


# ---------------------------------------------------------------------------
# Parsed structures
# ---------------------------------------------------------------------------

@dataclass
class Key:
    frame: float
    value: float
    r_dx: float = 0.0
    r_dy: float = 0.0
    l_dx: float = 0.0
    l_dy: float = 0.0
    curve_order: str = "cubic"
    curve_mode: str = "bezier"


@dataclass
class Curve:
    name: str
    value: float
    keys: list
    extrapolation: str = "constant"
    has_expression: bool = False
    start: int = 0          # line index of "Channel ..." within the node block
    end: int = 0            # line index of the channel's End within the block
    indent: str = "\t\t"
    _frames: list = field(default=None, repr=False, compare=False)

    def key_frames(self):
        if self._frames is None or len(self._frames) != len(self.keys):
            self._frames = [k.frame for k in self.keys]
        return self._frames


@dataclass
class NodeBlock:
    node_type: str
    start: int              # line index of "Node ..."
    end: int                # line index of the closing "End"
    number: int = -1
    name: str = ""
    children: list = field(default_factory=list)


@dataclass
class AxisInfo:
    node: NodeBlock
    curves: dict            # channel name -> Curve
    reason: str = ""        # non-empty: ineligible, and why
    settings: tuple = ()    # (key, value) node settings that must match to merge


@dataclass
class MergedRun:
    names: list             # axis names, top (scene side) first
    numbers: list
    baked_frames: tuple     # (first, last) or None when static


@dataclass
class FlattenResult:
    text: str
    merged: list            # list of MergedRun
    skipped: list           # list of str reasons (one per refused run/axis)

    @property
    def changed(self):
        return bool(self.merged)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_RE_NODE = re.compile(r"^Node (.+?)\s*$")
_RE_NUMBER = re.compile(r"^\tNumber (-?\d+)\s*$")
_RE_NAME = re.compile(r"^\tName (.*?)\s*$")
_RE_CHILD = re.compile(r"^\tChild (-?\d+)\s*$")
_RE_CHANNEL = re.compile(r"^(\t\t)Channel (\S.*?)\s*$")
_RE_REF_IDX = re.compile(r"^\t+(?:LookAtNodeIdx|TrackingCamera) (-?\d+)\s*$")


def parse_node_blocks(lines):
    """Split an _action.action line list into top-level Node blocks."""
    nodes = []
    i = 0
    n = len(lines)
    while i < n:
        m = _RE_NODE.match(lines[i])
        if not m:
            i += 1
            continue
        block = NodeBlock(node_type=m.group(1), start=i, end=n - 1)
        j = i + 1
        while j < n:
            raw = lines[j].rstrip("\r\n")
            if raw == "End":
                block.end = j
                break
            mm = _RE_NUMBER.match(raw)
            if mm:
                block.number = int(mm.group(1))
            mm = _RE_NAME.match(raw)
            if mm and not block.name:
                block.name = mm.group(1)
            mm = _RE_CHILD.match(raw)
            if mm:
                block.children.append(int(mm.group(1)))
            j += 1
        nodes.append(block)
        i = block.end + 1
    return nodes


def _parse_curves(block_lines):
    """Parse the Specifics channels of one node block (relative indices)."""
    curves = {}
    i = 0
    n = len(block_lines)
    while i < n:
        raw = block_lines[i].rstrip("\r\n")
        m = _RE_CHANNEL.match(raw)
        if not m:
            i += 1
            continue
        indent, name = m.group(1), m.group(2)
        inner = indent + "\t"
        curve = Curve(name=name, value=0.0, keys=[], start=i, indent=indent)
        j = i + 1
        key = None
        while j < n:
            line = block_lines[j].rstrip("\r\n")
            if line == inner + "End":
                break
            s = line.strip()
            if line.startswith(inner + "Key ") and line[len(inner):].startswith("Key "):
                key = Key(frame=0.0, value=0.0)
                curve.keys.append(key)
            elif key is not None and s == "End":
                key = None
            elif key is not None:
                parts = s.split(None, 1)
                if len(parts) == 2:
                    k, v = parts
                    if k == "Frame":
                        key.frame = float(v)
                    elif k == "Value":
                        key.value = float(v)
                    elif k == "RHandle_dX":
                        key.r_dx = float(v)
                    elif k == "RHandle_dY":
                        key.r_dy = float(v)
                    elif k == "LHandle_dX":
                        key.l_dx = float(v)
                    elif k == "LHandle_dY":
                        key.l_dy = float(v)
                    elif k == "CurveOrder":
                        key.curve_order = v.strip()
                    elif k == "CurveMode":
                        key.curve_mode = v.strip()
            elif s.startswith("Extrapolation "):
                curve.extrapolation = s.split(None, 1)[1].strip()
            elif s.startswith("Value "):
                curve.value = float(s.split(None, 1)[1])
            elif s.startswith("Expression"):
                curve.has_expression = True
            j += 1
        curve.end = j
        curves[name] = curve
        i = j + 1
    return curves


def _motion_path_size(block_lines):
    """Number of points on the axis's motion path (0 if none)."""
    for i, raw in enumerate(block_lines):
        if raw.rstrip("\r\n").startswith("\t\tPath "):
            for line in block_lines[i + 1:]:
                s = line.strip()
                if s.startswith("Size "):
                    return int(s.split()[1])
                if s == "End":
                    break
    return 0


# ---------------------------------------------------------------------------
# Curve evaluation (ported from forge_rays/anim.py)
# ---------------------------------------------------------------------------
# Flame key handles are a DIRECTION (slope dy/dx), not an offset. A cubic
# segment's control points sit at 1/3 span along those slopes. The outgoing
# key's CurveOrder governs the segment: cubic | linear | constant.

def eval_curve(curve, frame):
    keys = curve.keys
    if not keys:
        return curve.value
    if len(keys) == 1:
        k = keys[0]
        if curve.extrapolation in _LINEAR_EXTRAP:
            m = (_slope(k.l_dx, k.l_dy) if frame < k.frame
                 else _slope(k.r_dx, k.r_dy))
            return k.value + m * (frame - k.frame)
        return k.value
    if frame <= keys[0].frame:
        k0 = keys[0]
        if curve.extrapolation in _LINEAR_EXTRAP:
            return k0.value + _boundary_slope(k0, keys[1], True) * (frame - k0.frame)
        return k0.value
    if frame >= keys[-1].frame:
        k1 = keys[-1]
        if curve.extrapolation in _LINEAR_EXTRAP:
            return k1.value + _boundary_slope(k1, keys[-2], False) * (frame - k1.frame)
        return k1.value
    # keys[i].frame <= frame < keys[i + 1].frame; bisect_right skips
    # zero-width segments the way a forward scan would.
    i = bisect.bisect_right(curve.key_frames(), frame) - 1
    return _eval_segment(keys[i], keys[i + 1], frame)


def _slope(dx, dy):
    return dy / dx if dx != 0.0 else 0.0


def _boundary_slope(end_key, neighbor, incoming):
    dx = end_key.l_dx if incoming else end_key.r_dx
    dy = end_key.l_dy if incoming else end_key.r_dy
    if dx != 0.0:
        return dy / dx
    span = neighbor.frame - end_key.frame
    return (neighbor.value - end_key.value) / span if span else 0.0


def _eval_segment(k0, k1, frame):
    f0, v0, f1, v1 = k0.frame, k0.value, k1.frame, k1.value
    if f1 <= f0:
        return v1
    if k0.curve_order == "constant":
        return v0
    if k0.curve_order != "cubic":
        return v0 + (frame - f0) / (f1 - f0) * (v1 - v0)
    span = f1 - f0
    m0 = _slope(k0.r_dx, k0.r_dy)
    m1 = _slope(k1.l_dx, k1.l_dy)
    x1 = min(max(f0 + span / 3.0, f0), f1)
    x2 = min(max(f1 - span / 3.0, f0), f1)
    y1 = v0 + m0 * span / 3.0
    y2 = v1 - m1 * span / 3.0
    lo, hi = 0.0, 1.0
    for _ in range(64):
        mid = 0.5 * (lo + hi)
        if _bezier(f0, x1, x2, f1, mid) < frame:
            lo = mid
        else:
            hi = mid
    return _bezier(v0, y1, y2, v1, 0.5 * (lo + hi))


def _bezier(p0, p1, p2, p3, s):
    u = 1.0 - s
    return u * u * u * p0 + 3 * u * u * s * p1 + 3 * u * s * s * p2 + s * s * s * p3


# ---------------------------------------------------------------------------
# Matrix maths (4x4, row-vector)
# ---------------------------------------------------------------------------

def _identity():
    return [[1.0 if r == c else 0.0 for c in range(4)] for r in range(4)]


def _matmul(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)]
            for r in range(4)]


def _translate(x, y, z):
    m = _identity()
    m[3][0], m[3][1], m[3][2] = x, y, z
    return m


def _scale(x, y, z):
    m = _identity()
    m[0][0], m[1][1], m[2][2] = x, y, z
    return m


def _rot_x(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [[1, 0, 0, 0], [0, c, s, 0], [0, -s, c, 0], [0, 0, 0, 1]]


def _rot_y(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [[c, 0, -s, 0], [0, 1, 0, 0], [s, 0, c, 0], [0, 0, 0, 1]]


def _rot_z(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [[c, s, 0, 0], [-s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def axis_matrix(v):
    """Local matrix of one Axis from a dict of channel values."""
    g = lambda name: v.get(name, _DEFAULTS[name])  # noqa: E731
    cx, cy, cz = g("centre/x"), g("centre/y"), g("centre/z")
    m = _identity()
    for op in (
        _translate(-cx, -cy, -cz),
        _scale(g("scaling/x") / 100.0, g("scaling/y") / 100.0, g("scaling/z") / 100.0),
        _rot_z(g("rotation/z")),
        _rot_y(g("rotation/y")),
        _rot_x(g("rotation/x")),
        _translate(cx, cy, cz),
        _translate(g("position/x"), g("position/y"), g("position/z")),
    ):
        m = _matmul(m, op)
    return m


def chain_matrix(values_top_first):
    """World matrix of a chain; values listed scene side first."""
    m = _identity()
    for v in values_top_first:          # M_n . ... . M_1  ==  fold from the top
        m = _matmul(axis_matrix(v), m)
    return m


def _unwrap(angle, ref):
    return angle + 360.0 * round((ref - angle) / 360.0)


def _euler_candidates(r, ref):
    """Rotation (x, y, z) in degrees with Rz.Ry.Rx == r (row-vector), near `ref`.

    In column-vector terms r^T = Rx(a).Ry(b).Rz(g), so with m = r^T:
    sin b = m[0][2], a = atan2(-m[1][2], m[2][2]), g = atan2(-m[0][1], m[0][0]).
    """
    sb = max(-1.0, min(1.0, r[2][0]))
    b = math.asin(sb)
    sols = []
    if abs(math.cos(b)) > _GIMBAL_TOL:
        a = math.atan2(-r[2][1], r[2][2])
        g = math.atan2(-r[1][0], r[0][0])
        sols.append((a, b, g))
        sols.append((a + math.pi, math.pi - b, g + math.pi))
    else:
        # Gimbal lock: only a+g (b = +90) or g-a (b = -90) is defined.
        g = math.radians(ref[2])
        phi = math.atan2(r[0][1], r[1][1])
        a = phi - g if sb > 0 else g - phi
        sols.append((a, b, g))
    out = []
    for sol in sols:
        deg = [math.degrees(x) for x in sol]
        out.append(tuple(_unwrap(d, rf) for d, rf in zip(deg, ref)))
    return out


def decompose(m, centre, ref_rotation):
    """Split a world matrix into one Axis's position/rotation/scaling (S.Rz.Ry.Rx).

    `centre` is kept as the merged axis's pivot; position compensates.
    `ref_rotation` picks between equivalent Euler solutions (continuity).
    """
    lin = [row[:3] for row in m[:3]]
    t = m[3][:3]
    norms = [math.sqrt(sum(x * x for x in row)) for row in lin]
    if min(norms) < 1e-12:
        raise NotRepresentable("a zero scale collapses the chain")
    unit = [[x / n for x in row] for row, n in zip(lin, norms)]
    for i in range(3):
        for j in range(i + 1, 3):
            if abs(sum(unit[i][k] * unit[j][k] for k in range(3))) > _ORTHO_TOL:
                raise NotRepresentable(
                    "the chain produces shear (non-uniform scale under a "
                    "rotation), which one Axis can't hold")
    det = (unit[0][0] * (unit[1][1] * unit[2][2] - unit[1][2] * unit[2][1])
           - unit[0][1] * (unit[1][0] * unit[2][2] - unit[1][2] * unit[2][0])
           + unit[0][2] * (unit[1][0] * unit[2][1] - unit[1][1] * unit[2][0]))
    sign_sets = [(1, 1, 1)] if det > 0 else [(-1, 1, 1), (1, -1, 1), (1, 1, -1)]

    best = None
    for signs in sign_sets:
        rot = [[x * s for x in row] for row, s in zip(unit, signs)]
        scales = [n * s for n, s in zip(norms, signs)]
        for euler in _euler_candidates(rot, ref_rotation):
            dist = sum(abs(e - r) for e, r in zip(euler, ref_rotation))
            if best is None or dist < best[0] - 1e-9:
                best = (dist, euler, scales)
    _, euler, scales = best

    # M = T(-c).L.T(c).T(p)  ->  translation row t = -c.L + c + p
    c_lin = [sum(centre[k] * lin[k][j] for k in range(3)) for j in range(3)]
    pos = [t[j] + c_lin[j] - centre[j] for j in range(3)]

    out = {}
    for name, v in zip(POSITION, pos):
        out[name] = v
    for name, v in zip(ROTATION, euler):
        out[name] = v
    for name, v in zip(SCALING, scales):
        out[name] = v * 100.0
    return out


# ---------------------------------------------------------------------------
# Eligibility and run detection
# ---------------------------------------------------------------------------

def _is_default(curve, default):
    if curve.keys:
        return all(abs(k.value - default) < _UNMODELED_TOL for k in curve.keys)
    return abs(curve.value - default) < _UNMODELED_TOL


def _node_settings(block_lines):
    """Everything an axis carries besides identity, layout and channels.

    The node-level lines (one tab, before Specifics) and the Specifics-level
    lines after the channels (two tabs), as (key, value) pairs in file order.
    Schematic-only flags are dropped from Flags.
    """
    out = []
    in_specifics = after_channels = False
    for raw in block_lines[1:]:
        line = raw.rstrip("\r\n")
        if line.startswith("\tSpecifics"):
            in_specifics = True
            continue
        if in_specifics:
            if line == "\t\tChannelEnd":
                after_channels = True
                continue
            if not after_channels or not line.startswith("\t\t") \
                    or line.startswith("\t\t\t"):
                continue
            ignored = _IGNORED_SPECIFICS_LINES
        else:
            if not line.startswith("\t") or line.startswith("\t\t"):
                continue
            ignored = _IGNORED_NODE_LINES
        parts = line.strip().split(None, 1)
        if not parts or parts[0] in ignored:
            continue
        key, value = parts[0], (parts[1].strip() if len(parts) > 1 else "")
        if key == "Flags":
            value = "&".join(sorted(t for t in value.split("&")
                                    if t and not t.startswith("SCHEMATIC")))
            if not value:
                continue
        out.append((key, value))
    return tuple(out)


def _settings_diff(a, b):
    """Names of the settings that differ between two axes."""
    da, db = dict(a), dict(b)
    keys = [k for k, _ in a] + [k for k, _ in b if k not in da]
    seen = []
    for k in keys:
        if da.get(k) != db.get(k) and k not in seen:
            seen.append(k)
    if not seen and a != b:
        seen.append("settings")
    return seen


def _non_bezier_cubic(curve):
    """A key whose CurveMode isn't bezier and that shapes a cubic segment."""
    keys = curve.keys
    for i, k in enumerate(keys):
        if k.curve_mode == "bezier":
            continue
        outgoing = k.curve_order == "cubic" and i < len(keys) - 1
        incoming = i > 0 and keys[i - 1].curve_order == "cubic"
        if outgoing or incoming:
            return k
    return None


def _axis_info(lines, node, name_refs, number_refs):
    block = lines[node.start:node.end + 1]
    curves = _parse_curves(block)
    settings = _node_settings(block)
    info = AxisInfo(node=node, curves=curves, settings=settings)
    held = dict(settings)

    if any(c.has_expression for c in curves.values()):
        info.reason = "has expressions"
    elif node.name in name_refs:
        info.reason = "is referenced by name elsewhere in the Action"
    elif node.number in number_refs:
        info.reason = "is a look-at or tracking target"
    elif _motion_path_size(block) > 0:
        info.reason = "follows a motion path"
    else:
        for raw in block:
            m = _RE_REF_IDX.match(raw.rstrip("\r\n"))
            if m and int(m.group(1)) >= 0:
                info.reason = "looks at or tracks another node"
                break
    if not info.reason:
        for ch, default in UNMODELED_CHANNELS.items():
            c = curves.get(ch)
            if c is not None and not _is_default(c, default):
                info.reason = f"uses {ch}, which flattening doesn't model"
                break
    if not info.reason:
        for key, default in _REQUIRED_SETTINGS.items():
            if key in held and held[key] != default:
                info.reason = f"has {key} {held[key]}, which flattening doesn't model"
                break
    if not info.reason:
        for ch in TRANSFORM_CHANNELS:
            c = curves.get(ch)
            if c is not None and c.keys and c.extrapolation != "constant":
                info.reason = (f"{ch} extrapolates ({c.extrapolation}) past "
                               "its keys")
                break
            k = _non_bezier_cubic(c) if c is not None else None
            if k is not None:
                info.reason = (f"{ch} has a {k.curve_mode} key at frame "
                               f"{_fmt(k.frame)}, which flattening doesn't model")
                break
    return info


def _references(lines, axis_nodes):
    """Names and numbers of axes that something else in the file points at."""
    numbers = set()
    for raw in lines:
        m = _RE_REF_IDX.match(raw.rstrip("\r\n"))
        if m and int(m.group(1)) >= 0:
            numbers.add(int(m.group(1)))
    names = set()
    text_lines = [raw for raw in lines if not _RE_NAME.match(raw.rstrip("\r\n"))]
    body = "".join(text_lines)
    for node in axis_nodes:
        if node.name and re.search(
                r"(?<![\w.])" + re.escape(node.name) + r"(?![\w])", body):
            names.add(node.name)
    return names, numbers


def find_runs(nodes, eligible, breaks=None):
    """Linear Axis runs of length >= 2 among `eligible` (dict number->info).

    Two linked axes whose node settings differ aren't merged; each such link
    is appended to `breaks` as (parent number, child number) if given.
    """
    parents = {}
    for node in nodes:
        for child in node.children:
            parents.setdefault(child, []).append(node.number)

    def _linked(num):
        node = eligible[num].node
        if len(node.children) != 1:
            return None
        child = node.children[0]
        if child in eligible and parents.get(child) == [num]:
            return child
        return None

    def _next(num):
        child = _linked(num)
        if child is not None and eligible[child].settings == eligible[num].settings:
            return child
        return None

    if breaks is not None:
        for num in sorted(eligible, key=lambda n: eligible[n].node.start):
            child = _linked(num)
            if child is not None and _next(num) is None:
                breaks.append((num, child))

    continuations = set()
    for num in eligible:
        nxt = _next(num)
        if nxt is not None:
            continuations.add(nxt)

    runs = []
    for num in sorted(eligible, key=lambda n: eligible[n].node.start):
        if num in continuations:
            continue
        run = [num]
        nxt = _next(num)
        while nxt is not None and nxt not in run:
            run.append(nxt)
            nxt = _next(nxt)
        if len(run) >= 2:
            runs.append(run)
    return runs


# ---------------------------------------------------------------------------
# Baking
# ---------------------------------------------------------------------------

def _values_at(info, frame):
    return {ch: eval_curve(info.curves[ch], frame) if ch in info.curves
            else _DEFAULTS[ch] for ch in TRANSFORM_CHANNELS}


_SLOPE_EPS = 1e-4       # frames; step for one-sided derivatives at baked keys
_SLOPE_MAX_STEP = 1.0   # a channel moving more than this in one eps step is a branch flip
# Frames; a stepped source key gets a baked key this far before it. Its
# handles are a third of this, and Flame keeps handles >= ~0.001 frame only.
_STEP_GAP = 1e-2


def _decompose_at(infos, frame, ref):
    per_axis = [_values_at(info, frame) for info in infos]
    centre = [per_axis[0][ch] for ch in CENTRE]
    return decompose(chain_matrix(per_axis), centre, ref)


def _steps(infos):
    """Frames where a source channel jumps: the key after a constant segment."""
    out = set()
    for info in infos:
        for ch in TRANSFORM_CHANNELS:
            c = info.curves.get(ch)
            if c is None:
                continue
            for prev, key in zip(c.keys, c.keys[1:]):
                if prev.curve_order == "constant" and key.value != prev.value:
                    out.add(key.frame)
    return sorted(out)


def _one_sided(infos, frame, mid, ref, sign, steps=()):
    """d(channel)/d(frame) on one side of `frame`, or None where it can't be trusted."""
    # A source curve evaluates to the new value at its step frame, so the
    # left probe crosses a step at d when frame - eps < d <= frame, the right
    # one when frame < d <= frame + eps.
    lo, hi = (frame - _SLOPE_EPS, frame) if sign < 0 else (frame, frame + _SLOPE_EPS)
    i = bisect.bisect_right(steps, lo)
    if i < len(steps) and steps[i] <= hi:
        return {ch: None for ch in WRITTEN_CHANNELS}
    try:
        other = _decompose_at(infos, frame + sign * _SLOPE_EPS, ref)
    except NotRepresentable:
        return {ch: None for ch in WRITTEN_CHANNELS}
    out = {}
    for ch in WRITTEN_CHANNELS:
        step = other[ch] - mid[ch]
        out[ch] = None if not math.isfinite(step) or abs(step) > _SLOPE_MAX_STEP \
            else sign * step / _SLOPE_EPS
    return out


def _key_slope(left, right, first, last):
    """One slope for a key: Flame keeps a key's two handles collinear."""
    if first:
        return right
    if last:
        return left
    if left is None or right is None:
        return right if left is None else left
    return 0.5 * (left + right)


def _bake_run(infos):
    """Evaluate a run per frame.

    Returns (frames or None, {channel: [values]}, slopes or None) where slopes is
    {channel: [slope per key]}; a None slope means "use the chord".
    """
    key_frames = [k.frame for info in infos for ch in TRANSFORM_CHANNELS
                  if ch in info.curves for k in info.curves[ch].keys]
    if key_frames:
        first, last = math.floor(min(key_frames)), math.ceil(max(key_frames))
        frames = list(range(int(first), int(last) + 1))
    else:
        frames = [0]

    steps = _steps(infos)
    if key_frames and steps:
        # A cubic can't hold a jump: key both sides of it, _STEP_GAP apart,
        # so the bake steps where the source does instead of over a frame.
        extra = set()
        for d in steps:
            if frames[0] < d <= frames[-1]:
                extra.add(d - _STEP_GAP)
                extra.add(d)
        frames = sorted(set(frames) | extra)

    series = {ch: [] for ch in WRITTEN_CHANNELS}
    slopes = {ch: [] for ch in WRITTEN_CHANNELS}
    ref = None
    for f in frames:
        if ref is None:
            ref = [sum(_values_at(info, f)[ch] for info in infos) for ch in ROTATION]
        out = _decompose_at(infos, f, ref)
        ref = [out[ch] for ch in ROTATION]
        for ch in WRITTEN_CHANNELS:
            series[ch].append(out[ch])
        if key_frames:
            is_first, is_last = f == frames[0], f == frames[-1]
            left = {} if is_first else _one_sided(infos, f, out, ref, -1, steps)
            right = {} if is_last else _one_sided(infos, f, out, ref, +1, steps)
            for ch in WRITTEN_CHANNELS:
                slopes[ch].append(_key_slope(left.get(ch), right.get(ch),
                                             is_first, is_last))
    if not key_frames:
        return None, series, None
    return frames, series, slopes


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _fmt(v):
    if abs(v) < 1e-9:
        return "0"
    if float(v).is_integer() and abs(v) < 1e15:
        return str(int(v))
    return f"{v:.9g}"


def _is_constant(values):
    v0 = values[0]
    return all(abs(v - v0) <= _CONST_TOL * max(1.0, abs(v0)) for v in values)


def render_channel(indent, name, frames, values, slopes=None):
    """Channel block in Flame's text layout (Key at channel-content indent).

    `slopes`, if given, is one slope per key in value-per-frame; a None entry
    falls back to the chord slope through the neighbouring keys.
    """
    inner = indent + "\t"
    out = [f"{indent}Channel {name}\n",
           f"{inner}Extrapolation constant\n",
           f"{inner}Value {_fmt(values[0])}\n"]
    if frames is None or _is_constant(values):
        out.append(f"{inner}Uncollapsed\n")
        out.append(f"{inner}End\n")
        return out

    n = len(frames)
    out.append(f"{inner}Size {n}\n")
    out.append(f"{inner}KeyVersion 2\n")
    for i, (f, v) in enumerate(zip(frames, values)):
        lo, hi = max(i - 1, 0), min(i + 1, n - 1)
        chord = (values[hi] - values[lo]) / (frames[hi] - frames[lo]) if hi != lo else 0.0
        slope = slopes[i] if slopes and slopes[i] is not None else chord
        # Each handle reaches a third of the way to the neighbouring key: one
        # frame apart mostly, _STEP_GAP either side of a step. An end key's
        # outer handle mirrors its inner one.
        r_dx = ((frames[i + 1] - f) if i < n - 1 else (f - frames[i - 1])) / 3.0
        l_dx = ((f - frames[i - 1]) if i > 0 else (frames[1] - f)) / 3.0
        kin = inner + "\t"
        out += [
            f"{inner}Key {i}\n",
            f"{kin}Frame {_fmt(f)}\n",
            f"{kin}Value {_fmt(v)}\n",
            f"{kin}RHandle_dX {_fmt(r_dx)}\n",
            f"{kin}RHandle_dY {_fmt(slope * r_dx)}\n",
            f"{kin}LHandle_dX {_fmt(-l_dx)}\n",
            f"{kin}LHandle_dY {_fmt(-slope * l_dx)}\n",
            f"{kin}CurveMode bezier\n",
            f"{kin}CurveOrder cubic\n",
            # "smooth" makes Flame recompute the handles on load (live,
            # 2027.1); manual with automatic slopes off keeps ours.
            f"{kin}RightAutomaticSlope no\n",
            f"{kin}LeftAutomaticSlope no\n",
            f"{kin}TangentMode manual\n",
            f"{kin}End\n",
        ]
    out.append(f"{inner}End\n")
    return out


def _rewrite_top_block(lines, top, bottom, frames, series, slopes=None):
    block = list(lines[top.node.start:top.node.end + 1])

    # Channels: replace from the bottom of the block up so indices hold.
    targets = sorted((top.curves[ch] for ch in WRITTEN_CHANNELS),
                     key=lambda c: c.start, reverse=True)
    for c in targets:
        block[c.start:c.end + 1] = render_channel(
            c.indent, c.name, frames, series[c.name],
            slopes[c.name] if slopes else None)

    # Children: top takes over the bottom axis's children.
    child_idx = [i for i, raw in enumerate(block) if _RE_CHILD.match(raw.rstrip("\r\n"))]
    new_children = [f"\tChild {c}\n" for c in bottom.node.children]
    if child_idx:
        at = child_idx[0]
        for i in reversed(child_idx):
            del block[i]
    else:
        at = next(i + 1 for i, raw in enumerate(block)
                  if _RE_NUMBER.match(raw.rstrip("\r\n")))
    block[at:at] = new_children
    return block


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def flatten_action_text(text):
    """Merge every linear Axis run in an _action.action text."""
    lines = text.splitlines(keepends=True)
    nodes = parse_node_blocks(lines)
    axis_nodes = [n for n in nodes if n.node_type == "Axis"]
    name_refs, number_refs = _references(lines, axis_nodes)

    axis_numbers = {n.number for n in axis_nodes}
    axis_children = {c for n in axis_nodes for c in n.children}

    eligible = {}
    skipped = []
    for node in axis_nodes:
        info = _axis_info(lines, node, name_refs, number_refs)
        if not info.reason:
            eligible[node.number] = info
        elif axis_numbers.intersection(node.children) or node.number in axis_children:
            # Only worth reporting when it sits in a chain of axes.
            skipped.append(f"{node.name or node.number}: {info.reason}")

    edits = []      # (start, end_inclusive, replacement_lines)
    merged = []
    breaks = []
    runs = find_runs(nodes, eligible, breaks)
    for parent, child in breaks:
        a, b = eligible[parent], eligible[child]
        diff = ", ".join(_settings_diff(a.settings, b.settings))
        skipped.append(f"{a.node.name or parent} > {b.node.name or child}: not "
                       f"merged, their node settings differ ({diff})")
    for run in runs:
        run_infos = [eligible[n] for n in run]
        names = [i.node.name for i in run_infos]
        top, bottom = run_infos[0], run_infos[-1]
        missing = [ch for ch in WRITTEN_CHANNELS if ch not in top.curves]
        if missing:
            skipped.append(f"{' > '.join(names)}: {top.node.name} has no "
                           f"{missing[0]} channel to write")
            continue
        try:
            frames, series, slopes = _bake_run(run_infos)
        except NotRepresentable as exc:
            skipped.append(f"{' > '.join(names)}: {exc}")
            continue

        edits.append((top.node.start, top.node.end,
                      _rewrite_top_block(lines, top, bottom, frames, series, slopes)))
        for info in run_infos[1:]:
            edits.append((info.node.start, info.node.end, []))
        animated = frames and any(not _is_constant(series[ch])
                                  for ch in WRITTEN_CHANNELS)
        merged.append(MergedRun(
            names=names, numbers=list(run),
            baked_frames=(frames[0], frames[-1]) if animated else None))

    for start, end, repl in sorted(edits, key=lambda e: e[0], reverse=True):
        lines[start:end + 1] = repl

    return FlattenResult(text="".join(lines), merged=merged, skipped=skipped)
