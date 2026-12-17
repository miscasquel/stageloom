"""Layer B: the attribute wire format and the helper round trip."""

import json
import os
import tempfile
import time
import unittest

import bpy
import numpy as np

from stageloom.blender import geometry_io  # noqa: E402
from stageloom.blender.geometry_io import attributes as geometry_attributes  # noqa: E402
from stageloom.core import attributes as attr_mod  # noqa: E402
from harness import free_port, isolate_data_root, pump, start_fake, stop_fake
from stageloom.blender.engine import apply as engine_apply
from stageloom.blender.engine import request as engine_request


def quad_mesh(name="attr-quad"):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
    mesh.update()
    return mesh


class AttributeIOTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)

    def test_round_trip_every_supported_type(self):
        source = quad_mesh("source")
        expected = {}

        # The first colour attribute becomes the active one and travels through
        # mesh.colors; a second one is what the generic path carries.
        native = source.color_attributes.new("Col", "BYTE_COLOR", "CORNER")
        for i, element in enumerate(native.data):
            element.color_srgb = (1.0, 0.0, 0.0, 1.0) if i == 0 else (0.0, 0.0, 0.0, 1.0)
        source.color_attributes.active_color = native

        def add(name, dtype, domain, values):
            attr = source.attributes.new(name, dtype, domain)
            if dtype == "STRING":
                for i, value in enumerate(values):
                    attr.data[i].value = value
            else:
                buf = np.asarray(values, dtype=_buffer_dtype(dtype))
                prop = "vector" if dtype in ("FLOAT_VECTOR", "FLOAT2", "FLOAT4") else (
                    "color" if dtype == "FLOAT_COLOR" else (
                        "color_srgb" if dtype == "BYTE_COLOR" else "value"))
                if dtype == "BYTE_COLOR":
                    attr.data.foreach_set(prop, buf.astype(np.float32) / 255.0)
                else:
                    attr.data.foreach_set(prop, buf)
            expected[name] = (dtype, domain)

        add("weight", "FLOAT", "POINT", [0.5, 1.5, 2.5, 3.5])
        add("panel_id", "INT", "FACE", [7])
        add("flagged", "BOOLEAN", "EDGE", [True, False, True, False])
        add("offset", "FLOAT_VECTOR", "POINT", [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
        add("tint", "FLOAT_COLOR", "POINT", [1, 0, 0, 1, 0, 1, 0, 1, 0, 0, 1, 1, 1, 1, 1, 1])
        add("corner_uv", "FLOAT2", "CORNER", [0, 0, 1, 0, 1, 1, 0, 1])
        add("corner_rgba", "BYTE_COLOR", "CORNER", [255, 0, 0, 255, 0, 255, 0, 255,
                                                    0, 0, 255, 255, 255, 255, 0, 255])
        add("spin", "QUATERNION", "POINT", [1, 0, 0, 0] * 4)
        add("matrix", "FLOAT4X4", "POINT", [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] * 4)
        add("small", "INT8", "POINT", [1, 2, 3, 4])
        add("pair", "INT32_2D", "FACE", [3, 4])
        add("grain", "INT16_2D", "EDGE", [1, 2] * 4)
        add("part", "STRING", "POINT", [b"north", b"east", b"south", b"west"])

        sections, descriptors = geometry_io.mesh_attributes(source)
        # Blender's own flat/smooth shading attribute rides along; it is not
        # part of what this test pins.
        descriptors = [d for d in descriptors if d["name"] != "sharp_face"]
        self.assertEqual(len(descriptors), len(expected))
        by_name = {d["name"]: d for d in descriptors}
        for name, (dtype, domain) in expected.items():
            self.assertIn(name, by_name)
            self.assertEqual(by_name[name]["type"], dtype, name)
            self.assertEqual(by_name[name]["domain"], domain, name)
            self.assertEqual([s[0] for s in sections if s[0] == by_name[name]["section"]],
                             [by_name[name]["section"]])

        # Every section the descriptors name exists, with the declared dtype.
        section_by_name = {s[0]: s for s in sections}
        for descriptor in descriptors:
            section = section_by_name[descriptor["section"]]
            self.assertEqual(section[1], attr_mod.wire_dtype(descriptor["type"]))
            if descriptor.get("offsets"):
                self.assertEqual(section_by_name[descriptor["offsets"]][1], "u32")

        # Write onto a fresh mesh of the same topology and read it back.
        target = quad_mesh("target")
        entries = []
        for descriptor in descriptors:
            values = section_by_name[descriptor["section"]][2]
            offsets = None
            if descriptor.get("offsets"):
                offsets = section_by_name[descriptor["offsets"]][2]
            entries.append((descriptor, values, offsets))
        notes = geometry_io.write_attributes(target, entries)
        self.assertEqual(notes, [])

        for name, (dtype, domain) in expected.items():
            attr = target.attributes.get(name)
            self.assertIsNotNone(attr, name)
            self.assertEqual(attr.data_type, dtype, name)
            self.assertEqual(attr.domain, domain, name)

        self.assertEqual(list(target.attributes["panel_id"].data.values())[0].value, 7)
        self.assertEqual(list(target.attributes["part"].data.values())[3].value, b"west")
        self.assertAlmostEqual(target.attributes["weight"].data[1].value, 1.5, places=6)
        self.assertTrue(target.attributes["flagged"].data[2].value)
        self.assertEqual(
            tuple(round(v, 5) for v in target.attributes["offset"].data[1].vector), (4.0, 5.0, 6.0)
        )

    def test_a_wrong_count_is_dropped_with_a_note(self):
        target = quad_mesh("target")
        descriptor = attr_mod.descriptor("mesh", "too_many", "FACE", "INT", 3, 0)
        notes = geometry_io.write_attributes(
            target, [(descriptor, np.asarray([1, 2, 3], dtype=np.int32), None)]
        )
        self.assertEqual(len(notes), 1)
        self.assertIn("too_many", notes[0])
        self.assertIsNone(target.attributes.get("too_many"))

    def test_malformed_string_offsets_are_skipped_with_a_note(self):
        target = quad_mesh("target")
        bad = attr_mod.descriptor("mesh", "bad_string", "POINT", "STRING", 1, 0)
        notes = geometry_io.write_attributes(target, [(
            bad,
            np.frombuffer(b"abc", dtype=np.uint8),
            np.asarray([4], dtype=np.uint32),
        )])
        self.assertEqual(len(notes), 1)
        self.assertIn("runs past", notes[0])
        self.assertIsNone(target.attributes.get("bad_string"))

    def test_string_offsets_must_cover_the_values_exactly(self):
        target = quad_mesh("target")
        short = attr_mod.descriptor("mesh", "short_string", "POINT", "STRING", 1, 0)
        good = attr_mod.descriptor("mesh", "weight", "POINT", "FLOAT", 4, 1)
        notes = geometry_io.write_attributes(target, [
            (short, np.frombuffer(b"abcd", dtype=np.uint8), np.asarray([2], dtype=np.uint32)),
            (good, np.asarray([1.0, 2.0, 3.0, 4.0], dtype=np.float32), None),
        ])
        self.assertEqual(len(notes), 1)
        self.assertIn("offsets cover", notes[0])
        self.assertIsNone(target.attributes.get("short_string"))
        self.assertIsNotNone(target.attributes.get("weight"))

    def test_native_colour_write_is_always_byte_srgb(self):
        """An existing FLOAT_COLOR channel is replaced by the byte channel; the
        write is sRGB, so the bytes read back exactly."""
        mesh = quad_mesh("float-native")
        old = mesh.color_attributes.new("Col", "FLOAT_COLOR", "POINT")
        for element in old.data:
            element.color = (0.5, 0.25, 1.0, 1.0)
        mesh.color_attributes.active_color = old
        wire = np.array(
            [[0, 64, 128, 255], [255, 32, 0, 128],
             [10, 20, 30, 40], [200, 100, 50, 255]],
            dtype=np.uint8,
        )
        geometry_io.write_colors(mesh, wire)

        attr = mesh.color_attributes[geometry_io.COLOR_ATTRIBUTE]
        self.assertEqual(attr.data_type, "BYTE_COLOR")
        self.assertEqual(attr.domain, "POINT")
        floats = np.empty(len(mesh.vertices) * 4, dtype=np.float32)
        attr.data.foreach_get("color_srgb", floats)
        back = np.clip(
            np.rint(floats * 255.0), 0.0, 255.0
        ).astype(np.uint8).reshape(-1, 4)
        np.testing.assert_array_equal(back, wire)

    def test_generic_float_color_stays_raw_while_native_converts_to_srgb(self):
        """Generic FLOAT_COLOR is raw f32: 0.5 stays 0.5, never sRGB-encoded;
        only the native mesh.colors channel applies the sRGB transfer."""
        mesh = quad_mesh("float-color-space")
        native = mesh.color_attributes.new("Col", "FLOAT_COLOR", "POINT")
        native.data.foreach_set(
            "color", np.full(len(mesh.vertices) * 4, 0.5, dtype=np.float32)
        )
        mesh.color_attributes.active_color = native
        generic = mesh.attributes.new("glow", "FLOAT_COLOR", "POINT")
        generic.data.foreach_set(
            "color", np.full(len(mesh.vertices) * 4, 0.5, dtype=np.float32)
        )
        mesh.update()

        sections, descriptors = geometry_io.mesh_attributes(mesh)
        descriptor = next(d for d in descriptors if d["name"] == "glow")
        self.assertEqual(descriptor["type"], "FLOAT_COLOR")
        by_name = {name: values for name, _dtype, values in sections}
        raw = by_name[descriptor["section"]]
        np.testing.assert_array_equal(raw, np.full(16, 0.5, dtype=np.float32))
        # 0.5 linear encodes to ~0.735 sRGB; the generic value must not.
        self.assertNotAlmostEqual(float(raw[0]), 0.7353569, places=3)

        # The native active FLOAT_COLOR still reads through the sRGB channel.
        native_sections = geometry_io.mesh_to_sections(mesh)
        native_colors = {
            name: values for name, _dtype, values in native_sections
        }["mesh.colors"]
        self.assertEqual(int(native_colors[0, 0]), 188)
        self.assertEqual(int(native_colors[0, 3]), 128)

        # A generic wire value of 0.5 writes Blender's raw color unchanged.
        target = quad_mesh("float-color-space-target")
        notes = geometry_io.write_attributes(
            target, [(descriptor, by_name[descriptor["section"]], None)]
        )
        self.assertEqual(notes, [])
        written = np.empty(16, dtype=np.float32)
        target.attributes["glow"].data.foreach_get("color", written)
        np.testing.assert_array_equal(written, np.full(16, 0.5, dtype=np.float32))

    def test_native_channels_travel_once(self):
        """The active colour attribute and the crease attribute go through
        mesh.colors / the crease sections, never as generic attributes."""
        mesh = quad_mesh("native")
        colors = mesh.color_attributes.new("Col", "BYTE_COLOR", "POINT")
        colors.data[0].color_srgb = (1.0, 0.0, 0.0, 1.0)
        crease = mesh.attributes.new("crease_edge", "FLOAT", "EDGE")
        crease.data[0].value = 1.0

        mesh.update()
        _sections, descriptors = geometry_io.mesh_attributes(mesh)
        names = [d["name"] for d in descriptors]
        self.assertNotIn("Col", names)
        self.assertNotIn("crease_edge", names)

    def test_a_second_color_attribute_travels_generically(self):
        mesh = quad_mesh("extra-color")
        mesh.color_attributes.new("Col", "BYTE_COLOR", "POINT")
        extra = mesh.color_attributes.new("glow", "FLOAT_COLOR", "POINT")
        extra.data[2].color = (1.0, 0.5, 0.0, 1.0)
        mesh.color_attributes.active_color = mesh.color_attributes["Col"]
        mesh.update()

        _sections, descriptors = geometry_io.mesh_attributes(mesh)
        names = [d["name"] for d in descriptors if d["name"] != "sharp_face"]
        self.assertEqual(names, ["glow"])
        self.assertEqual(next(d for d in descriptors if d["name"] == "glow")["type"], "FLOAT_COLOR")

    def test_generic_corner_colour_keeps_variation_while_active_native_folds(self):
        mesh = bpy.data.meshes.new("corner-colour-mixed")
        mesh.from_pydata(
            [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)],
            [],
            [(0, 1, 2), (0, 2, 3)],
        )
        mesh.update()

        native = mesh.color_attributes.new("Col", "BYTE_COLOR", "CORNER")
        for i in range(len(mesh.loops)):
            native.data[i].color_srgb = (1.0, 0.0, 0.0, 1.0)
        # The last loop for vertex 0 wins in the native channel.
        native.data[3].color_srgb = (0.0, 1.0, 0.0, 1.0)
        mesh.color_attributes.active_color = native

        # Loops of the two triangles: (0,1,2) then (0,2,3); each loop has a
        # distinct corner colour, and repeated vertices have different ones.
        corner_bytes = np.array(
            [[255, 0, 0, 255], [0, 255, 0, 255], [0, 0, 255, 255],
             [255, 255, 0, 255], [0, 255, 255, 255], [255, 0, 255, 255]],
            dtype=np.uint8,
        )
        generic = mesh.color_attributes.new("tint", "BYTE_COLOR", "CORNER")
        generic.data.foreach_set(
            "color_srgb", corner_bytes.reshape(-1).astype(np.float32) / 255.0
        )
        mesh.update()

        native_colours = {
            name: values for name, _dtype, values in geometry_io.mesh_to_sections(mesh)
        }["mesh.colors"]
        self.assertEqual(len(native_colours), len(mesh.vertices))
        np.testing.assert_array_equal(native_colours[0], [0, 255, 0, 255])
        np.testing.assert_array_equal(
            native_colours[1:],
            np.tile(np.array([255, 0, 0, 255], dtype=np.uint8), (3, 1)),
        )

        sections, descriptors = geometry_io.mesh_attributes(mesh)
        descriptors = [d for d in descriptors if d["name"] != "sharp_face"]
        self.assertEqual([d["name"] for d in descriptors], ["tint"])
        descriptor = descriptors[0]
        self.assertEqual(descriptor["domain"], "CORNER")
        self.assertEqual(descriptor["type"], "BYTE_COLOR")
        self.assertEqual(descriptor["count"], len(mesh.loops))
        by_name = {name: values for name, _dtype, values in sections}
        np.testing.assert_array_equal(
            by_name[descriptor["section"]].reshape(-1, 4), corner_bytes
        )

        target = bpy.data.meshes.new("corner-colour-mixed-target")
        target.from_pydata(
            [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)],
            [],
            [(0, 1, 2), (0, 2, 3)],
        )
        target.update()
        notes = geometry_io.write_attributes(
            target, [(descriptor, by_name[descriptor["section"]], None)]
        )
        self.assertEqual(notes, [])
        written = target.color_attributes.get("tint")
        self.assertIsNotNone(written)
        self.assertEqual(written.domain, "CORNER")
        self.assertEqual(written.data_type, "BYTE_COLOR")
        floats = np.empty(len(target.loops) * 4, dtype=np.float32)
        written.data.foreach_get("color_srgb", floats)
        back = np.clip(np.rint(floats * 255.0), 0.0, 255.0).astype(np.uint8)
        np.testing.assert_array_equal(back.reshape(-1, 4), corner_bytes)

    def test_every_wire_type_has_a_foreach_spec(self):
        """The wire vocabulary and the Blender foreach table must not drift.

        STRING is the one type with no foreach path: it is read and written
        element by element in the attributes module, so it is intentionally
        absent from ``_FOREACH``.
        """
        self.assertEqual(set(geometry_attributes._FOREACH) | {"STRING"}, set(attr_mod.WIRE_TYPES))


def _buffer_dtype(dtype):
    return {
        "FLOAT": np.float32, "INT": np.int32, "BOOLEAN": np.bool_,
        "FLOAT_VECTOR": np.float32, "FLOAT2": np.float32, "FLOAT4": np.float32,
        "FLOAT_COLOR": np.float32, "BYTE_COLOR": np.uint8,
        "QUATERNION": np.float32, "FLOAT4X4": np.float32, "INT8": np.int8,
        "INT16_2D": np.int32, "INT32_2D": np.int32,
    }[dtype]


class AttributeEngineTests(unittest.TestCase):
    """One stage against fake_gh: attributes leave Blender and come back."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-attr-test-"))
        import stageloom.blender.engine as engine
        import stageloom.blender.helpers as helpers

        cls.engine = engine
        cls.helpers = helpers
        cls.port = free_port()
        cls.report_path = os.path.join(tempfile.gettempdir(), "fake_gh_attr_report.json")
        if os.path.exists(cls.report_path):
            os.remove(cls.report_path)

        bpy.ops.mesh.primitive_cube_add(size=1.0)
        cls.obj = bpy.context.object
        cls.obj.name = "Attributed"
        mesh = cls.obj.data
        panel = mesh.attributes.new("panel_id", "INT", "FACE")
        for i, element in enumerate(panel.data):
            element.value = i + 1
        weight = mesh.attributes.new("load", "FLOAT", "POINT")
        for i, element in enumerate(weight.data):
            element.value = 0.25 * (i + 1)
        part = mesh.attributes.new("part", "STRING", "POINT")
        for i, element in enumerate(part.data):
            element.value = b"piece-%d" % i
        flag = mesh.attributes.new("is_glass", "BOOLEAN", "FACE")
        flag.data[0].value = True

        engine.start_server(cls.port)
        time.sleep(0.5)

        bpy.ops.stageloom.add_stage(label="Attributes")
        cls.stage = cls.obj.gh_stack.stages[0]

        cls.fake = start_fake(
            cls.stage.key, cls.report_path, port=cls.port
        )
        pump(seconds=10.0, until=lambda: cls.stage.state in ("ok", "error"))
        cls.engine.push(cls.obj)
        pump(
            seconds=10.0,
            until=lambda: cls.stage.state == "ok" and cls._applied(),
        )

    @classmethod
    def _applied(cls):
        helper = cls.helpers.helper_for(cls.obj, cls.stage.key, "mesh")
        return helper is not None and helper.data.attributes.get("part") is not None

    @classmethod
    def tearDownClass(cls):
        stop_fake(cls.fake)
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_the_request_carried_the_attributes(self):
        report = json.load(open(self.report_path))
        received = report.get("received_attributes", [])
        self.assertIn("panel_id/FACE/INT", received)
        self.assertIn("load/POINT/FLOAT", received)
        self.assertIn("part/POINT/STRING", received)
        self.assertIn("is_glass/FACE/BOOLEAN", received)

    def test_02_the_response_wrote_them_back(self):
        helper = self.helpers.helper_for(self.obj, self.stage.key, "mesh")
        mesh = helper.data
        self.assertEqual(self.stage.state, "ok", self.stage.error)

        panel = mesh.attributes["panel_id"]
        self.assertEqual(panel.domain, "FACE")
        self.assertEqual(panel.data_type, "INT")
        self.assertEqual([element.value for element in panel.data], [1, 2, 3, 4, 5, 6])

        load = mesh.attributes["load"]
        self.assertEqual(len(load.data), len(mesh.vertices))
        self.assertAlmostEqual(load.data[0].value, 0.25, places=6)

        part = mesh.attributes["part"]
        self.assertEqual(part.data[1].value, b"piece-1")

        glass = mesh.attributes["is_glass"]
        self.assertTrue(glass.data[0].value)

    def test_02b_a_response_without_attributes_clears_them(self):
        # Absent means none: the helper must not keep the previous response's
        # generic attributes or native colour channel.
        from stageloom.blender import helpers

        helper = helpers.helper_for(self.obj, self.stage.key, "mesh")
        mesh = helper.data
        mesh.color_attributes.new("Col", "BYTE_COLOR", "POINT")
        self.assertIsNotNone(mesh.attributes.get("panel_id"))

        sections = {
            name: values
            for name, _dtype, values in geometry_io.mesh_to_sections(self.obj.data)
        }
        engine_apply._apply(self.obj, self.stage, sections, None)

        self.assertIsNone(mesh.attributes.get("panel_id"))
        self.assertIsNone(mesh.attributes.get("part"))
        self.assertIsNone(mesh.color_attributes.get("Col"))

        # A second identical response must not resurrect them.
        engine_apply._apply(self.obj, self.stage, sections, None)
        self.assertIsNone(mesh.attributes.get("panel_id"))
        self.assertIsNone(mesh.color_attributes.get("Col"))

    def test_03_an_attribute_value_change_is_new_geometry(self):
        """Attribute values are part of the geometry hash: editing one makes the
        stage request again instead of reusing the old request id."""

        mesh = quad_mesh("hash-quad")
        attr = mesh.attributes.new("v", "FLOAT", "POINT")
        sections, _descriptors = geometry_io.mesh_attributes(mesh)
        before = engine_request._sections_hash(sections)
        attr.data[0].value = 1.0
        sections, _descriptors = geometry_io.mesh_attributes(mesh)
        self.assertNotEqual(before, engine_request._sections_hash(sections))

    def test_04_float_noise_is_not_a_prefix_change(self):
        """Blender evaluates modifier-generated attribute data with last-bit
        float variation. Canonicalising the f32 attribute payload at the read
        boundary makes that noise the same wire bytes; anything more is a real
        edit."""
        from stageloom.blender.geometry_io import attributes as geometry_attributes
        from stageloom.core import attributes as attr_mod

        vertices = np.array((0.0, 0.0, 0.0), dtype=np.float32).reshape(-1, 3)
        descriptors = [attr_mod.descriptor("mesh", "load", "POINT", "FLOAT", 2, 0)]

        def read(values):
            canonical = geometry_attributes._canonical_f32(
                np.array(values, dtype=np.float32)
            )
            return [
                ("mesh.verts", "f32", vertices),
                ("attr.0.values", "f32", canonical),
            ]

        a = read((0.25, 0.5))

        # Last-bit variation on one attribute value: the same canonical prefix.
        noisy = read((0.25, 0.50000006))
        self.assertEqual(
            engine_request._sections_hash(a, descriptors),
            engine_request._sections_hash(noisy, descriptors),
        )

        # A user-sized edit: a real change.
        edited = read((0.25, 0.5001))
        self.assertNotEqual(
            engine_request._sections_hash(a, descriptors),
            engine_request._sections_hash(edited, descriptors),
        )

        # Positions are never canonicalised or toleranced.
        moved = [
            ("mesh.verts", "f32", np.array((0.0, 0.0, 1e-6), dtype=np.float32).reshape(-1, 3)),
            ("attr.0.values", "f32", a[1][2]),
        ]
        self.assertNotEqual(
            engine_request._sections_hash(a, descriptors),
            engine_request._sections_hash(moved, descriptors),
        )


class AttributeCanonicalizationTests(unittest.TestCase):
    """Generic f32 attributes have one canonical wire form at the read boundary."""

    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)

    def test_01_large_magnitude_change_is_not_missed(self):
        mesh = quad_mesh("large-attr")
        attr = mesh.attributes.new("load", "FLOAT", "POINT")
        old = np.float32(1.0e10)
        changed = np.float32(1.0e10 + 5.0e4)
        self.assertNotEqual(
            int(np.array([old], dtype=np.float32).view(np.uint32)[0]),
            int(np.array([changed], dtype=np.float32).view(np.uint32)[0]),
        )
        # The old rtol=1e-5 comparison accepted this delta as close enough.
        self.assertLess(abs(float(changed) - float(old)), 1.0e-5 * float(old))

        attr.data.foreach_set("value", np.full(4, old, dtype=np.float32))
        mesh.update()
        before, descriptors = geometry_io.mesh_attributes(mesh)
        before_hash = engine_request._sections_hash(before, descriptors)

        attr.data.foreach_set("value", np.full(4, changed, dtype=np.float32))
        mesh.update()
        after, after_descriptors = geometry_io.mesh_attributes(mesh)
        self.assertEqual(descriptors, after_descriptors)
        self.assertNotEqual(
            engine_request._sections_hash(after, after_descriptors), before_hash
        )

    def test_02_nan_payloads_canonicalise_and_finite_changes_move_the_hash(self):
        from stageloom.blender.geometry_io import attributes as geometry_attributes
        from stageloom.core import attributes as attr_mod

        payloads = np.array(
            [0x7FC00000, 0x7FC00001, 0x7F800001, 0xFFC00001], dtype=np.uint32
        )
        canonical = geometry_attributes._canonical_f32(payloads.view(np.float32))
        np.testing.assert_array_equal(
            canonical.view(np.uint32),
            np.full(len(payloads), 0x7FC00000, dtype=np.uint32),
        )

        # Different NaN payloads/signs are one canonical wire value.
        one = [attr_mod.descriptor("mesh", "v", "POINT", "FLOAT", 1, 0)]
        first_nan = [("attr.0.values", "f32", canonical[:1])]
        second_nan = [("attr.0.values", "f32", canonical[1:2])]
        self.assertEqual(
            engine_request._sections_hash(first_nan, one),
            engine_request._sections_hash(second_nan, one),
        )

        # NaN <-> finite is a real change in either direction.
        finite = geometry_attributes._canonical_f32(
            np.array([1.0], dtype=np.float32)
        )
        finite_section = [("attr.0.values", "f32", finite)]
        self.assertNotEqual(
            engine_request._sections_hash(first_nan, one),
            engine_request._sections_hash(finite_section, one),
        )

        # The same canonicalisation runs on the real mesh attribute read path.
        mesh = quad_mesh("nan-attr")
        attr = mesh.attributes.new("v", "FLOAT", "POINT")
        attr.data.foreach_set(
            "value",
            np.array(
                [0x7FC00001, 0xFFC00001, 0x7F800001, 0x3F800000], dtype=np.uint32
            ).view(np.float32),
        )
        mesh.update()
        sections, descriptors = geometry_io.mesh_attributes(mesh)
        descriptor = next(d for d in descriptors if d["name"] == "v")
        values = next(
            values
            for name, _dtype, values in sections
            if name == descriptor["section"]
        )
        np.testing.assert_array_equal(
            values.view(np.uint32)[:3],
            np.full(3, 0x7FC00000, dtype=np.uint32),
        )
        before_hash = engine_request._sections_hash(sections, descriptors)

        attr.data[3].value = 2.0
        mesh.update()
        after, after_descriptors = geometry_io.mesh_attributes(mesh)
        self.assertNotEqual(
            engine_request._sections_hash(after, after_descriptors), before_hash
        )

    def test_03_last_bit_noise_is_stable_and_normal_values_stay_precise(self):
        from stageloom.blender.geometry_io import attributes as geometry_attributes
        from stageloom.core import codec

        mesh = quad_mesh("noise-attr")
        attr = mesh.attributes.new("uv", "FLOAT2", "POINT")
        base = np.array(
            [0.25, 0.5, 1.25, 2.5, -0.75, 0.125, 0.0, 1.0], dtype=np.float32
        )
        attr.data.foreach_set("vector", base)
        mesh.update()
        before, descriptors = geometry_io.mesh_attributes(mesh)
        before_hash = engine_request._sections_hash(before, descriptors)

        noisy = base.copy()
        noisy[1] = np.nextafter(noisy[1], np.float32(np.inf))
        noisy[2] = np.nextafter(noisy[2], np.float32(-np.inf))
        noisy[4] = np.nextafter(noisy[4], np.float32(np.inf))
        noisy[7] = np.nextafter(noisy[7], np.float32(-np.inf))
        attr.data.foreach_set("vector", noisy)
        mesh.update()
        after, after_descriptors = geometry_io.mesh_attributes(mesh)
        self.assertEqual(descriptors, after_descriptors)
        self.assertEqual(
            engine_request._sections_hash(after, after_descriptors), before_hash
        )
        before_attr = next(
            values for name, _dtype, values in before if name == "attr.0.values"
        )
        after_attr = next(
            values for name, _dtype, values in after if name == "attr.0.values"
        )
        self.assertEqual(
            codec.section_bytes("attr.0.values", "f32", before_attr),
            codec.section_bytes("attr.0.values", "f32", after_attr),
        )

        # Normal values lose at most 2^-20 relative precision.
        probe = np.array([0.1, 1.234567, -3.1415927, 1.0e10], dtype=np.float32)
        canonical = geometry_attributes._canonical_f32(probe)
        error = np.abs(
            canonical.astype(np.float64) - probe.astype(np.float64)
        ) / np.abs(probe.astype(np.float64))
        self.assertLessEqual(float(error.max()), 1.0 / (2.0 ** 20) + 1e-15)
        np.testing.assert_array_equal(
            geometry_attributes._canonical_f32(
                np.array([0.25, 0.5], dtype=np.float32)
            ),
            np.array([0.25, 0.5], dtype=np.float32),
        )

    def test_04_hash_matches_the_transmitted_section_bytes(self):
        from stageloom.core import codec, hashing

        mesh = quad_mesh("wire-hash")
        attr = mesh.attributes.new("v", "FLOAT", "POINT")
        attr.data.foreach_set(
            "value",
            np.array([0.1, 1.0e10, 0.50000006, np.nan], dtype=np.float32),
        )
        mesh.update()
        sections, descriptors = geometry_io.mesh_attributes(mesh)
        geom_hash = engine_request._sections_hash(sections, descriptors)
        frame = codec.encode_frame(
            {
                "type": "request",
                "stage": "test",
                "geom": {"mode": "full", "hash": geom_hash},
                "attributes": descriptors,
            },
            sections,
        )
        header_len = int.from_bytes(frame[:4], "little")
        header = json.loads(frame[4 : 4 + header_len].decode("utf-8"))
        body = frame[4 + header_len :]
        transmitted = {}
        offset = 0
        for entry in header.get("sections", []):
            size = entry["bytes"]
            transmitted[entry["name"]] = body[offset : offset + size]
            offset += size
        self.assertEqual(offset, len(body))

        raw = dict(transmitted)
        raw["attr.descriptors"] = codec.canonical_json(descriptors).encode("utf-8")
        self.assertEqual(hashing.geometry_hash(raw), geom_hash)
        for name, dtype, values in sections:
            self.assertEqual(
                transmitted[name], codec.section_bytes(name, dtype, values)
            )
