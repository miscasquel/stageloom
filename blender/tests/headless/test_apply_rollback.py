"""Layer B: response application is atomic across every owned group (issue #14).

A failure injected into any writer, definition mutation, instance-row update
or node-group rebuild must leave the previously visible helpers, definitions,
row clouds and node group exactly as before, and the stage's applied output
hash/state unadvanced.  Successful applies still work after the failure.

Run with:

    scripts/test-blender
"""

import time
import unittest
from unittest import mock

import bpy
import numpy as np

from stageloom.blender import geometry_io, helpers, nodes
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import apply as engine_apply
from stageloom.blender.engine import messages as engine_messages
from stageloom.blender.geometry_io import attributes as geometry_attributes
from stageloom.core import attributes as attr_mod


def _wire_matrix(x=0.0, y=0.0, z=0.0):
    matrix = np.eye(4, dtype=np.float32)
    matrix[0, 3], matrix[1, 3], matrix[2, 3] = x, y, z
    return matrix.reshape(-1)


def _quad_sections(prefix="", offset=0.0, colors=None, crease=None):
    verts = np.array(
        [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], dtype=np.float32
    )
    verts[:, 0] += np.float32(offset)
    sections = {
        prefix + "mesh.verts": verts.reshape(-1),
        prefix + "mesh.face_counts": np.array([4], dtype=np.uint32),
        prefix + "mesh.face_indices": np.array([0, 1, 2, 3], dtype=np.uint32),
    }
    if colors is not None:
        sections[prefix + "mesh.colors"] = np.array(
            [colors] * 4, dtype=np.uint8
        )
    if crease is not None:
        sections[prefix + "mesh.crease_edges"] = np.array([[0, 1]], dtype=np.uint32)
        sections[prefix + "mesh.crease_values"] = np.array(
            [crease], dtype=np.float32
        )
    return sections


def _curve_sections(prefix="", points=((0, 0, 0), (1, 0, 0))):
    flat = []
    for point in points:
        flat.append((point[0], point[1], point[2], 1.0))
    return {
        prefix + "crv.points": np.array(flat, dtype=np.float32),
        prefix + "crv.counts": np.array([len(points)], dtype=np.uint32),
        prefix + "crv.types": np.array([0], dtype=np.uint8),
        prefix + "crv.orders": np.array([0], dtype=np.uint8),
        prefix + "crv.knots_mode": np.array([0], dtype=np.uint8),
        prefix + "crv.cyclic": np.array([0], dtype=np.uint8),
    }


def _points_sections(prefix="", positions=((0, 0, 0), (1, 0, 0)),
                     radii=(0.01, 0.02), colors=None):
    sections = {
        prefix + "pts.positions": np.array(positions, dtype=np.float32),
        prefix + "pts.radii": np.array(radii, dtype=np.float32),
    }
    if colors is not None:
        sections[prefix + "pts.colors"] = np.array(
            [colors] * len(positions), dtype=np.uint8
        )
    return sections


def _frame_v1():
    sections = {}
    sections.update(_quad_sections(
        "", 0.0, colors=(255, 0, 0, 255), crease=0.5
    ))
    sections.update(_curve_sections("", points=[(0, 0, 0), (1, 0, 0)]))
    sections.update(_points_sections(
        "", positions=[(0, 0, 0), (1, 0, 0)],
        radii=[0.01, 0.02], colors=(0, 255, 0, 255),
    ))
    sections["attr.0.values"] = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32)
    sections["attr.1.values"] = np.array([10.0, 20.0], dtype=np.float32)
    sections.update(_quad_sections(
        "idef.0.", 2.0, colors=(0, 0, 255, 255), crease=0.25
    ))
    sections.update(_quad_sections("idef.1.", 5.0))
    sections["idef.0.attr.2.values"] = np.array(
        [5.0, 6.0, 7.0, 8.0], dtype=np.float32
    )
    sections["idef.0.inst.ref_def"] = np.array([1], dtype=np.uint32)
    sections["idef.0.inst.transforms"] = _wire_matrix(0, 0, 1)
    sections["inst.ref_def"] = np.array([0, 0, 1], dtype=np.uint32)
    sections["inst.transforms"] = np.concatenate([
        _wire_matrix(0, 0, 0),
        _wire_matrix(3, 0, 0),
        _wire_matrix(0, 3, 0),
    ])
    attributes = [
        attr_mod.descriptor("mesh", "load", "POINT", "FLOAT", 4, 0),
        attr_mod.descriptor("pts", "ptag", "POINT", "FLOAT", 2, 1),
        attr_mod.descriptor(
            "mesh", "def_load", "POINT", "FLOAT", 4, 2,
            prefix="idef.0.", definition=0,
        ),
    ]
    definitions = [{"name": "Parent"}, {"name": "Child"}]
    return sections, attributes, definitions


def _frame_v2(drop_definitions=False):
    if drop_definitions:
        sections = {}
        sections.update(_quad_sections(
            "", 0.5, colors=(0, 255, 0, 255), crease=0.75
        ))
        sections.update(_curve_sections("", points=[(2, 0, 0), (3, 0, 0)]))
        sections.update(_points_sections(
            "", positions=[(2, 0, 0), (3, 0, 0), (4, 0, 0)],
            radii=[0.02, 0.03, 0.04], colors=(0, 0, 255, 255),
        ))
        sections["attr.0.values"] = np.array(
            [9.0, 8.0, 7.0, 6.0], dtype=np.float32
        )
        sections["attr.1.values"] = np.array(
            [30.0, 40.0, 50.0], dtype=np.float32
        )
        sections.update(_quad_sections(
            "idef.0.", 1.0, colors=(255, 255, 0, 255), crease=0.9
        ))
        sections["idef.0.attr.2.values"] = np.array(
            [9.0, 9.0, 9.0, 9.0], dtype=np.float32
        )
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = _wire_matrix(1, 1, 1)
        attributes = [
            attr_mod.descriptor("mesh", "load", "POINT", "FLOAT", 4, 0),
            attr_mod.descriptor("pts", "ptag", "POINT", "FLOAT", 3, 1),
            attr_mod.descriptor(
                "mesh", "def_load", "POINT", "FLOAT", 4, 2,
                prefix="idef.0.", definition=0,
            ),
        ]
        return sections, attributes, [{"name": "Parent"}]

    sections = {}
    sections.update(_quad_sections(
        "", 0.5, colors=(0, 255, 0, 255), crease=0.75
    ))
    sections.update(_curve_sections("", points=[(2, 0, 0), (3, 0, 0)]))
    sections.update(_points_sections(
        "", positions=[(2, 0, 0), (3, 0, 0), (4, 0, 0)],
        radii=[0.02, 0.03, 0.04], colors=(0, 0, 255, 255),
    ))
    sections["attr.0.values"] = np.array([9.0, 8.0, 7.0, 6.0], dtype=np.float32)
    sections["attr.1.values"] = np.array([30.0, 40.0, 50.0], dtype=np.float32)
    sections.update(_quad_sections(
        "idef.0.", 1.0, colors=(255, 255, 0, 255), crease=0.9
    ))
    sections["idef.0.attr.2.values"] = np.array(
        [9.0, 9.0, 9.0, 9.0], dtype=np.float32
    )
    sections.update(_quad_sections("idef.1.", 6.0))
    sections.update(_curve_sections(
        "idef.1.", points=[(6, 0, 0), (7, 0, 0)]
    ))
    sections.update(_quad_sections("idef.2.", 8.0))
    sections["idef.0.inst.ref_def"] = np.array([1, 2], dtype=np.uint32)
    sections["idef.0.inst.transforms"] = np.concatenate([
        _wire_matrix(0, 0, 2), _wire_matrix(0, 0, 4),
    ])
    sections["inst.ref_def"] = np.array([0, 0, 2], dtype=np.uint32)
    sections["inst.transforms"] = np.concatenate([
        _wire_matrix(1, 1, 1),
        _wire_matrix(4, 1, 1),
        _wire_matrix(1, 4, 1),
    ])
    attributes = [
        attr_mod.descriptor("mesh", "load", "POINT", "FLOAT", 4, 0),
        attr_mod.descriptor("pts", "ptag", "POINT", "FLOAT", 3, 1),
        attr_mod.descriptor(
            "mesh", "def_load", "POINT", "FLOAT", 4, 2,
            prefix="idef.0.", definition=0,
        ),
    ]
    definitions = [
        {"name": "Parent"}, {"name": "Child"}, {"name": "Extra"},
    ]
    return sections, attributes, definitions


def _frame_v2_same_topology():
    """Changed values and rows, unchanged topology/names/definition set."""
    sections = {}
    sections.update(_quad_sections(
        "", 0.25, colors=(0, 255, 0, 255), crease=0.75
    ))
    sections.update(_curve_sections("", points=[(2, 0, 0), (3, 0, 0)]))
    sections.update(_points_sections(
        "", positions=[(2, 0, 0), (3, 0, 0)],
        radii=[0.02, 0.03], colors=(0, 0, 255, 255),
    ))
    sections["attr.0.values"] = np.array(
        [9.0, 8.0, 7.0, 6.0], dtype=np.float32
    )
    sections["attr.1.values"] = np.array([30.0, 40.0], dtype=np.float32)
    sections.update(_quad_sections(
        "idef.0.", 2.5, colors=(255, 255, 0, 255), crease=0.9
    ))
    sections.update(_quad_sections("idef.1.", 5.5))
    sections["idef.0.attr.2.values"] = np.array(
        [9.0, 9.0, 9.0, 9.0], dtype=np.float32
    )
    sections["idef.0.inst.ref_def"] = np.array([1], dtype=np.uint32)
    sections["idef.0.inst.transforms"] = _wire_matrix(0, 0, 5)
    sections["inst.ref_def"] = np.array([0, 0, 1], dtype=np.uint32)
    sections["inst.transforms"] = np.concatenate([
        _wire_matrix(2, 2, 2),
        _wire_matrix(5, 2, 2),
        _wire_matrix(2, 5, 2),
    ])
    attributes = [
        attr_mod.descriptor("mesh", "load", "POINT", "FLOAT", 4, 0),
        attr_mod.descriptor("pts", "ptag", "POINT", "FLOAT", 2, 1),
        attr_mod.descriptor(
            "mesh", "def_load", "POINT", "FLOAT", 4, 2,
            prefix="idef.0.", definition=0,
        ),
    ]
    definitions = [{"name": "Parent"}, {"name": "Child"}]
    return sections, attributes, definitions


def _attr_digest(attr):
    type_name = attr.data_type
    if type_name == "STRING":
        return (attr.name, attr.domain, type_name,
                tuple(bytes(element.value) for element in attr.data))
    spec = geometry_attributes._FOREACH.get(type_name)
    if spec is None:
        return (attr.name, attr.domain, type_name, len(attr.data))
    prop, buf_dtype, _write_dtype = spec
    comps = attr_mod.components(type_name)
    values = np.zeros(len(attr.data) * comps, dtype=buf_dtype)
    attr.data.foreach_get(prop, values)
    return (attr.name, attr.domain, type_name, values.tobytes())


def _owner_attrs(owner):
    attrs = []
    for attr in getattr(owner, "attributes", ()):
        if attr.name.startswith(".") or attr.name in attr_mod.SKIP_NAMES:
            continue
        attrs.append(_attr_digest(attr))
    attrs.sort(key=lambda entry: entry[0])
    colors = []
    for attr in getattr(owner, "color_attributes", ()):
        colors.append(_attr_digest(attr))
    colors.sort(key=lambda entry: entry[0])
    return (tuple(attrs), tuple(colors))


def _data_snapshot(data):
    if data is None:
        return None
    if isinstance(data, bpy.types.Mesh):
        co = np.empty(len(data.vertices) * 3, dtype=np.float32)
        data.vertices.foreach_get("co", co)
        loops = np.empty(len(data.loops), dtype=np.uint32)
        data.loops.foreach_get("vertex_index", loops)
        totals = np.empty(len(data.polygons), dtype=np.uint32)
        data.polygons.foreach_get("loop_total", totals)
        edges = np.empty(len(data.edges) * 2, dtype=np.uint32)
        data.edges.foreach_get("vertices", edges)
        return {
            "kind": "mesh",
            "co": co.tobytes(),
            "loops": loops.tobytes(),
            "totals": totals.tobytes(),
            "edges": edges.tobytes(),
            "attrs": _owner_attrs(data),
        }
    if isinstance(data, bpy.types.Curve):
        splines = []
        for spline in data.splines:
            entry = {
                "type": spline.type,
                "cyclic": bool(spline.use_cyclic_u),
            }
            if spline.type == "BEZIER":
                entry["points"] = [
                    (tuple(point.co), tuple(point.handle_left),
                     tuple(point.handle_right), point.handle_left_type,
                     point.handle_right_type)
                    for point in spline.bezier_points
                ]
            else:
                entry["points"] = [
                    (tuple(point.co), float(point.weight), float(point.radius),
                     float(point.tilt))
                    for point in spline.points
                ]
                entry["order"] = int(spline.order_u)
                entry["endpoint"] = bool(spline.use_endpoint_u)
            splines.append(entry)
        return {"kind": "curve", "splines": splines}
    if isinstance(data, bpy.types.PointCloud):
        co = np.empty(len(data.points) * 3, dtype=np.float32)
        data.points.foreach_get("co", co)
        radii = np.empty(len(data.points), dtype=np.float32)
        data.points.foreach_get("radius", radii)
        return {
            "kind": "pointcloud",
            "co": co.tobytes(),
            "radii": radii.tobytes(),
            "attrs": _owner_attrs(data),
        }
    return {"kind": type(data).__name__}


def _norm_value(value):
    if hasattr(value, "name") and hasattr(value, "bl_rna"):
        return ("id", value.name)
    if isinstance(value, (list, tuple)):
        return tuple(_norm_value(item) for item in value)
    if isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return round(value, 5)
    try:
        return tuple(_norm_value(item) for item in value)
    except TypeError:
        return repr(value)


def _group_snapshot(group):
    if group is None:
        return None
    node_entries = []
    for node in group.nodes:
        inputs = []
        for socket in node.inputs:
            if hasattr(socket, "default_value"):
                try:
                    value = _norm_value(socket.default_value)
                except Exception:
                    value = "<unreadable>"
            else:
                value = None
            inputs.append((socket.name, value))
        node_entries.append((
            node.bl_idname,
            node.name,
            tuple(round(float(v), 4) for v in node.location),
            getattr(node, "transform_space", None),
            getattr(node, "data_type", None),
            getattr(node, "operation", None),
            tuple(inputs),
            tuple(
                (item.name, item.socket_type)
                for item in getattr(node, "bake_items", ())
            ),
        ))
    links = []
    for link in group.links:
        from_index = list(link.from_node.outputs).index(link.from_socket)
        to_index = list(link.to_node.inputs).index(link.to_socket)
        links.append((
            link.from_node.name, from_index,
            link.to_node.name, to_index,
        ))
    links.sort()
    interface = [
        (item.name, getattr(item, "in_out", None),
         getattr(item, "socket_type", None))
        for item in group.interface.items_tree
    ]
    return {
        "name": group.name,
        "pointer": group.as_pointer(),
        "nodes": node_entries,
        "links": tuple(links),
        "interface": tuple(interface),
        "props": tuple(sorted(
            (key, repr(value)) for key, value in group.items()
        )),
    }


def _object_snapshot(obj):
    if obj is None:
        return None
    return {
        "name": obj.name,
        "type": obj.type,
        "collections": tuple(sorted(coll.name for coll in obj.users_collection)),
        "hide_viewport": bool(obj.hide_viewport),
        "hide_render": bool(obj.hide_render),
        "display_type": obj.display_type,
        "data": _data_snapshot(getattr(obj, "data", None)),
    }


def _stage_snapshot(stack_obj, stage):
    base = {}
    for kind in helpers.KINDS:
        base[kind] = _object_snapshot(
            helpers.helper_for(stack_obj, stage.key, kind)
        )
    definitions = {}
    for index, coll in sorted(
        helpers.definition_collections(stack_obj, stage.key).items()
    ):
        definitions[index] = {
            "name": coll.name,
            "parts": helpers.definition_parts_count(stack_obj, stage.key, index),
            "props": tuple(sorted(
                (key, repr(value)) for key, value in coll.items()
            )),
            "collections": tuple(sorted(
                scene.name for scene in bpy.data.scenes
                if scene.collection.children.get(coll.name) is not None
            )),
            "objects": tuple(sorted(
                (
                    obj.name,
                    _object_snapshot(obj),
                )
                for obj in coll.objects
            )),
        }
    clouds = {}
    for cloud in list(
        helpers.instance_clouds(stack_obj, stage.key).values()
    ) + list(helpers.nested_clouds(stack_obj, stage.key).values()):
        clouds[cloud.name] = _object_snapshot(cloud)
    group = bpy.data.node_groups.get(nodes.group_name(stage.key))
    return {
        "base": base,
        "definitions": definitions,
        "clouds": clouds,
        "group": _group_snapshot(group),
    }


def _datablock_counts():
    return {
        name: len(getattr(bpy.data, name))
        for name in (
            "objects", "collections", "meshes", "curves", "pointclouds",
            "node_groups", "scenes",
        )
    }


class ApplyRollbackTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        ENGINE.clear_runtimes()
        ENGINE.dirty.clear()
        ENGINE.verify.clear()
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        self.obj = bpy.context.object
        self.obj.name = "Rollback"
        bpy.ops.stageloom.add_stage(label="Rollback")
        self.stage = self.obj.gh_stack.stages[0]
        self.record = self.obj.gh_stack
        self.stage.applied_out_hash = "sha256:old-hash"
        self.stage.applied_topology = ""
        self.expected_hash = "sha256:old-hash"
        self.expected_topology = ""
        self.sections_v1, self.attributes_v1, self.definitions_v1 = _frame_v1()
        engine_apply._apply(
            self.obj, self.stage, self.sections_v1,
            self.attributes_v1, self.definitions_v1,
        )
        self.before = _stage_snapshot(self.obj, self.stage)
        self.counts_before = _datablock_counts()

    def tearDown(self):
        ENGINE.clear_runtimes()
        ENGINE.dirty.clear()
        ENGINE.verify.clear()

    def _fail_after(self, target, attr, fail_on=1):
        """Patch ``target.attr`` to call the real writer then raise."""
        real = getattr(target, attr)
        state = {"calls": 0}

        def wrapper(*args, **kwargs):
            state["calls"] += 1
            result = real(*args, **kwargs)
            if state["calls"] == fail_on:
                raise RuntimeError("injected %s failure" % attr)
            return result

        return mock.patch.object(target, attr, side_effect=wrapper)

    def _assert_rolled_back(self, exc_ctx, message):
        self.assertEqual(str(exc_ctx.exception), message)
        self.assertEqual(_stage_snapshot(self.obj, self.stage), self.before)
        self.assertEqual(_datablock_counts(), self.counts_before)
        self.assertEqual(self.stage.applied_out_hash, self.expected_hash)
        self.assertEqual(self.stage.applied_topology, self.expected_topology)
        self.assertNotEqual(self.stage.state, "ok")

    def _apply_v2(self):
        sections, attributes, definitions = _frame_v2()
        return engine_apply._apply(
            self.obj, self.stage, sections, attributes, definitions
        )

    def test_01_successful_apply_still_works_after_all_fault_cases(self):
        engine_apply._apply(self.obj, self.stage, *_frame_v2())
        snapshot = _stage_snapshot(self.obj, self.stage)
        self.assertEqual(sorted(snapshot["definitions"]), [0, 1, 2])
        self.assertEqual(
            sorted(helpers.definition_collections(self.obj, self.stage.key)),
            [0, 1, 2],
        )
        # A second legacy-style change still works for a drop response.
        sections, attributes, definitions = _frame_v2(drop_definitions=True)
        engine_apply._apply(
            self.obj, self.stage, sections, attributes, definitions
        )
        self.assertEqual(
            sorted(helpers.definition_collections(self.obj, self.stage.key)),
            [0],
        )

    def test_02_mesh_geometry_writer_failure_rolls_back(self):
        with self._fail_after(geometry_io, "sections_to_mesh"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(ctx, "injected sections_to_mesh failure")
        self._apply_v2()
        self.assertEqual(
            sorted(helpers.definition_collections(self.obj, self.stage.key)),
            [0, 1, 2],
        )

    def test_03_base_mesh_failure_after_definition_updates_rolls_back(self):
        # v2 writes definitions 0,1,2 before the base mesh; fail on the fourth
        # mesh call so earlier definition helpers are already updated.
        with self._fail_after(geometry_io, "sections_to_mesh", fail_on=4):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(ctx, "injected sections_to_mesh failure")
        definition_helper = bpy.data.objects[
            helpers.definition_name(self.obj, self.stage.key, 0, "mesh")
        ]
        self.assertEqual(
            _data_snapshot(definition_helper.data)["co"],
            self.before["definitions"][0]["objects"][0][1]["data"]["co"],
        )

    def test_04_curves_writer_failure_rolls_back(self):
        with self._fail_after(geometry_io, "sections_to_curve"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(ctx, "injected sections_to_curve failure")

    def test_05_points_writer_failure_rolls_back(self):
        with self._fail_after(geometry_io, "sections_to_points"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(ctx, "injected sections_to_points failure")

    def test_06_native_mesh_colour_failure_rolls_back(self):
        with self._fail_after(geometry_io.common, "write_color_attribute"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected write_color_attribute failure"
            )

    def test_07_native_point_colour_failure_rolls_back(self):
        with self._fail_after(geometry_io.points, "write_point_colors"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected write_point_colors failure"
            )

    def test_08_crease_writer_failure_rolls_back(self):
        with self._fail_after(geometry_io.mesh, "write_creases"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected write_creases failure"
            )

    def test_09_attribute_writer_failure_rolls_back(self):
        with self._fail_after(geometry_io, "write_attributes"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected write_attributes failure"
            )

    def test_10_attribute_writer_partial_failure_rolls_back(self):
        real = geometry_attributes._attribute_for
        state = {"calls": 0}

        def fail_second(owner, name, domain, type_name):
            state["calls"] += 1
            if state["calls"] == 2:
                raise RuntimeError("injected attributes._attribute_for failure")
            return real(owner, name, domain, type_name)

        with mock.patch.object(
            geometry_attributes, "_attribute_for", side_effect=fail_second
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected attributes._attribute_for failure"
            )

    def test_11_definition_parts_creation_failure_rolls_back(self):
        real = helpers.ensure_definition_parts
        state = {"calls": 0}

        def fail_third(obj, key, index, parts):
            state["calls"] += 1
            result = real(obj, key, index, parts)
            if state["calls"] == 3:
                raise RuntimeError("injected ensure_definition_parts failure")
            return result

        with mock.patch.object(
            helpers, "ensure_definition_parts", side_effect=fail_third
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected ensure_definition_parts failure"
            )

    def test_12_instance_row_write_failure_rolls_back(self):
        with self._fail_after(engine_apply, "_write_rows_cloud"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected _write_rows_cloud failure"
            )

    def test_13_instance_row_cloud_removal_failure_rolls_back(self):
        with self._fail_after(helpers, "remove_cloud"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected remove_cloud failure"
            )

    def test_14_definition_removal_failure_rolls_back_and_restores(self):
        sections, attributes, definitions = _frame_v2(drop_definitions=True)
        real = helpers.remove_definition
        state = {"calls": 0}

        def fail_after_remove(obj, key, index):
            state["calls"] += 1
            real(obj, key, index)
            raise RuntimeError("injected helpers.remove_definition failure")

        with mock.patch.object(
            helpers, "remove_definition", side_effect=fail_after_remove
        ):
            with self.assertRaises(RuntimeError) as ctx:
                engine_apply._apply(
                    self.obj, self.stage, sections, attributes, definitions
                )
            self._assert_rolled_back(
                ctx, "injected helpers.remove_definition failure"
            )
        self.assertEqual(
            sorted(helpers.definition_collections(self.obj, self.stage.key)),
            [0, 1],
        )

    def test_15_failure_after_definition_removal_restores_removed_definition(self):
        sections, attributes, definitions = _frame_v2(drop_definitions=True)
        with self._fail_after(geometry_io, "sections_to_mesh"):
            with self.assertRaises(RuntimeError) as ctx:
                engine_apply._apply(
                    self.obj, self.stage, sections, attributes, definitions
                )
            self._assert_rolled_back(ctx, "injected sections_to_mesh failure")
        self.assertIn(1, helpers.definition_collections(self.obj, self.stage.key))
        child = bpy.data.objects.get(
            helpers.definition_name(self.obj, self.stage.key, 1, "mesh")
        )
        self.assertIsNotNone(child)
        self.assertEqual(len(child.data.vertices), 4)

    def test_16_node_group_failure_rolls_back_everything(self):
        group = bpy.data.node_groups[nodes.group_name(self.stage.key)]
        group["gh_stack_nested"] = "old-sentinel"
        self.before = _stage_snapshot(self.obj, self.stage)
        self.counts_before = _datablock_counts()
        with self._fail_after(nodes, "ensure_group"):
            with self.assertRaises(RuntimeError) as ctx:
                self._apply_v2()
            self._assert_rolled_back(
                ctx, "injected ensure_group failure"
            )
        self.assertIs(
            bpy.data.node_groups[nodes.group_name(self.stage.key)], group
        )
        self.assertEqual(group["gh_stack_nested"], "old-sentinel")

    def test_17_same_hash_repair_failure_keeps_hash_and_visible_state(self):
        # Drive the same-hash repair path through the message handler: drop a
        # generic attribute so a same-hash answer must repair it, inject a
        # failure, and verify the applied hash/state stay unadvanced and the
        # visible state remains exactly the state before the failed apply.
        self.stage.frozen = False
        self.stage.enabled = True
        self.stage.state = "waiting"
        self.stage.rid = "sha256:request"
        self.stage.applied_out_hash = "sha256:applied"
        self.stage.applied_topology = ""
        self.stage.error = ""
        key = (self.record.stack_id, self.stage.key)
        ENGINE.runtime(*key).pending = {"sha256:request": time.monotonic()}

        header = {
            "type": "response",
            "stage": self.stage.key,
            "rid": "sha256:request",
            "status": "ok",
            "out_hash": "sha256:applied",
            "warnings": [],
            "attributes": self.attributes_v1,
            "definitions": self.definitions_v1,
        }

        def respond():
            engine_messages._handle_response(header, self.sections_v1)

        respond()
        self.assertEqual(self.stage.applied_out_hash, "sha256:applied")
        self.assertEqual(self.stage.state, "ok")

        base_mesh = helpers.helper_for(self.obj, self.stage.key, "mesh").data
        self.assertIsNotNone(base_mesh.attributes.get("load"))
        base_mesh.attributes.remove(base_mesh.attributes["load"])
        self.before = _stage_snapshot(self.obj, self.stage)
        self.counts_before = _datablock_counts()
        self.stage.state = "waiting"
        self.stage.rid = "sha256:request"
        ENGINE.runtime(*key).pending = {"sha256:request": time.monotonic()}
        with self._fail_after(geometry_io, "sections_to_mesh"):
            with self.assertRaises(RuntimeError):
                respond()
        self.assertEqual(self.stage.applied_out_hash, "sha256:applied")
        self.assertNotEqual(self.stage.state, "ok")
        self.assertEqual(_stage_snapshot(self.obj, self.stage), self.before)
        self.assertEqual(_datablock_counts(), self.counts_before)

        # A later intact response repairs the missing channel and settles.
        self.stage.state = "waiting"
        self.stage.rid = "sha256:request"
        self.stage.error = ""
        ENGINE.runtime(*key).pending = {"sha256:request": time.monotonic()}
        respond()
        self.assertEqual(self.stage.state, "ok")
        repaired_mesh = helpers.helper_for(self.obj, self.stage.key, "mesh").data
        self.assertIsNotNone(repaired_mesh.attributes.get("load"))


    def test_18_same_topology_channel_snapshot_rolls_back_all_channels(self):
        token = "sha256:" + "a" * 64
        engine_apply._apply(
            self.obj, self.stage, self.sections_v1,
            self.attributes_v1, self.definitions_v1, topology=token,
        )
        self.stage.applied_topology = token
        self.expected_topology = token
        self.before = _stage_snapshot(self.obj, self.stage)
        self.counts_before = _datablock_counts()
        base_mesh_helper = helpers.helper_for(self.obj, self.stage.key, "mesh")
        def_helper = bpy.data.objects[
            helpers.definition_name(self.obj, self.stage.key, 0, "mesh")
        ]
        base_pointer = base_mesh_helper.data.as_pointer()
        def_pointer = def_helper.data.as_pointer()

        sections, attributes, definitions = _frame_v2_same_topology()
        plan = engine_apply._response_plan(
            sections, attributes, definitions, self.stage.key, log=False
        )
        targets = engine_apply._snapshot_data_targets(
            self.obj, self.stage, plan, token
        )
        self.assertEqual(targets.get(base_mesh_helper.name), "mesh_channels")
        self.assertEqual(targets.get(def_helper.name), "mesh_channels")

        with self._fail_after(engine_apply, "_write_rows_cloud"):
            with self.assertRaises(RuntimeError) as ctx:
                engine_apply._apply(
                    self.obj, self.stage, sections, attributes, definitions,
                    topology=token,
                )
            self._assert_rolled_back(
                ctx, "injected _write_rows_cloud failure"
            )
        self.assertEqual(
            helpers.helper_for(self.obj, self.stage.key, "mesh").data.as_pointer(),
            base_pointer,
            "channel rollback replaced the mesh datablock",
        )
        self.assertEqual(
            bpy.data.objects[
                helpers.definition_name(self.obj, self.stage.key, 0, "mesh")
            ].data.as_pointer(),
            def_pointer,
            "channel rollback replaced the definition mesh datablock",
        )
        engine_apply._apply(
            self.obj, self.stage, sections, attributes, definitions,
            topology=token,
        )

    def test_19_same_topology_crease_failure_restores_channel_snapshot(self):
        token = "sha256:" + "b" * 64
        engine_apply._apply(
            self.obj, self.stage, self.sections_v1,
            self.attributes_v1, self.definitions_v1, topology=token,
        )
        self.stage.applied_topology = token
        self.expected_topology = token
        self.before = _stage_snapshot(self.obj, self.stage)
        self.counts_before = _datablock_counts()
        sections, attributes, definitions = _frame_v2_same_topology()
        with self._fail_after(geometry_io.mesh, "write_creases"):
            with self.assertRaises(RuntimeError) as ctx:
                engine_apply._apply(
                    self.obj, self.stage, sections, attributes, definitions,
                    topology=token,
                )
            self._assert_rolled_back(ctx, "injected write_creases failure")

    def test_20_first_apply_failure_leaves_no_new_plumbing(self):
        for kind in helpers.KINDS:
            helper = helpers.helper_for(self.obj, self.stage.key, kind)
            if helper is not None:
                bpy.data.objects.remove(helper, do_unlink=True)
        for index in list(helpers.definition_collections(
            self.obj, self.stage.key
        )):
            helpers.remove_definition(self.obj, self.stage.key, index)
        for cloud in list(helpers.instance_clouds(
            self.obj, self.stage.key
        ).values()) + list(helpers.nested_clouds(
            self.obj, self.stage.key
        ).values()):
            helpers.remove_cloud(cloud)
        group = bpy.data.node_groups.get(nodes.group_name(self.stage.key))
        if group is not None:
            bpy.data.node_groups.remove(group)
        helper_coll = bpy.data.collections.get(helpers.COLLECTION_NAME)
        if helper_coll is not None:
            for obj in list(helper_coll.objects):
                bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.collections.remove(helper_coll)
        self.before = _stage_snapshot(self.obj, self.stage)
        self.counts_before = _datablock_counts()
        with self._fail_after(geometry_io, "sections_to_mesh"):
            with self.assertRaises(RuntimeError) as ctx:
                engine_apply._apply(
                    self.obj, self.stage, self.sections_v1,
                    self.attributes_v1, self.definitions_v1,
                )
            self._assert_rolled_back(ctx, "injected sections_to_mesh failure")
        self.assertEqual(
            helpers.definition_collections(self.obj, self.stage.key), {}
        )
        self.assertIsNone(
            bpy.data.node_groups.get(nodes.group_name(self.stage.key))
        )


if __name__ == "__main__":
    unittest.main()
