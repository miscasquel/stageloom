"""Layer B: a same-hash response repairs every channel it owns.

Run with:

    scripts/test-blender

The full apply writes geometry, native colour, creases, generic attributes,
definition helpers and instance row clouds. A repeated response with the same
output hash must reconcile every one of those channels against the helpers
without doing a full rewrite when they are all intact.
"""

import time
import unittest

import bpy
import numpy as np

from stageloom.blender import helpers
from stageloom.core import attributes as attr_mod
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import apply as engine_apply
from stageloom.blender.engine import messages as engine_messages


def _wire_transform(translation):
    matrix = np.eye(4, dtype=np.float32)
    matrix[0, 3], matrix[1, 3], matrix[2, 3] = translation
    return matrix.reshape(-1)


class SameHashRepairTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        ENGINE.clear_runtimes()
        ENGINE.dirty.clear()
        ENGINE.verify.clear()

        bpy.ops.mesh.primitive_cube_add(size=2.0)
        self.obj = bpy.context.object
        self.obj.name = "SameHashRepair"
        bpy.ops.stageloom.add_stage(label="SameHash")
        self.stage = self.obj.gh_stack.stages[0]
        self.record = self.obj.gh_stack
        self.rid = "sha256:same-hash-request"
        self.out_hash = "sha256:same-hash-output"
        self._build_response()
        self._respond()
        self.assertEqual(self.stage.applied_out_hash, self.out_hash)
        self.assertEqual(self.stage.state, "ok", self.stage.error)

    def tearDown(self):
        ENGINE.clear_runtimes()
        ENGINE.dirty.clear()
        ENGINE.verify.clear()

    def _build_response(self):
        quad = np.array(
            [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], dtype=np.float32
        )
        sections = {
            "mesh.verts": quad,
            "mesh.face_counts": np.array([4], dtype=np.uint32),
            "mesh.face_indices": np.array([0, 1, 2, 3], dtype=np.uint32),
            "mesh.colors": np.array(
                [[255, 0, 0, 255]] * 4, dtype=np.uint8
            ),
            "mesh.crease_edges": np.array([[0, 1]], dtype=np.uint32),
            "mesh.crease_values": np.array([0.75], dtype=np.float32),
            "attr.0.values": np.array([0.0, 1.0, 2.0, 3.0], dtype=np.float32),
            "pts.positions": np.array(
                [(0, 0, 0), (1, 0, 0), (2, 0, 0)], dtype=np.float32
            ),
            "pts.radii": np.array([0.01, 0.02, 0.03], dtype=np.float32),
            "pts.colors": np.array(
                [[0, 255, 0, 255]] * 3, dtype=np.uint8
            ),
            "attr.1.values": np.array([10.0, 20.0, 30.0], dtype=np.float32),
            "crv.points": np.array(
                [[0, 0, 0, 1], [1, 0, 0, 1]], dtype=np.float32
            ),
            "crv.counts": np.array([2], dtype=np.uint32),
            "crv.types": np.array([0], dtype=np.uint8),
            "crv.orders": np.array([0], dtype=np.uint8),
            "crv.knots_mode": np.array([0], dtype=np.uint8),
            "crv.cyclic": np.array([0], dtype=np.uint8),
            "idef.0.mesh.verts": quad + np.float32(2.0),
            "idef.0.mesh.face_counts": np.array([4], dtype=np.uint32),
            "idef.0.mesh.face_indices": np.array([0, 1, 2, 3], dtype=np.uint32),
            "idef.0.mesh.colors": np.array(
                [[0, 0, 255, 255]] * 4, dtype=np.uint8
            ),
            "idef.0.mesh.crease_edges": np.array([[0, 1]], dtype=np.uint32),
            "idef.0.mesh.crease_values": np.array([0.5], dtype=np.float32),
            "idef.0.attr.2.values": np.array(
                [5.0, 6.0, 7.0, 8.0], dtype=np.float32
            ),
            "idef.1.mesh.verts": quad + np.float32(5.0),
            "idef.1.mesh.face_counts": np.array([4], dtype=np.uint32),
            "idef.1.mesh.face_indices": np.array([0, 1, 2, 3], dtype=np.uint32),
            "idef.0.inst.ref_def": np.array([1], dtype=np.uint32),
            "idef.0.inst.transforms": _wire_transform((0, 0, 1)),
            "inst.ref_def": np.array([0, 0], dtype=np.uint32),
            "inst.transforms": np.concatenate([
                _wire_transform((0, 0, 0)),
                _wire_transform((3, 0, 0)),
            ]),
        }
        self.sections = sections
        self.attributes = [
            attr_mod.descriptor("mesh", "load", "POINT", "FLOAT", 4, 0),
            attr_mod.descriptor("pts", "ptag", "POINT", "FLOAT", 3, 1),
            attr_mod.descriptor(
                "mesh", "def_load", "POINT", "FLOAT", 4, 2,
                prefix="idef.0.", definition=0,
            ),
        ]
        self.definitions = [{"name": "Parent"}, {"name": "Child"}]

    def _respond(self):
        self.stage.frozen = False
        self.stage.enabled = True
        self.stage.state = "waiting"
        self.stage.rid = self.rid
        key = (self.record.stack_id, self.stage.key)
        ENGINE.runtime(*key).pending = {self.rid: time.monotonic()}
        engine_messages._handle_response(
            {
                "type": "response",
                "stage": self.stage.key,
                "rid": self.rid,
                "status": "ok",
                "out_hash": self.out_hash,
                "warnings": [],
                "attributes": self.attributes,
                "definitions": self.definitions,
            },
            self.sections,
        )
        self.assertEqual(self.stage.state, "ok", self.stage.error)

    def _repair_count(self):
        return ENGINE.stats()["applies"]

    def _assert_repairs(self, action, check):
        applies = self._repair_count()
        action()
        self.assertTrue(
            engine_apply._needs_repair(
                self.obj, self.stage, self.sections,
                self.attributes, self.definitions,
            ),
            "a deleted channel was not reported as needing repair",
        )
        self._respond()
        self.assertEqual(
            self._repair_count(), applies + 1,
            "the same-hash response did not apply a repair",
        )
        check()

    def _base_helper(self, kind="mesh"):
        helper = helpers.helper_for(self.obj, self.stage.key, kind)
        self.assertIsNotNone(helper, "the %s helper is missing" % kind)
        return helper

    def _definition_helper(self, index, kind="mesh"):
        helper = bpy.data.objects.get(
            helpers.definition_name(self.obj, self.stage.key, index, kind)
        )
        self.assertIsNotNone(helper, "definition %d has no %s helper" % (index, kind))
        return helper

    def _values(self, attr, prop, count):
        values = np.empty(count, dtype=np.float32)
        attr.data.foreach_get(prop, values)
        return values

    def test_01_an_intact_response_rewrites_nothing(self):
        applies = ENGINE.stats()["applies"]
        tags = ENGINE.stats()["tags"]
        self._respond()
        self.assertEqual(ENGINE.stats()["applies"], applies)
        self.assertEqual(ENGINE.stats()["tags"], tags)

    def test_02_deleted_geometry_is_restored(self):
        def clear_mesh():
            self._base_helper("mesh").data.clear_geometry()

        def check_mesh():
            mesh = self._base_helper("mesh").data
            self.assertEqual((len(mesh.vertices), len(mesh.polygons)), (4, 1))

        self._assert_repairs(clear_mesh, check_mesh)

        def clear_points():
            self._base_helper("points").data.resize(0)

        def check_points():
            self.assertEqual(len(self._base_helper("points").data.points), 3)

        self._assert_repairs(clear_points, check_points)

        def clear_curves():
            self._base_helper("curves").data.splines.clear()

        def check_curves():
            self.assertEqual(len(self._base_helper("curves").data.splines), 1)

        self._assert_repairs(clear_curves, check_curves)

        def clear_definition():
            self._definition_helper(0).data.clear_geometry()

        def check_definition():
            mesh = self._definition_helper(0).data
            self.assertEqual((len(mesh.vertices), len(mesh.polygons)), (4, 1))

        self._assert_repairs(clear_definition, check_definition)

    def test_03_deleted_definition_collection_is_restored(self):
        def drop_collection():
            collection = bpy.data.collections.get(
                helpers.definition_collection_name(self.obj, self.stage.key, 1)
            )
            self.assertIsNotNone(collection)
            bpy.data.collections.remove(collection)

        def check_collection():
            helper = self._definition_helper(1)
            self.assertEqual(len(helper.data.vertices), 4)

        self._assert_repairs(drop_collection, check_collection)

    def test_04_deleted_native_colour_is_restored(self):
        def drop_mesh_colour():
            mesh = self._base_helper("mesh").data
            attr = mesh.color_attributes.get("Col")
            self.assertIsNotNone(attr)
            mesh.color_attributes.remove(attr)

        def check_mesh_colour():
            mesh = self._base_helper("mesh").data
            attr = mesh.color_attributes.get("Col")
            self.assertIsNotNone(attr)
            self.assertEqual((attr.domain, attr.data_type), ("POINT", "BYTE_COLOR"))
            self.assertEqual(len(attr.data), 4)
            color = tuple(round(value, 3) for value in attr.data[0].color_srgb)
            self.assertEqual(color, (1.0, 0.0, 0.0, 1.0))

        self._assert_repairs(drop_mesh_colour, check_mesh_colour)

        def drop_point_colour():
            data = self._base_helper("points").data
            attr = data.color_attributes.get("Col")
            self.assertIsNotNone(attr)
            data.color_attributes.remove(attr)

        def check_point_colour():
            data = self._base_helper("points").data
            attr = data.color_attributes.get("Col")
            self.assertIsNotNone(attr)
            self.assertEqual((attr.domain, attr.data_type), ("POINT", "BYTE_COLOR"))
            self.assertEqual(len(attr.data), 3)
            color = tuple(round(value, 3) for value in attr.data[0].color_srgb)
            self.assertEqual(color, (0.0, 1.0, 0.0, 1.0))

        self._assert_repairs(drop_point_colour, check_point_colour)

        def drop_definition_colour():
            mesh = self._definition_helper(0).data
            attr = mesh.color_attributes.get("Col")
            self.assertIsNotNone(attr)
            mesh.color_attributes.remove(attr)

        def check_definition_colour():
            mesh = self._definition_helper(0).data
            attr = mesh.color_attributes.get("Col")
            self.assertIsNotNone(attr)
            self.assertEqual(len(attr.data), 4)
            color = tuple(round(value, 3) for value in attr.data[0].color_srgb)
            self.assertEqual(color, (0.0, 0.0, 1.0, 1.0))

        self._assert_repairs(drop_definition_colour, check_definition_colour)

    def test_05_deleted_crease_channel_is_restored(self):
        def drop_creases():
            mesh = self._base_helper("mesh").data
            attr = mesh.attributes.get("crease_edge")
            self.assertIsNotNone(attr)
            mesh.attributes.remove(attr)

        def check_creases():
            mesh = self._base_helper("mesh").data
            attr = mesh.attributes.get("crease_edge")
            self.assertIsNotNone(attr)
            self.assertEqual((attr.domain, attr.data_type), ("EDGE", "FLOAT"))
            self.assertEqual(len(attr.data), len(mesh.edges))
            values = self._values(attr, "value", len(mesh.edges))
            self.assertAlmostEqual(float(values.max()), 0.75, places=6)

        self._assert_repairs(drop_creases, check_creases)

        def drop_definition_creases():
            mesh = self._definition_helper(0).data
            attr = mesh.attributes.get("crease_edge")
            self.assertIsNotNone(attr)
            mesh.attributes.remove(attr)

        def check_definition_creases():
            mesh = self._definition_helper(0).data
            attr = mesh.attributes.get("crease_edge")
            self.assertIsNotNone(attr)
            self.assertEqual((attr.domain, attr.data_type), ("EDGE", "FLOAT"))
            values = self._values(attr, "value", len(mesh.edges))
            self.assertAlmostEqual(float(values.max()), 0.5, places=6)

        self._assert_repairs(drop_definition_creases, check_definition_creases)

    def test_06_deleted_generic_attributes_are_restored(self):
        def drop_mesh_attribute():
            mesh = self._base_helper("mesh").data
            attr = mesh.attributes.get("load")
            self.assertIsNotNone(attr)
            mesh.attributes.remove(attr)

        def check_mesh_attribute():
            mesh = self._base_helper("mesh").data
            attr = mesh.attributes.get("load")
            self.assertIsNotNone(attr)
            self.assertEqual((attr.domain, attr.data_type), ("POINT", "FLOAT"))
            np.testing.assert_allclose(
                self._values(attr, "value", 4), [0.0, 1.0, 2.0, 3.0]
            )

        self._assert_repairs(drop_mesh_attribute, check_mesh_attribute)

        def drop_point_attribute():
            data = self._base_helper("points").data
            attr = data.attributes.get("ptag")
            self.assertIsNotNone(attr)
            data.attributes.remove(attr)

        def check_point_attribute():
            data = self._base_helper("points").data
            attr = data.attributes.get("ptag")
            self.assertIsNotNone(attr)
            np.testing.assert_allclose(
                self._values(attr, "value", 3), [10.0, 20.0, 30.0]
            )

        self._assert_repairs(drop_point_attribute, check_point_attribute)

        def drop_definition_attribute():
            mesh = self._definition_helper(0).data
            attr = mesh.attributes.get("def_load")
            self.assertIsNotNone(attr)
            mesh.attributes.remove(attr)

        def check_definition_attribute():
            mesh = self._definition_helper(0).data
            attr = mesh.attributes.get("def_load")
            self.assertIsNotNone(attr)
            np.testing.assert_allclose(
                self._values(attr, "value", 4), [5.0, 6.0, 7.0, 8.0]
            )

        self._assert_repairs(drop_definition_attribute, check_definition_attribute)

    def test_07_deleted_instance_row_channels_are_restored(self):
        def top_cloud():
            cloud = helpers.instance_clouds(self.obj, self.stage.key)[0]
            self.assertEqual(len(cloud.data.points), 2)
            return cloud

        def nested_cloud():
            cloud = helpers.nested_clouds(self.obj, self.stage.key)[0]
            self.assertEqual(len(cloud.data.points), 1)
            return cloud

        for channel, type_name in (("rotation", "QUATERNION"), ("scale", "FLOAT_VECTOR")):
            with self.subTest(cloud="top", channel=channel):
                def drop_top(channel=channel):
                    data = top_cloud().data
                    attr = data.attributes.get(channel)
                    self.assertIsNotNone(attr)
                    data.attributes.remove(attr)

                def check_top(channel=channel, type_name=type_name):
                    data = top_cloud().data
                    attr = data.attributes.get(channel)
                    self.assertIsNotNone(attr)
                    self.assertEqual(
                        (attr.domain, attr.data_type), ("POINT", type_name)
                    )
                    self.assertEqual(len(attr.data), 2)

                self._assert_repairs(drop_top, check_top)

            with self.subTest(cloud="nested", channel=channel):
                def drop_nested(channel=channel):
                    data = nested_cloud().data
                    attr = data.attributes.get(channel)
                    self.assertIsNotNone(attr)
                    data.attributes.remove(attr)

                def check_nested(channel=channel, type_name=type_name):
                    data = nested_cloud().data
                    attr = data.attributes.get(channel)
                    self.assertIsNotNone(attr)
                    self.assertEqual(
                        (attr.domain, attr.data_type), ("POINT", type_name)
                    )
                    self.assertEqual(len(attr.data), 1)

                self._assert_repairs(drop_nested, check_nested)

        def drop_child():
            data = nested_cloud().data
            attr = data.attributes.get("child")
            self.assertIsNotNone(attr)
            data.attributes.remove(attr)

        def check_child():
            data = nested_cloud().data
            attr = data.attributes.get("child")
            self.assertIsNotNone(attr)
            self.assertEqual((attr.domain, attr.data_type), ("POINT", "INT"))
            values = np.empty(len(data.points), dtype=np.int32)
            attr.data.foreach_get("value", values)
            np.testing.assert_array_equal(values, [1])

        self._assert_repairs(drop_child, check_child)

        def drop_cloud():
            helpers.remove_cloud(top_cloud())

        def check_cloud():
            top_cloud()

        self._assert_repairs(drop_cloud, check_cloud)

    def test_08_deleted_node_group_is_rebuilt_without_a_geometry_apply(self):
        from stageloom.blender import nodes

        group = bpy.data.node_groups.get(nodes.group_name(self.stage.key))
        self.assertIsNotNone(group)
        bpy.data.node_groups.remove(group)

        applies = self._repair_count()
        self._respond()
        rebuilt = bpy.data.node_groups.get(nodes.group_name(self.stage.key))
        self.assertIsNotNone(rebuilt)
        self.assertEqual(rebuilt.get("gh_stack_format"), nodes.GROUP_FORMAT)
        self.assertEqual(
            self._repair_count(), applies,
            "a node-group-only repair rewrote geometry",
        )


if __name__ == "__main__":
    unittest.main()
