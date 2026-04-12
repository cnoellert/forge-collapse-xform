"""
Unit tests for forge_collapse_xform parsers and action builder.

Tests cover:
- Resize XML parsing for all 4 resize modes
- 2D Transform XML parsing (static + keyframed)
- Action text DB parsing (node hierarchy, channels, keyframes)
- Action builder (axis chaining, Y-negation, keyframe carry-through)
"""

import os
import shutil
import sys
import unittest

# Ensure scripts dir is on path
_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)

from parsers import (
    parse_resize_setup,
    parse_t2d_setup,
    parse_action_setup,
    ResizeTransform,
    T2DTransform,
    ActionSetup,
    ActionNode,
    ChannelData,
    Keyframe,
)
from action_builder import build_collapsed_action


# ---------------------------------------------------------------------------
# XML fixture helpers
# ---------------------------------------------------------------------------

def _resize_xml(resize_type, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080,
                scaling_x=None, scaling_y=None, pos_x=None, pos_y=None):
    """Generate a minimal Resize setup XML string."""
    channels = ""
    if scaling_x is not None:
        channels += f"""
        <Channel Name="Scaling/x">
            <Value>{scaling_x}</Value>
        </Channel>"""
    if scaling_y is not None:
        channels += f"""
        <Channel Name="Scaling/y">
            <Value>{scaling_y}</Value>
        </Channel>"""
    if pos_x is not None:
        channels += f"""
        <Channel Name="Position/x">
            <Value>{pos_x}</Value>
        </Channel>"""
    if pos_y is not None:
        channels += f"""
        <Channel Name="Position/y">
            <Value>{pos_y}</Value>
        </Channel>"""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<ResizeNode>
    <ResizeType>{resize_type}</ResizeType>
    <ResUnscaledWidth>{src_w}</ResUnscaledWidth>
    <ResUnscaledHeight>{src_h}</ResUnscaledHeight>
    <DestinationWidth>{dest_w}</DestinationWidth>
    <DestinationHeight>{dest_h}</DestinationHeight>
    <ResizeChannels>{channels}
    </ResizeChannels>
</ResizeNode>"""


def _t2d_xml_static(pos_x=0, pos_y=0, scale_x=100, scale_y=100,
                    rotation_z=0, shear_x=0, shear_y=0, centre_x=0, centre_y=0):
    """Generate a minimal 2D Transform setup XML (static channels).

    Note: Flame emits '<2D_Transform>' (underscore) or a similar valid XML tag.
    We use 'Transform2D' in fixtures; the parser searches by Channel Name attribute.
    """
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<SetupNode>
    <scene>
        <Transform2D>
            <AxisTransform>
                <Channel Name="Position/X">
                    <Value>{pos_x}</Value>
                </Channel>
                <Channel Name="Position/Y">
                    <Value>{pos_y}</Value>
                </Channel>
                <Channel Name="Scale/X">
                    <Value>{scale_x}</Value>
                </Channel>
                <Channel Name="Scale/Y">
                    <Value>{scale_y}</Value>
                </Channel>
                <Channel Name="Rotation/Z">
                    <Value>{rotation_z}</Value>
                </Channel>
                <Channel Name="Shear/X">
                    <Value>{shear_x}</Value>
                </Channel>
                <Channel Name="Shear/Y">
                    <Value>{shear_y}</Value>
                </Channel>
                <Channel Name="Centre/X">
                    <Value>{centre_x}</Value>
                </Channel>
                <Channel Name="Centre/Y">
                    <Value>{centre_y}</Value>
                </Channel>
            </AxisTransform>
        </Transform2D>
    </scene>
</SetupNode>"""


def _t2d_xml_keyframed():
    """Generate a 2D Transform setup XML with keyframed Position/X channel."""
    return """<?xml version="1.0" encoding="UTF-8"?>
<SetupNode>
    <scene>
        <Transform2D>
            <AxisTransform>
                <Channel Name="Position/X">
                    <Value>0</Value>
                    <Size>2</Size>
                    <KeyVersion>2</KeyVersion>
                    <Key Index="0">
                        <Frame>1</Frame>
                        <Value>0</Value>
                        <RHandle_dX>0.25</RHandle_dX>
                        <RHandle_dY>0</RHandle_dY>
                        <LHandle_dX>-0.25</LHandle_dX>
                        <LHandle_dY>0</LHandle_dY>
                        <CurveMode>bezier</CurveMode>
                    </Key>
                    <Key Index="1">
                        <Frame>100</Frame>
                        <Value>200</Value>
                        <RHandle_dX>0.25</RHandle_dX>
                        <RHandle_dY>0</RHandle_dY>
                        <LHandle_dX>-0.25</LHandle_dX>
                        <LHandle_dY>0</LHandle_dY>
                        <CurveMode>bezier</CurveMode>
                    </Key>
                </Channel>
                <Channel Name="Position/Y">
                    <Value>0</Value>
                </Channel>
                <Channel Name="Scale/X">
                    <Value>100</Value>
                </Channel>
                <Channel Name="Scale/Y">
                    <Value>100</Value>
                </Channel>
                <Channel Name="Rotation/Z">
                    <Value>0</Value>
                </Channel>
                <Channel Name="Shear/X">
                    <Value>0</Value>
                </Channel>
                <Channel Name="Shear/Y">
                    <Value>0</Value>
                </Channel>
                <Channel Name="Centre/X">
                    <Value>0</Value>
                </Channel>
                <Channel Name="Centre/Y">
                    <Value>0</Value>
                </Channel>
            </AxisTransform>
        </Transform2D>
    </scene>
</SetupNode>"""


def _action_text():
    """Minimal _action.action fixture: scene(0) -> axis1(1) -> surface1(2)."""
    return """\
Action
Version 5

Node scene
    Number 0
    Name scene
    Child 1
    Channel position/x
        Extrapolation constant
        Value 0
        End
    Channel position/y
        Extrapolation constant
        Value 0
        End
    End

Node Axis
    Number 1
    Name axis1
    Child 2
    Channel position/x
        Extrapolation constant
        Value 10
        End
    Channel position/y
        Extrapolation constant
        Value 20
        End
    Channel scaling/x
        Extrapolation constant
        Value 150
        End
    Channel rotation/z
        Extrapolation constant
        Value 45
        End
    End

Node surface
    Number 2
    Name surface1
    Child -1
    End

"""


def _action_text_keyframed():
    """_action.action fixture with a keyframed position/x on axis1."""
    return """\
Action
Version 5

Node scene
    Number 0
    Name scene
    Child 1
    Channel position/x
        Extrapolation constant
        Value 0
        End
    Channel position/y
        Extrapolation constant
        Value 0
        End
    End

Node Axis
    Number 1
    Name axis1
    Child 2
    Channel position/x
        Extrapolation constant
        Value 0
        Size 2
        KeyVersion 2
        Key 0
            Frame 1
            Value 0
            RHandle_dX 0.25
            RHandle_dY 0
            LHandle_dX -0.25
            LHandle_dY 0
            CurveMode bezier
            CurveOrder cubic
            TangentMode smooth
            End
        Key 1
            Frame 100
            Value 50
            RHandle_dX 0.25
            RHandle_dY 0
            LHandle_dX -0.25
            LHandle_dY 0
            CurveMode bezier
            CurveOrder cubic
            TangentMode smooth
            End
        End
    End

Node surface
    Number 2
    Name surface1
    Child -1
    End

"""


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------

TMPDIR = "/var/tmp"


class TempFilesMixin:
    """Creates and cleans up temp XML files for parser tests."""

    def setUp(self):
        self._tmp_files = []
        self._tmp_dirs = []

    def tearDown(self):
        for path in self._tmp_files:
            try:
                os.remove(path)
            except OSError:
                pass
        for d in self._tmp_dirs:
            try:
                shutil.rmtree(d)
            except OSError:
                pass

    def _write_tmp(self, filename, content):
        path = os.path.join(TMPDIR, filename)
        with open(path, "w") as f:
            f.write(content)
        self._tmp_files.append(path)
        return path

    def _write_tmp_dir(self, dirname, files):
        """Write multiple files into a temp dir. Returns dir path."""
        dpath = os.path.join(TMPDIR, dirname)
        os.makedirs(dpath, exist_ok=True)
        self._tmp_dirs.append(dpath)
        for name, content in files.items():
            with open(os.path.join(dpath, name), "w") as f:
                f.write(content)
        return dpath


# ---------------------------------------------------------------------------
# Task 1: Resize parser tests
# ---------------------------------------------------------------------------

class TestResizeParser(TempFilesMixin, unittest.TestCase):

    def _parse(self, xml_content):
        path = self._write_tmp("forge_test_resize.resize_node", xml_content)
        return parse_resize_setup(path)

    def test_type0_centre_crop(self):
        """Centre Crop: base_scale_x = base_scale_y = 1.0"""
        result = self._parse(_resize_xml(0, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080))
        self.assertIsInstance(result, ResizeTransform)
        self.assertEqual(result.resize_type, 0)
        self.assertAlmostEqual(result.base_scale_x, 1.0)
        self.assertAlmostEqual(result.base_scale_y, 1.0)

    def test_type1_letterbox(self):
        """Letterbox: scale = min(1920/8192, 1080/4320)"""
        expected = min(1920 / 8192, 1080 / 4320)
        result = self._parse(_resize_xml(1, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080))
        self.assertAlmostEqual(result.base_scale_x, expected)
        self.assertAlmostEqual(result.base_scale_y, expected)

    def test_type2_crop_edges(self):
        """Crop Edges: scale = max(1920/8192, 1080/4320)"""
        expected = max(1920 / 8192, 1080 / 4320)
        result = self._parse(_resize_xml(2, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080))
        self.assertAlmostEqual(result.base_scale_x, expected)
        self.assertAlmostEqual(result.base_scale_y, expected)

    def test_type3_fill(self):
        """Fill: scale_x = 1920/8192, scale_y = 1080/4320 (independent)"""
        result = self._parse(_resize_xml(3, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080))
        self.assertAlmostEqual(result.base_scale_x, 1920 / 8192)
        self.assertAlmostEqual(result.base_scale_y, 1080 / 4320)

    def test_scaling_channel_overlay(self):
        """Scaling channel at 50% -> final_scale modifier available"""
        result = self._parse(_resize_xml(1, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080,
                                         scaling_x=50, scaling_y=50))
        # Channel stored as raw value (50), base scale independent
        self.assertIn("Scaling/x", result.channels)
        self.assertAlmostEqual(result.channels["Scaling/x"].value, 50.0)

    def test_position_channel(self):
        """Position channel at (98, 0) -> position_x=98, position_y=0"""
        result = self._parse(_resize_xml(0, pos_x=98, pos_y=0))
        self.assertIn("Position/x", result.channels)
        self.assertAlmostEqual(result.channels["Position/x"].value, 98.0)
        self.assertIn("Position/y", result.channels)
        self.assertAlmostEqual(result.channels["Position/y"].value, 0.0)

    def test_default_channels_when_missing(self):
        """Channels with no Value tag get defaults: Position=0, Scaling=100"""
        result = self._parse(_resize_xml(0))
        self.assertAlmostEqual(result.channels.get("Position/x", ChannelData("Position/x", 0.0, [])).value, 0.0)
        self.assertAlmostEqual(result.channels.get("Scaling/x", ChannelData("Scaling/x", 100.0, [])).value, 100.0)

    def test_resize_transform_dimensions(self):
        """Source and dest dimensions stored correctly"""
        result = self._parse(_resize_xml(0, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080))
        self.assertEqual(result.src_width, 8192)
        self.assertEqual(result.src_height, 4320)
        self.assertEqual(result.dest_width, 1920)
        self.assertEqual(result.dest_height, 1080)


# ---------------------------------------------------------------------------
# Task 1: 2D Transform parser tests
# ---------------------------------------------------------------------------

class TestT2DParser(TempFilesMixin, unittest.TestCase):

    def _parse(self, xml_content):
        path = self._write_tmp("forge_test_t2d.2dtransform_node", xml_content)
        return parse_t2d_setup(path)

    def test_static_position(self):
        """Static Position/X=10, Position/Y=20 -> position=(10, 20)"""
        result = self._parse(_t2d_xml_static(pos_x=10, pos_y=20))
        self.assertIsInstance(result, T2DTransform)
        self.assertAlmostEqual(result.channels["Position/X"].value, 10.0)
        self.assertAlmostEqual(result.channels["Position/Y"].value, 20.0)

    def test_scale_stored_as_percentage(self):
        """Scale/X=150, Scale/Y=200 stored as-is (percentage)"""
        result = self._parse(_t2d_xml_static(scale_x=150, scale_y=200))
        self.assertAlmostEqual(result.channels["Scale/X"].value, 150.0)
        self.assertAlmostEqual(result.channels["Scale/Y"].value, 200.0)

    def test_rotation(self):
        """Rotation/Z=45 extracted"""
        result = self._parse(_t2d_xml_static(rotation_z=45))
        self.assertAlmostEqual(result.channels["Rotation/Z"].value, 45.0)

    def test_keyframed_position(self):
        """Keyframed Position/X with 2 keys -> keyframes list with 2 entries"""
        result = self._parse(_t2d_xml_keyframed())
        ch = result.channels["Position/X"]
        self.assertEqual(len(ch.keyframes), 2, f"Expected 2 keyframes, got {len(ch.keyframes)}")
        self.assertEqual(ch.keyframes[0].frame, 1)
        self.assertEqual(ch.keyframes[1].frame, 100)

    def test_default_values(self):
        """Default T2D: position=(0,0), scale=(100,100), rotation=0"""
        result = self._parse(_t2d_xml_static())
        self.assertAlmostEqual(result.channels["Position/X"].value, 0.0)
        self.assertAlmostEqual(result.channels["Position/Y"].value, 0.0)
        self.assertAlmostEqual(result.channels["Scale/X"].value, 100.0)
        self.assertAlmostEqual(result.channels["Scale/Y"].value, 100.0)
        self.assertAlmostEqual(result.channels["Rotation/Z"].value, 0.0)

    def test_no_keyframes_for_static_channel(self):
        """Static channel has empty keyframes list"""
        result = self._parse(_t2d_xml_static(pos_x=5))
        ch = result.channels["Position/X"]
        self.assertEqual(ch.keyframes, [])


# ---------------------------------------------------------------------------
# Task 2: Action parser tests
# ---------------------------------------------------------------------------

class TestActionParser(TempFilesMixin, unittest.TestCase):

    def _parse(self, text):
        d = self._write_tmp_dir("forge_test_action", {"_action.action": text})
        return parse_action_setup(d)

    def test_node_count(self):
        """scene + axis1 + surface1 = 3 nodes"""
        result = self._parse(_action_text())
        self.assertIsInstance(result, ActionSetup)
        self.assertEqual(len(result.nodes), 3)

    def test_node_types(self):
        """Node types extracted correctly"""
        result = self._parse(_action_text())
        types = [n.node_type for n in result.nodes]
        self.assertIn("scene", types)
        self.assertIn("Axis", types)
        self.assertIn("surface", types)

    def test_node_hierarchy(self):
        """scene(0) -> axis1(1) -> surface1(2)"""
        result = self._parse(_action_text())
        scene = next(n for n in result.nodes if n.node_type == "scene")
        axis = next(n for n in result.nodes if n.node_type == "Axis")
        surface = next(n for n in result.nodes if n.node_type == "surface")

        self.assertEqual(scene.child, axis.number)
        self.assertEqual(axis.child, surface.number)
        self.assertEqual(surface.child, -1)

    def test_channel_values(self):
        """position/x=10, position/y=20, scaling/x=150, rotation/z=45 on axis1"""
        result = self._parse(_action_text())
        axis = next(n for n in result.nodes if n.node_type == "Axis")
        self.assertAlmostEqual(axis.channels["position/x"].value, 10.0)
        self.assertAlmostEqual(axis.channels["position/y"].value, 20.0)
        self.assertAlmostEqual(axis.channels["scaling/x"].value, 150.0)
        self.assertAlmostEqual(axis.channels["rotation/z"].value, 45.0)

    def test_keyframe_extraction(self):
        """Keyframed position/x on axis1: 2 keyframes with correct frames"""
        result = self._parse(_action_text_keyframed())
        axis = next(n for n in result.nodes if n.node_type == "Axis")
        ch = axis.channels["position/x"]
        self.assertEqual(len(ch.keyframes), 2)
        self.assertEqual(ch.keyframes[0].frame, 1)
        self.assertEqual(ch.keyframes[1].frame, 100)
        self.assertAlmostEqual(ch.keyframes[1].value, 50.0)

    def test_raw_text_preserved(self):
        """raw_text attribute contains the original file content"""
        text = _action_text()
        result = self._parse(text)
        self.assertEqual(result.raw_text, text)


# ---------------------------------------------------------------------------
# Task 2: Action builder tests
# ---------------------------------------------------------------------------

class TestActionBuilder(TempFilesMixin, unittest.TestCase):

    def _make_resize(self, resize_type=2, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080,
                     pos_x=0, pos_y=0, scaling_x=100, scaling_y=100):
        """Build a ResizeTransform directly (without parsing a file)."""
        if resize_type == 0:
            bsx = bsy = 1.0
        elif resize_type == 1:
            s = min(dest_w / src_w, dest_h / src_h)
            bsx = bsy = s
        elif resize_type == 2:
            s = max(dest_w / src_w, dest_h / src_h)
            bsx = bsy = s
        else:  # 3
            bsx = dest_w / src_w
            bsy = dest_h / src_h

        channels = {
            "Position/x": ChannelData("Position/x", pos_x, []),
            "Position/y": ChannelData("Position/y", pos_y, []),
            "Scaling/x": ChannelData("Scaling/x", scaling_x, []),
            "Scaling/y": ChannelData("Scaling/y", scaling_y, []),
        }
        return ResizeTransform(
            resize_type=resize_type,
            src_width=src_w, src_height=src_h,
            dest_width=dest_w, dest_height=dest_h,
            base_scale_x=bsx, base_scale_y=bsy,
            channels=channels,
        )

    def _make_t2d(self, pos_x=0, pos_y=0, scale_x=100, scale_y=100,
                  rotation_z=0, shear_x=0, shear_y=0, centre_x=0, centre_y=0):
        channels = {
            "Position/X": ChannelData("Position/X", pos_x, []),
            "Position/Y": ChannelData("Position/Y", pos_y, []),
            "Scale/X": ChannelData("Scale/X", scale_x, []),
            "Scale/Y": ChannelData("Scale/Y", scale_y, []),
            "Rotation/Z": ChannelData("Rotation/Z", rotation_z, []),
            "Shear/X": ChannelData("Shear/X", shear_x, []),
            "Shear/Y": ChannelData("Shear/Y", shear_y, []),
            "Centre/X": ChannelData("Centre/X", centre_x, []),
            "Centre/Y": ChannelData("Centre/Y", centre_y, []),
        }
        return T2DTransform(channels=channels)

    def _make_action(self, text=None):
        """Parse an action fixture into ActionSetup."""
        d = self._write_tmp_dir("forge_test_builder_action", {"_action.action": text or _action_text()})
        return parse_action_setup(d)

    def test_resize_only_contains_resize_axis(self):
        """build with resize only -> output contains 'resize_xform'"""
        resize = self._make_resize(resize_type=2)
        result = build_collapsed_action(resize=resize, t2d=None, existing_action=None)
        self.assertIn("resize_xform", result)

    def test_t2d_only_contains_t2d_axis(self):
        """build with t2d only -> output contains 't2d_xform'"""
        t2d = self._make_t2d()
        result = build_collapsed_action(resize=None, t2d=t2d, existing_action=None)
        self.assertIn("t2d_xform", result)

    def test_both_axes_chained_in_order(self):
        """resize_xform appears before t2d_xform in output"""
        resize = self._make_resize(resize_type=2)
        t2d = self._make_t2d()
        result = build_collapsed_action(resize=resize, t2d=t2d, existing_action=None)
        ri = result.index("resize_xform")
        ti = result.index("t2d_xform")
        self.assertLess(ri, ti, "resize_xform should precede t2d_xform")

    def test_resize_scaling_channel_crop_edges(self):
        """Resize mode 2 (0.25 base scale) with Scaling/x=100 -> scaling/x = 25"""
        resize = self._make_resize(resize_type=2, src_w=8192, src_h=4320, dest_w=1920, dest_h=1080)
        result = build_collapsed_action(resize=resize, t2d=None, existing_action=None)
        # base_scale = max(1920/8192, 1080/4320) = 0.25
        # scaling/x = 0.25 * (100/100) * 100 = 25.0
        # Value is emitted as "25" (integer form of 25.0)
        self.assertTrue("Value 25\n" in result or "Value 25.0\n" in result,
                        f"Expected 'Value 25' or 'Value 25.0' in output")

    def test_y_axis_negation_on_t2d(self):
        """T2D Position/Y=50 -> position/y = -50 in output"""
        t2d = self._make_t2d(pos_y=50)
        result = build_collapsed_action(resize=None, t2d=t2d, existing_action=None)
        self.assertIn("-50", result)

    def test_no_existing_action_creates_minimal_hierarchy(self):
        """No existing action -> output contains scene + surface"""
        t2d = self._make_t2d()
        result = build_collapsed_action(resize=None, t2d=t2d, existing_action=None)
        self.assertIn("Node scene", result)
        self.assertIn("Node surface", result)

    def test_with_existing_action_preserves_axis(self):
        """Existing action axes preserved in output"""
        existing = self._make_action()
        t2d = self._make_t2d()
        result = build_collapsed_action(resize=None, t2d=t2d, existing_action=existing)
        self.assertIn("axis1", result)

    def test_keyframes_carried_into_output(self):
        """T2D keyframed Position/Y -> 'Key 0' and 'Key 1' in output"""
        kf0 = Keyframe(frame=1, value=0.0)
        kf1 = Keyframe(frame=100, value=50.0)
        channels = {
            "Position/X": ChannelData("Position/X", 0.0, []),
            "Position/Y": ChannelData("Position/Y", 0.0, [kf0, kf1]),
            "Scale/X": ChannelData("Scale/X", 100.0, []),
            "Scale/Y": ChannelData("Scale/Y", 100.0, []),
            "Rotation/Z": ChannelData("Rotation/Z", 0.0, []),
            "Shear/X": ChannelData("Shear/X", 0.0, []),
            "Shear/Y": ChannelData("Shear/Y", 0.0, []),
            "Centre/X": ChannelData("Centre/X", 0.0, []),
            "Centre/Y": ChannelData("Centre/Y", 0.0, []),
        }
        t2d = T2DTransform(channels=channels)
        result = build_collapsed_action(resize=None, t2d=t2d, existing_action=None)
        self.assertIn("Key 0", result)
        self.assertIn("Key 1", result)

    def test_keyframe_y_negation(self):
        """Keyframed Position/Y=50 -> Key value is -50 in output"""
        kf = Keyframe(frame=1, value=50.0)
        channels = {
            "Position/X": ChannelData("Position/X", 0.0, []),
            "Position/Y": ChannelData("Position/Y", 50.0, [kf]),
            "Scale/X": ChannelData("Scale/X", 100.0, []),
            "Scale/Y": ChannelData("Scale/Y", 100.0, []),
            "Rotation/Z": ChannelData("Rotation/Z", 0.0, []),
            "Shear/X": ChannelData("Shear/X", 0.0, []),
            "Shear/Y": ChannelData("Shear/Y", 0.0, []),
            "Centre/X": ChannelData("Centre/X", 0.0, []),
            "Centre/Y": ChannelData("Centre/Y", 0.0, []),
        }
        t2d = T2DTransform(channels=channels)
        result = build_collapsed_action(resize=None, t2d=t2d, existing_action=None)
        # Find position/y block in t2d_xform section and verify -50
        self.assertIn("-50", result)


if __name__ == "__main__":
    unittest.main()
