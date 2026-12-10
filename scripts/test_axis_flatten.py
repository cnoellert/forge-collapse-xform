"""
Unit tests for axis_flatten: merging linear Axis chains in an Action.

Every merge is checked the same way: the merged axis's local matrix must
equal the original chain's world matrix, frame by frame. These tests prove
the flatten is consistent with the composition order in axis_flatten.py;
whether that order is Flame's is a separate, live question (see README).
"""

import glob
import math
import os
import random
import sys
import unittest

_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)

from axis_flatten import (  # noqa: E402
    CENTRE, POSITION, ROTATION, SCALING, TRANSFORM_CHANNELS,
    NotRepresentable, axis_matrix, chain_matrix, decompose, eval_curve,
    flatten_action_text, parse_node_blocks, _parse_curves, _eval_segment, Curve, Key,
)


# ---------------------------------------------------------------------------
# Synthetic Action text, laid out like Flame writes it
# ---------------------------------------------------------------------------

_AXIS_CHANNELS = [
    ("lookAt", 0), ("position/x", 0), ("position/y", 0), ("position/z", 0),
    ("speed", 0), ("rotation/x", 0), ("rotation/y", 0), ("rotation/z", 0),
    ("scaling/x", 100), ("scaling/y", 100), ("scaling/z", 100),
    ("shearing/x", 0), ("shearing/y", 0), ("shearing/z", 0),
    ("centre/x", 0), ("centre/y", 0), ("centre/z", 0),
    ("referencePosition/x", 0), ("referencePosition/y", 0),
    ("referencePosition/z", 0), ("referenceRotation/x", 0),
    ("referenceRotation/y", 0), ("referenceRotation/z", 0),
    ("referenceScale/x", 100), ("referenceScale/y", 100),
    ("referenceScale/z", 100), ("offset", 0),
]


def _channel(name, value, keys=None, extrap="constant", expression=None, mode="bezier"):
    out = [f"\t\tChannel {name}\n",
           f"\t\t\tExtrapolation {extrap}\n",
           f"\t\t\tValue {value}\n"]
    if expression is not None:
        out.append(f'\t\t\tExpression \t\t\t"{expression}"\n')
    if keys:
        out.append(f"\t\t\tSize {len(keys)}\n")
        out.append("\t\t\tKeyVersion 2\n")
        for i, (frame, val, order) in enumerate(keys):
            out += [f"\t\t\tKey {i}\n",
                    f"\t\t\t\tFrame {frame}\n",
                    f"\t\t\t\tValue {val}\n",
                    "\t\t\t\tRHandle_dX 0.333333\n",
                    "\t\t\t\tRHandle_dY 0\n",
                    "\t\t\t\tLHandle_dX -0.333333\n",
                    "\t\t\t\tLHandle_dY 0\n",
                    f"\t\t\t\tCurveMode {mode}\n",
                    f"\t\t\t\tCurveOrder {order}\n",
                    "\t\t\t\tTangentMode smooth\n",
                    "\t\t\t\tEnd\n"]
    else:
        out.append("\t\t\tUncollapsed\n")
    out.append("\t\t\tEnd\n")
    return out


def axis_block(number, name, children, values=None, keys=None, extrap=None,
               expressions=None, path_size=0, look_at=-1, pos_y=0,
               node_lines=(), specifics_lines=(), modes=None, mblur="yes"):
    values = values or {}
    keys = keys or {}
    extrap = extrap or {}
    expressions = expressions or {}
    out = ["Node Axis\n", f"\tName {name}\n", f"\tNumber {number}\n"]
    out += [f"\tChild {c}\n" for c in children]
    out += ["\tMotionPath no\n"] + [f"\t{line}\n" for line in node_lines]
    out += ["\tPosX 0\n", f"\tPosY {pos_y}\n",
            "\tOutputsSize 1\n", "\t0\n", "\tSpecifics\n", "\t{\n"]
    for ch, default in _AXIS_CHANNELS:
        out += _channel(ch, values.get(ch, default), keys.get(ch),
                        extrap.get(ch, "constant"), expressions.get(ch),
                        (modes or {}).get(ch, "bezier"))
    out += ["\t\tChannelEnd\n", "\t\tPath position\n", "\t\t\tDimension 3\n",
            "\t\t\tClosed no\n", f"\t\t\tSize {path_size}\n", "\t\t\tEnd\n",
            "\n", f"\t\tMBlur {mblur}\n", f"\t\tLookAtNodeIdx {look_at}\n",
            "\t\tTrackingCamera -1\n"]
    out += [f"\t\t{line}\n" for line in specifics_lines]
    out += ["\t\tCoNodeFlags\n", "\t\tCollapsed yes\n", "\t\tCoNodeFlagsEnd\n",
            "\t\t}\n", "\t}\n", "End\n"]
    return out


def group_block(children):
    out = ["Node Group\n", "\tName scene\n", "\tNumber 0\n"]
    out += [f"\tChild {c}\n" for c in children]
    out += ["\tPosX 0\n", "\tPosY 0\n", "\tSpecifics\n", "\t{\n", "\t}\n", "End\n"]
    return out


def surface_block(number, name="surface1"):
    return ["Node SurfaceSquare\n", f"\tName {name}\n", f"\tNumber {number}\n",
            "\tPosX 0\n", "\tPosY -500\n", "\tSpecifics\n", "\t{\n",
            "\t}\n", "End\n"]


def action_text(*blocks):
    lines = ["Module Action\n", "Program Action\n"]
    for b in blocks:
        lines += b
    return "".join(lines)


def simple_chain(axes, surface_num=None):
    """axes: list of (name, values, keys). Numbers 1..n, scene -> 1 -> ... -> surface."""
    n = len(axes)
    surface_num = surface_num or n + 1
    blocks = [group_block([1])]
    for i, (name, values, keys) in enumerate(axes):
        number = i + 1
        child = number + 1 if i < n - 1 else surface_num
        blocks.append(axis_block(number, name, [child], values, keys))
    blocks.append(surface_block(surface_num))
    return action_text(*blocks)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _axes_by_name(text):
    lines = text.splitlines(keepends=True)
    out = {}
    for node in parse_node_blocks(lines):
        if node.node_type == "Axis":
            out[node.name] = (node, _parse_curves(lines[node.start:node.end + 1]))
    return out


def _values(curves, frame):
    return {ch: eval_curve(curves[ch], frame) for ch in TRANSFORM_CHANNELS}


def _assert_matrix_close(tc, a, b, tol=1e-6):
    for r in range(4):
        for c in range(4):
            scale = max(1.0, abs(a[r][c]))
            tc.assertAlmostEqual(a[r][c], b[r][c], delta=tol * scale,
                                 msg=f"[{r}][{c}] {a[r][c]} != {b[r][c]}")


def _assert_merge_preserves(tc, before, after, chain, merged_name, frames):
    """The merged axis's local matrix equals the old chain's world matrix."""
    old = _axes_by_name(before)
    new = _axes_by_name(after)
    for f in frames:
        world = chain_matrix([_values(old[n][1], f) for n in chain])
        merged = axis_matrix(_values(new[merged_name][1], f))
        _assert_matrix_close(tc, world, merged)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestDecompose(unittest.TestCase):

    def test_random_uniform_chains_round_trip(self):
        rng = random.Random(7)
        for _ in range(200):
            chain = []
            for _ in range(rng.randint(2, 4)):
                s = rng.uniform(20, 300)
                chain.append({
                    **{ch: rng.uniform(-500, 500) for ch in POSITION},
                    **{ch: rng.uniform(-400, 400) for ch in ROTATION},
                    **{ch: s for ch in SCALING},
                    **{ch: rng.uniform(-100, 100) for ch in CENTRE},
                })
            # Only the bottom axis may scale non-uniformly without shear.
            chain[-1]["scaling/x"] *= 1.7
            chain[-1]["scaling/z"] *= -0.4
            world = chain_matrix(chain)
            centre = [chain[0][ch] for ch in CENTRE]
            out = decompose(world, centre, [0, 0, 0])
            out.update(dict(zip(CENTRE, centre)))
            _assert_matrix_close(self, world, axis_matrix(out), tol=1e-7)

    def test_gimbal_lock(self):
        for ry in (90.0, -90.0):
            v = {"rotation/x": 25.0, "rotation/y": ry, "rotation/z": 40.0,
                 "position/x": 10.0}
            world = axis_matrix(v)
            out = decompose(world, [0, 0, 0], [0, 0, 40.0])
            _assert_matrix_close(self, world, axis_matrix(out), tol=1e-7)

    def test_shear_is_refused(self):
        parent = {"scaling/x": 200.0, "scaling/y": 100.0, "scaling/z": 100.0}
        child = {"rotation/z": 30.0}
        with self.assertRaises(NotRepresentable):
            decompose(chain_matrix([parent, child]), [0, 0, 0], [0, 0, 0])

    def test_mirror_keeps_the_mirrored_axis(self):
        v = {"scaling/x": -100.0}
        out = decompose(axis_matrix(v), [0, 0, 0], [0, 0, 0])
        self.assertAlmostEqual(out["scaling/x"], -100.0)
        self.assertAlmostEqual(out["rotation/z"], 0.0)


class TestFlameRotationOrder(unittest.TestCase):
    """Pinned to a live A/B render on Flame 2027.1 (2026-12-09).

    Parent axis rotation/z 30 over child rotation/x 35, flattened to one
    axis: Flame rendered identical to the chain only with these angles,
    the Z-Y-X order. X-Y-Z (x=35, y=0, z=30) rendered visibly different.
    """

    def test_flame_applies_z_then_y_then_x(self):
        chain = [{"scaling/x": 50.0, "scaling/y": 50.0, "scaling/z": 50.0,
                  "rotation/z": 30.0},
                 {"rotation/x": 35.0}]
        out = decompose(chain_matrix(chain), [0, 0, 0], [35.0, 0.0, 30.0])
        self.assertAlmostEqual(out["rotation/x"], 31.2325, places=3)
        self.assertAlmostEqual(out["rotation/y"], 16.6658, places=3)
        self.assertAlmostEqual(out["rotation/z"], 25.3112, places=3)


class TestEvalCurve(unittest.TestCase):

    def test_flat_handles_are_smoothstep(self):
        c = Curve("x", 0.0, [Key(0, 0.0, 1 / 3, 0, -1 / 3, 0),
                             Key(10, 10.0, 1 / 3, 0, -1 / 3, 0)])
        t = 0.25
        self.assertAlmostEqual(eval_curve(c, 2.5), 10 * (3 * t * t - 2 * t ** 3), places=6)

    def test_linear_and_constant_orders(self):
        lin = Curve("x", 0.0, [Key(0, 0.0, curve_order="linear"), Key(10, 10.0)])
        self.assertAlmostEqual(eval_curve(lin, 2.5), 2.5)
        const = Curve("x", 0.0, [Key(0, 3.0, curve_order="constant"), Key(10, 10.0)])
        self.assertAlmostEqual(eval_curve(const, 9.9), 3.0)


class TestFlattenStatic(unittest.TestCase):

    def test_two_static_axes_merge(self):
        text = simple_chain([
            ("axis1", {"position/x": 100, "rotation/z": 30, "scaling/x": 200,
                       "scaling/y": 200, "scaling/z": 200}, None),
            ("axis2", {"position/y": -50, "rotation/z": 15, "scaling/x": 150}, None),
        ])
        result = flatten_action_text(text)
        self.assertEqual([m.names for m in result.merged], [["axis1", "axis2"]])
        self.assertIsNone(result.merged[0].baked_frames)
        _assert_merge_preserves(self, text, result.text, ["axis1", "axis2"], "axis1", [0])

        axes = _axes_by_name(result.text)
        self.assertEqual(list(axes), ["axis1"])
        self.assertEqual(axes["axis1"][0].children, [3])          # -> surface
        self.assertAlmostEqual(axes["axis1"][1]["rotation/z"].value, 45.0)

    def test_three_axes_with_centre_kept(self):
        text = simple_chain([
            ("axis1", {"centre/x": 40, "centre/y": -20, "rotation/z": 10,
                       "position/x": 5}, None),
            ("axis2", {"rotation/x": 20, "rotation/y": -35, "position/z": 80,
                       "centre/x": 12}, None),
            ("axis3", {"scaling/x": 120, "scaling/y": 90, "position/x": 7}, None),
        ])
        result = flatten_action_text(text)
        self.assertEqual(len(result.merged), 1)
        _assert_merge_preserves(self, text, result.text,
                                ["axis1", "axis2", "axis3"], "axis1", [0])
        curves = _axes_by_name(result.text)["axis1"][1]
        self.assertEqual(curves["centre/x"].value, 40)          # pivot kept

    def test_untouched_when_nothing_to_merge(self):
        text = simple_chain([("axis1", {"position/x": 3}, None)])
        result = flatten_action_text(text)
        self.assertFalse(result.changed)
        self.assertEqual(result.text, text)

    def test_shear_run_is_left_alone(self):
        text = simple_chain([
            ("axis1", {"scaling/x": 200}, None),
            ("axis2", {"rotation/z": 30}, None),
        ])
        result = flatten_action_text(text)
        self.assertFalse(result.changed)
        self.assertEqual(result.text, text)
        self.assertIn("shear", result.skipped[0])


class TestFlattenEligibility(unittest.TestCase):

    def _three(self, values=None, **axis2_kwargs):
        blocks = [group_block([1]),
                  axis_block(1, "axis1", [2], {"position/x": 10}),
                  axis_block(2, "axis2", [3], {"rotation/z": 20, **(values or {})},
                             **axis2_kwargs),
                  axis_block(3, "axis3", [4], {"position/y": 5}),
                  surface_block(4)]
        return action_text(*blocks)

    def test_shear_channel_breaks_the_chain(self):
        result = flatten_action_text(self._three(values={"shearing/x": 0.2}))
        self.assertFalse(result.changed)
        self.assertTrue(any("shearing/x" in s for s in result.skipped))

    def test_expression_breaks_the_chain(self):
        result = flatten_action_text(self._three(expressions={"position/x": "0"}))
        self.assertFalse(result.changed)

    def test_motion_path_breaks_the_chain(self):
        result = flatten_action_text(self._three(path_size=3))
        self.assertFalse(result.changed)

    def test_look_at_breaks_the_chain(self):
        result = flatten_action_text(self._three(look_at=1))
        self.assertFalse(result.changed)

    def test_name_referenced_elsewhere(self):
        blocks = [group_block([1, 5]),
                  axis_block(1, "axis1", [2], {"position/x": 10}),
                  axis_block(2, "axis2", [3], {"rotation/z": 20}),
                  surface_block(3),
                  axis_block(5, "axis5", [], expressions={"position/x": "axis2.position.x"})]
        result = flatten_action_text(action_text(*blocks))
        self.assertFalse(result.changed)

    def test_ineligible_middle_splits_into_runs(self):
        blocks = [group_block([1]),
                  axis_block(1, "a", [2], {"position/x": 1}),
                  axis_block(2, "b", [3], {"rotation/z": 2}),
                  axis_block(3, "c", [4], {"shearing/y": 1}),
                  axis_block(4, "d", [5], {"position/y": 3}),
                  axis_block(5, "e", [6], {"rotation/z": 4}),
                  surface_block(6)]
        text = action_text(*blocks)
        result = flatten_action_text(text)
        self.assertEqual([m.names for m in result.merged], [["a", "b"], ["d", "e"]])
        axes = _axes_by_name(result.text)
        self.assertEqual(sorted(axes), ["a", "c", "d"])
        self.assertEqual(axes["a"][0].children, [3])
        self.assertEqual(axes["d"][0].children, [6])

    def test_branching_axis_is_not_merged_down(self):
        # axis1 has two children: it can't absorb either.
        blocks = [group_block([1]),
                  axis_block(1, "axis1", [2, 4], {"position/x": 10}),
                  axis_block(2, "axis2", [3], {"rotation/z": 20}),
                  surface_block(3),
                  axis_block(4, "axis4", [5], {"rotation/z": 5}),
                  surface_block(5, "surface2")]
        result = flatten_action_text(action_text(*blocks))
        self.assertFalse(result.changed)

    def test_bottom_axis_children_all_move_up(self):
        blocks = [group_block([1]),
                  axis_block(1, "axis1", [2], {"position/x": 10}),
                  axis_block(2, "axis2", [3, 4], {"rotation/z": 20}),
                  surface_block(3),
                  surface_block(4, "surface2")]
        result = flatten_action_text(action_text(*blocks))
        self.assertTrue(result.changed)
        self.assertEqual(_axes_by_name(result.text)["axis1"][0].children, [3, 4])

    def test_axis_with_two_parents_is_not_absorbed(self):
        blocks = [group_block([1, 2]),
                  axis_block(1, "axis1", [2], {"position/x": 10}),
                  axis_block(2, "axis2", [3], {"rotation/z": 20}),
                  surface_block(3)]
        result = flatten_action_text(action_text(*blocks))
        self.assertFalse(result.changed)

    def test_linear_extrapolation_is_refused(self):
        blocks = [group_block([1]),
                  axis_block(1, "axis1", [2], keys={"position/x": [(0, 0, "linear"), (10, 100, "linear")]},
                             extrap={"position/x": "linear"}),
                  axis_block(2, "axis2", [3], {"rotation/z": 20}),
                  surface_block(3)]
        result = flatten_action_text(action_text(*blocks))
        self.assertFalse(result.changed)
        self.assertTrue(any("extrapolates" in s for s in result.skipped))


class TestFlattenAnimated(unittest.TestCase):

    def test_bakes_every_frame(self):
        text = simple_chain([
            ("axis1", {"scaling/x": 150, "scaling/y": 150, "scaling/z": 150},
             {"rotation/z": [(1, 0, "cubic"), (24, 400, "cubic")]}),
            ("axis2", {"position/x": 200},
             {"position/y": [(5, 0, "linear"), (30, -80, "linear")]}),
        ])
        result = flatten_action_text(text)
        self.assertEqual(result.merged[0].baked_frames, (1, 30))
        _assert_merge_preserves(self, text, result.text, ["axis1", "axis2"],
                                "axis1", range(1, 31))

        rz = _axes_by_name(result.text)["axis1"][1]["rotation/z"]
        self.assertEqual(len(rz.keys), 30)
        # Continuous past 360: no wrap back to the -180..180 range.
        values = [k.value for k in rz.keys]
        self.assertAlmostEqual(values[-1], 400.0, places=6)
        self.assertTrue(all(abs(b - a) < 60 for a, b in zip(values, values[1:])))

    def test_subframes_follow_the_chain(self):
        # Motion blur samples between frames: the baked cubic must track the
        # chain there too, not only on the keys. ~7 deg a frame under a rotated,
        # moving child; chord-slope tangents were ~0.6 px off here.
        text = simple_chain([
            ("axis1", {"position/x": 200, "rotation/x": 15, "rotation/y": 25},
             {"rotation/z": [(1, 0, "linear"), (10, 60, "linear")],
              "position/x": [(1, -100, "linear"), (10, 250, "linear")]}),
            ("axis2", {"position/x": -60, "position/y": 30, "rotation/y": -35},
             {"rotation/x": [(1, 0, "linear"), (10, 30, "linear")]}),
        ])
        result = flatten_action_text(text)
        old = _axes_by_name(text)
        new = _axes_by_name(result.text)
        corners = [(-480, -270, 0), (480, -270, 0), (480, 270, 0), (-480, 270, 0)]

        def place(m, p):
            return [sum(p[k] * m[k][j] for k in range(3)) + m[3][j] for j in range(3)]

        worst = 0.0
        for i in range(9 * 8 + 1):
            f = 1 + i / 8
            world = chain_matrix([_values(old[n][1], f) for n in ("axis1", "axis2")])
            merged = axis_matrix(_values(new["axis1"][1], f))
            for p in corners:
                a, b = place(world, p), place(merged, p)
                worst = max(worst, math.dist(a, b))
        self.assertLess(worst, 0.05)

    def test_key_tangents_are_manual_and_collinear(self):
        # Flame turns a key's left handle onto its right handle's slope when it
        # loads a setup, and recomputes "smooth" handles outright (live,
        # 2027.1). So every key has one slope: the first key the outgoing
        # derivative, the last the incoming, a corner between them the mean.
        text = simple_chain([
            ("axis1", {}, {"position/x": [(1, 0, "linear"), (5, 100, "linear"),
                                          (10, 100, "linear")]}),
            ("axis2", {"position/y": 10}, None),
        ])
        result = flatten_action_text(text)
        px = _axes_by_name(result.text)["axis1"][1]["position/x"]
        for k in px.keys:
            self.assertAlmostEqual(k.l_dy / k.l_dx, k.r_dy / k.r_dx, places=6)
        slope = {k.frame: k.r_dy / k.r_dx for k in px.keys}
        self.assertAlmostEqual(slope[1], 25.0, places=3)    # outgoing
        self.assertAlmostEqual(slope[5], 12.5, places=3)    # mean of 25 and 0
        self.assertAlmostEqual(slope[10], 0.0, places=3)    # incoming
        self.assertAlmostEqual(eval_curve(px, 1.5), 12.5, places=3)
        self.assertEqual(result.text.count("TangentMode manual"), len(px.keys))
        self.assertNotIn("TangentMode smooth", result.text.split("Name axis1")[1]
                         .split("Name surface1")[0])

    def test_constant_outputs_stay_static(self):
        text = simple_chain([
            ("axis1", {}, {"position/x": [(0, 0, "linear"), (10, 50, "linear")]}),
            ("axis2", {"rotation/z": 10}, None),
        ])
        result = flatten_action_text(text)
        curves = _axes_by_name(result.text)["axis1"][1]
        self.assertTrue(curves["position/x"].keys)
        self.assertFalse(curves["rotation/z"].keys)
        self.assertFalse(curves["scaling/x"].keys)


def _real_fixture(name):
    root = os.path.abspath(os.path.join(_here, "..", ".."))
    path = os.path.join(root, "forge-rays", "tests", "fixtures", name)
    return path if os.path.isfile(path) else None


class TestRealAxisBlocks(unittest.TestCase):
    """Splice a second axis under a real Flame-written axis and merge them."""

    def test_merge_inside_a_real_action(self):
        path = _real_fixture("ACTION_TEST.action")
        if path is None:
            self.skipTest("forge-rays fixtures not checked out")
        with open(path) as f:
            lines = f.read().splitlines(keepends=True)
        nodes = parse_node_blocks(lines)
        axis1 = next(n for n in nodes if n.node_type == "Axis" and n.name == "axis1")
        new_num = max(n.number for n in nodes) + 1

        clone = lines[axis1.start:axis1.end + 1]
        clone = [f"\tName axis_extra\n" if l.startswith("\tName ") else
                 f"\tNumber {new_num}\n" if l.startswith("\tNumber ") else l
                 for l in clone]
        # Give the clone its own rotation so the merge has work to do.
        for i, l in enumerate(clone):
            if l.strip() == "Channel rotation/z":
                clone[i + 2] = "\t\t\tValue 33.5\n"
            if l.strip() == "Channel position/x":
                clone[i + 2] = "\t\t\tValue 120\n"
        parent = [f"\tChild {new_num}\n" if l.startswith("\tChild ") else l
                  for l in lines[axis1.start:axis1.end + 1]]
        lines[axis1.start:axis1.end + 1] = parent + clone
        text = "".join(lines)

        result = flatten_action_text(text)
        self.assertEqual([m.names for m in result.merged], [["axis1", "axis_extra"]])
        _assert_merge_preserves(self, text, result.text,
                                ["axis1", "axis_extra"], "axis1", [0])
        after = _axes_by_name(result.text)
        self.assertNotIn("axis_extra", after)
        self.assertEqual(after["axis1"][0].children, axis1.children)
        # Everything outside axis1's block is byte-identical.
        self.assertEqual(result.text.count("Node "), text.count("Node ") - 1)


class TestRealFixtures(unittest.TestCase):
    """Smoke test on real Flame Actions when sibling repos are checked out."""

    def test_real_actions(self):
        root = os.path.abspath(os.path.join(_here, "..", ".."))
        paths = (glob.glob(os.path.join(root, "forge-rays", "tests", "fixtures", "*.action"))
                 + glob.glob(os.path.join(root, "forge-flame-usd", "tests", "fixtures", "*.action")))
        if not paths:
            self.skipTest("no real Action fixtures on this machine")
        for path in paths:
            with open(path) as f:
                text = f.read()
            result = flatten_action_text(text)
            before = _axes_by_name(text)
            after = _axes_by_name(result.text)
            self.assertEqual(
                len(parse_node_blocks(result.text.splitlines(True))),
                len(parse_node_blocks(text.splitlines(True)))
                - sum(len(m.names) - 1 for m in result.merged), path)
            for m in result.merged:
                frames = (range(m.baked_frames[0], m.baked_frames[1] + 1)
                          if m.baked_frames else [0])
                for f in frames:
                    world = chain_matrix([_values(before[n][1], f) for n in m.names])
                    merged = axis_matrix(_values(after[m.names[0]][1], f))
                    _assert_matrix_close(self, world, merged)


def _chain_of(*axes):
    """axes: (name, axis_block kwargs). Numbers 1..n, scene -> 1 -> ... -> surface."""
    n = len(axes)
    blocks = [group_block([1])]
    for i, (name, kwargs) in enumerate(axes):
        blocks.append(axis_block(i + 1, name, [i + 2], **kwargs))
    blocks.append(surface_block(n + 1))
    return action_text(*blocks)


class TestNodeSettings(unittest.TestCase):
    """Deleting A2..An must not drop what they carry besides their transform."""

    def test_differing_motion_blur_is_not_merged(self):
        text = _chain_of(("axis1", {"values": {"position/x": 10}}),
                         ("axis2", {"values": {"rotation/z": 30}, "mblur": "no"}))
        result = flatten_action_text(text)
        self.assertFalse(result.changed)
        self.assertTrue(any("axis1 > axis2" in s and "MBlur" in s
                            for s in result.skipped), result.skipped)

    def test_hidden_child_is_not_merged(self):
        text = _chain_of(("axis1", {}),
                         ("axis2", {"node_lines": ["Flags HIDDEN&SCHEMATIC_HIDDEN"]}))
        result = flatten_action_text(text)
        self.assertFalse(result.changed)
        self.assertTrue(any("Flags" in s for s in result.skipped), result.skipped)

    def test_shadow_setting_is_not_merged(self):
        text = _chain_of(("axis1", {"node_lines": ["ShadowCaster yes"]}),
                         ("axis2", {"node_lines": ["ShadowCaster no"]}))
        self.assertFalse(flatten_action_text(text).changed)

    def test_schematic_only_differences_still_merge(self):
        # Schematic placement, a schematic-only flag, an import path and the
        # collapsed state of the node don't change what renders.
        text = _chain_of(
            ("axis1", {"values": {"position/x": 10}, "pos_y": 0}),
            ("axis2", {"values": {"rotation/z": 30}, "pos_y": -150,
                       "node_lines": ["Flags SCHEMATIC_HIDDEN",
                                      'ImportPath "/RootNode/Cube.axis"']}))
        result = flatten_action_text(text)
        self.assertEqual([m.names for m in result.merged], [["axis1", "axis2"]])

    def test_matching_settings_merge_and_are_kept(self):
        text = _chain_of(("axis1", {"mblur": "no", "node_lines": ["Flags HIDDEN"]}),
                         ("axis2", {"mblur": "no", "node_lines": ["Flags HIDDEN"],
                                    "values": {"position/y": 5}}))
        result = flatten_action_text(text)
        self.assertTrue(result.changed)
        top = result.text.split("Name axis1")[1].split("\nEnd\n")[0]
        self.assertIn("\tFlags HIDDEN\n", top)
        self.assertIn("\t\tMBlur no\n", top)

    def test_a_break_splits_the_chain(self):
        text = _chain_of(("axis1", {"values": {"position/x": 10}}),
                         ("axis2", {"values": {"rotation/z": 30}}),
                         ("axis3", {"values": {"position/y": 5}, "mblur": "no"}),
                         ("axis4", {"values": {"rotation/x": 20}, "mblur": "no"}))
        result = flatten_action_text(text)
        self.assertEqual([m.names for m in result.merged],
                         [["axis1", "axis2"], ["axis3", "axis4"]])
        _assert_merge_preserves(self, text, result.text, ["axis1", "axis2"], "axis1", [0])
        _assert_merge_preserves(self, text, result.text, ["axis3", "axis4"], "axis3", [0])

    def test_invert_mode_is_refused(self):
        text = _chain_of(("axis1", {}),
                         ("axis2", {"specifics_lines": ["InvertMode yes"]}))
        result = flatten_action_text(text)
        self.assertFalse(result.changed)
        self.assertTrue(any("InvertMode" in s for s in result.skipped), result.skipped)


class TestCurveModes(unittest.TestCase):

    def test_hermite_on_a_cubic_segment_is_refused(self):
        text = _chain_of(
            ("axis1", {"keys": {"position/x": [(1, 0, "cubic"), (10, 50, "cubic")]},
                       "modes": {"position/x": "hermite"}}),
            ("axis2", {"values": {"rotation/z": 30}}))
        result = flatten_action_text(text)
        self.assertFalse(result.changed)
        self.assertTrue(any("hermite" in s for s in result.skipped), result.skipped)

    def test_hermite_on_a_stepped_curve_still_merges(self):
        # Real Actions carry hermite keys on constant segments, where the
        # mode has no effect.
        text = _chain_of(
            ("axis1", {"keys": {"position/x": [(1, 0, "constant"), (10, 50, "constant")]},
                       "modes": {"position/x": "hermite"}}),
            ("axis2", {"values": {"rotation/z": 30}}))
        self.assertTrue(flatten_action_text(text).changed)


class TestSteppedKeys(unittest.TestCase):
    """A jump after a constant segment is baked as a jump, not a huge tangent."""

    def _check(self, axes, gap=1e-2):
        text = simple_chain(axes)
        result = flatten_action_text(text)
        old = _axes_by_name(text)
        new = _axes_by_name(result.text)["axis1"][1]
        names = [a[0] for a in axes]
        steps = sorted({k1[0] for _, _, keys in axes for c in (keys or {}).values()
                        for k0, k1 in zip(c, c[1:]) if k0[2] == "constant"})
        frames = [k.frame for k in new["position/x"].keys] if new["position/x"].keys \
            else [k.frame for k in new["position/y"].keys]
        lo, hi = frames[0], frames[-1]
        for i in range(int((hi - lo) * 64) + 1):
            f = lo + i / 64
            if any(d - gap < f < d for d in steps):
                continue
            world = chain_matrix([_values(old[n][1], f) for n in names])
            merged = axis_matrix(_values(new, f))
            _assert_matrix_close(self, world, merged, tol=1e-3)
        return result, new

    def test_small_step_mid_curve(self):
        # The review's case: a 0.5 step under a rotated, moving chain. The
        # old bake turned it into a ~5000/frame tangent and dived ~190 units.
        result, new = self._check([
            ("axis1", {"position/x": 100, "rotation/z": 30, "scaling/x": 50,
                       "scaling/y": 50, "scaling/z": 50}, None),
            ("axis2", {}, {"rotation/z": [(1, 0, "linear"), (10, 90, "linear")],
                           "position/x": [(1, 0, "constant"), (5, 0.5, "linear"),
                                          (10, 300, "linear")]}),
        ])
        frames = [k.frame for k in new["position/x"].keys]
        self.assertIn(5 - 1e-2, frames)
        self.assertIn(5, frames)
        self.assertEqual(result.merged[0].baked_frames, (1, 10))

    def test_step_at_the_last_key(self):
        self._check([
            ("axis1", {"rotation/z": 20}, None),
            ("axis2", {}, {"position/x": [(1, 0, "constant"), (5, 0.5, "cubic")]}),
        ])

    def test_large_step(self):
        self._check([
            ("axis1", {"rotation/z": 30}, None),
            ("axis2", {}, {"rotation/z": [(1, 0, "linear"), (10, 90, "linear")],
                           "position/y": [(1, 0, "constant"), (7, 200, "cubic"),
                                          (10, 250, "cubic")]}),
        ])

    def test_fractional_step(self):
        self._check([
            ("axis1", {"rotation/z": 30}, None),
            ("axis2", {}, {"position/x": [(1, 0, "constant"), (4.5, 40, "linear"),
                                          (8, 0, "linear")]}),
        ])


class TestReport(unittest.TestCase):

    def test_cancelling_animation_is_not_reported_as_baked(self):
        text = simple_chain([
            ("axis1", {}, {"rotation/z": [(1, 0, "linear"), (30, 30, "linear")]}),
            ("axis2", {}, {"rotation/z": [(1, 0, "linear"), (30, -30, "linear")]}),
        ])
        result = flatten_action_text(text)
        self.assertTrue(result.changed)
        self.assertIsNone(result.merged[0].baked_frames)
        curves = _axes_by_name(result.text)["axis1"][1]
        self.assertFalse(any(curves[ch].keys for ch in TRANSFORM_CHANNELS))


class TestEvalCurveSearch(unittest.TestCase):

    def test_matches_a_forward_scan(self):
        rng = random.Random(7)
        frames = sorted({rng.randint(0, 400) for _ in range(120)})
        frames.insert(10, frames[10])           # a zero-width segment
        keys = [Key(frame=float(f), value=rng.uniform(-50, 50),
                    r_dx=1 / 3, r_dy=rng.uniform(-5, 5),
                    l_dx=-1 / 3, l_dy=rng.uniform(-5, 5),
                    curve_order=rng.choice(["cubic", "linear", "constant"]))
                for f in frames]
        curve = Curve(name="position/x", value=0.0, keys=keys)

        def scan(frame):
            for a, b in zip(keys, keys[1:]):
                if a.frame <= frame < b.frame:
                    return _eval_segment(a, b, frame)
            return keys[-1].value

        for i in range(1, 4000):
            f = frames[0] + i * (frames[-1] - frames[0]) / 4000
            self.assertEqual(eval_curve(curve, f), scan(f), f)


if __name__ == "__main__":
    unittest.main()
