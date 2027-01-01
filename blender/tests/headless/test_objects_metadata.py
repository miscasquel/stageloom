"""Layer B: objects/1 extraction — identities, hierarchy, materials, slots."""

import unittest

import bpy
import numpy as np

from harness import ManualSession
from stageloom.blender import geometry_io, object_meta
from stageloom.blender import stack as stack_mod
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import request as engine_request
from stageloom.core import objects as core_objects


def _quad(name, material=None):
    mesh = bpy.data.meshes.new(name + "-mesh")
    mesh.from_pydata(
        [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)]
    )
    mesh.update()
    if material is not None:
        mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _collection(name, parent=None):
    coll = bpy.data.collections.new(name)
    if parent is None:
        bpy.context.scene.collection.children.link(coll)
    else:
        parent.children.link(coll)
    return coll


def _points(name, positions):
    cloud = bpy.data.pointclouds.new(name)
    cloud.resize(len(positions))
    cloud.points.foreach_set(
        "co", np.asarray(positions, dtype=np.float32).reshape(-1)
    )
    cloud.points.update()
    obj = bpy.data.objects.new(name, cloud)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _instance_holder(name, points_obj, collection):
    group = bpy.data.node_groups.new(name, "GeometryNodeTree")
    group.interface.new_socket(
        "Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
    )
    output = group.nodes.new("NodeGroupOutput")
    iono = group.nodes.new("GeometryNodeInstanceOnPoints")
    points_info = group.nodes.new("GeometryNodeObjectInfo")
    points_info.inputs["Object"].default_value = points_obj
    points_info.transform_space = "ORIGINAL"
    group.links.new(points_info.outputs["Geometry"], iono.inputs["Points"])
    source_node = group.nodes.new("GeometryNodeCollectionInfo")
    source_node.inputs["Collection"].default_value = collection
    source_node.inputs["Separate Children"].default_value = False
    source_node.inputs["Reset Children"].default_value = False
    group.links.new(source_node.outputs["Instances"], iono.inputs["Instance"])
    group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
    holder = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(holder)
    holder.modifiers.new("GN", "NODES").node_group = group
    return holder


def _prefix(holder, stage, stack_mod):
    ENGINE.prefix_memo.clear()
    ENGINE.prefix_batch.clear()
    ENGINE.prefix_batch_built = False
    engine_request._bump_epochs(None)
    return engine_request._prefix_sections(holder, stack_mod.stack_of(holder), stage)


class ObjectsExtractionTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        ENGINE.prefix_memo.clear()
        ENGINE.prefix_batch.clear()
        ENGINE.prefix_batch_built = False

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_multi_material_mesh_extracts_tables_slots_and_face_indices(self):
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        chair = bpy.context.object
        chair.name = "Chair"
        wood = bpy.data.materials.new("Wood")
        wood.diffuse_color = (0.6, 0.4, 0.2, 1.0)
        steel = bpy.data.materials.new("Steel")
        steel.diffuse_color = (0.5, 0.5, 0.5, 1.0)
        chair.data.materials.append(wood)
        chair.data.materials.append(steel)
        chair.data.polygons[1].material_index = 1
        parent = _collection("Furniture")
        child = _collection("Chairs", parent)
        for coll in list(chair.users_collection):
            coll.objects.unlink(chair)
        child.objects.link(chair)
        chair.gh_stack.stages  # property group exists through add_stage
        bpy.context.view_layer.objects.active = chair
        chair.select_set(True)
        bpy.ops.stageloom.add_stage(label="stage.000")
        stage = chair.gh_stack.stages[-1]
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(chair, stage, stack_mod)
            self.assertEqual(len(result), 5)
            _sections, geom_hash, _attrs, _defs, metadata = result
            header = object_meta.metadata_header(metadata)
            objs, colls, mats, indices = core_objects.validate_metadata(header)
            self.assertEqual(len(objs), 1)
            self.assertEqual(objs[0]["ids"], {"blender": "OBJECT:Chair"})
            self.assertEqual(objs[0]["name"], "Chair")
            self.assertEqual(objs[0]["primary_path"], ["Furniture", "Chairs"])
            self.assertEqual(objs[0]["slots"], [0, 1])
            self.assertEqual([m["name"] for m in mats], ["Wood", "Steel"])
            self.assertEqual(mats[0]["viewport_color"][:3],
                             [float(c) for c in wood.diffuse_color[:3]])
            self.assertEqual(len(indices), 1)
            self.assertEqual(indices[0]["section"], "mat.0.indices")
            self.assertIn("mat.0.indices", [s[0] for s in _sections])
            self.assertEqual(
                [c["name"] for c in colls], ["Chairs", "Furniture"]
            )
            # A material viewport colour edit moves the geometry/request hash.
            wood.diffuse_color = (0.1, 0.2, 0.3, 1.0)
            ENGINE.prefix_memo.clear()
            changed = engine_request._prefix_sections(
                chair, stack_mod.stack_of(chair), stage
            )[1]
            self.assertNotEqual(geom_hash, changed)

    def test_object_in_two_collection_paths_extracts_all_memberships(self):
        obj = _quad("Shared")
        for coll in list(obj.users_collection):
            coll.objects.unlink(obj)
        parent = _collection("Estat Actual")
        walls = _collection("Walls", parent)
        enderrocs = _collection("Enderrocs", parent)
        walls.objects.link(obj)
        enderrocs.objects.link(obj)
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.stageloom.add_stage(label="shared")
        stage = obj.gh_stack.stages[-1]
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(obj, stage, stack_mod)
            header = object_meta.metadata_header(result[4])
            objs, colls, _mats, _indices = core_objects.validate_metadata(
                header, definitions=result[3]
            )
        record = objs[0]
        names = [colls[index]["name"] for index in record["collections"]]
        self.assertEqual(set(names), {"Walls", "Enderrocs"})
        self.assertIn(
            record["primary_path"],
            (["Estat Actual", "Walls"], ["Estat Actual", "Enderrocs"]),
        )
        by_name = {coll["name"]: index for index, coll in enumerate(colls)}
        parent_index = by_name["Estat Actual"]
        self.assertEqual(colls[by_name["Walls"]]["parents"], [parent_index])
        self.assertEqual(colls[by_name["Enderrocs"]]["parents"], [parent_index])

    def test_base_object_transform_is_extracted_and_moves_the_hash(self):
        obj = _quad("Moved")
        obj.location = (1.5, -2.0, 3.25)
        obj.rotation_euler = (0.2, 0.3, 0.4)
        obj.scale = (2.0, 1.0, 0.5)
        bpy.context.view_layer.update()
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.stageloom.add_stage(label="moved")
        stage = obj.gh_stack.stages[-1]
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(obj, stage, stack_mod)
            _sections, geom_hash, _attrs, _defs, metadata = result
            header = object_meta.metadata_header(metadata)
            objs, _colls, _mats, _indices = core_objects.validate_metadata(
                header, definitions=result[3]
            )
            expected = np.asarray(obj.matrix_world, dtype=np.float32).reshape(-1)
            self.assertEqual(len(objs), 1)
            self.assertEqual(len(objs[0]["transform"]), 16)
            np.testing.assert_allclose(objs[0]["transform"], expected, atol=1e-6)
            self.assertAlmostEqual(objs[0]["transform"][3], 1.5, places=5)
            self.assertAlmostEqual(objs[0]["transform"][7], -2.0, places=5)
            self.assertAlmostEqual(objs[0]["transform"][11], 3.25, places=5)
            obj.location.x += 1.0
            bpy.context.view_layer.update()
            changed = _prefix(obj, stage, stack_mod)
            self.assertNotEqual(geom_hash, changed[1])

    def test_legacy_peer_gets_no_metadata_tables(self):
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        obj = bpy.context.object
        obj.name = "Legacy"
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.stageloom.add_stage(label="legacy")
        stage = obj.gh_stack.stages[-1]
        with ManualSession([stage.key], caps=["blocks/2"]):
            result = _prefix(obj, stage, stack_mod)
            self.assertEqual(len(result), 4)

    def test_collection_instance_keeps_member_identities_and_hierarchy(self):
        chair = _quad("Chair")
        chair_coll = _collection("Chairs")
        chair_coll.objects.link(chair)
        leg = _quad("Leg")
        root = _collection("Furniture")
        root.children.link(chair_coll)
        leg_coll = _collection("Legs", root)
        leg_coll.objects.link(leg)
        source = _collection("FurnitureInstance")
        source.children.link(chair_coll)
        source.children.link(leg_coll)
        points = _points("Points", [(0, 0, 0), (2, 0, 0)])
        holder = _instance_holder("Holder", points, source)
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        geometry = holder.evaluated_get(depsgraph).evaluated_geometry()
        context = object_meta.ExtractionContext(holder, "stage.000")
        sections, _attributes, definitions = geometry_io.geometry_set_to_sections(
            geometry, metadata=context
        )
        meta = context.finalize()
        header = object_meta.metadata_header(meta)
        objs, colls, _mats, _indices = core_objects.validate_metadata(
            header, definitions=definitions
        )
        names = {record["name"] for record in objs}
        self.assertIn("Chair", names)
        self.assertIn("Leg", names)
        self.assertIn("OBJECT:Chair", [o["ids"].get("blender") for o in objs])
        self.assertIn("OBJECT:Leg", [o["ids"].get("blender") for o in objs])
        coll_names = {record["name"] for record in colls}
        self.assertIn("Furniture", coll_names)
        self.assertIn("Chairs", coll_names)
        # The collection definition's nested member rows carry object indices.
        names_sections = {name for name, _dtype, _values in sections}
        object_sections = [name for name in names_sections if name.endswith("inst.object")]
        self.assertTrue(object_sections)
        for name in object_sections:
            row_objects = next(
                values for section_name, _dtype, values in sections
                if section_name == name
            )
            for value in row_objects:
                if int(value) != object_meta.NO_OBJECT:
                    self.assertLess(int(value), len(objs))

    def test_object_info_instance_keeps_source_identity_material_and_name(self):
        source = _quad("Source")
        paint = bpy.data.materials.new("Paint")
        paint.diffuse_color = (0.8, 0.2, 0.1, 1.0)
        source.data.materials.append(paint)
        points = _points("InstancePoints", [(0, 0, 0), (2, 0, 0)])
        group = bpy.data.node_groups.new("ObjectInfoInstance", "GeometryNodeTree")
        group.interface.new_socket(
            "Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
        )
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        source_info = group.nodes.new("GeometryNodeObjectInfo")
        source_info.inputs["Object"].default_value = source
        source_info.transform_space = "ORIGINAL"
        points_info = group.nodes.new("GeometryNodeObjectInfo")
        points_info.inputs["Object"].default_value = points
        points_info.transform_space = "ORIGINAL"
        group.links.new(source_info.outputs["Geometry"], iono.inputs["Instance"])
        group.links.new(points_info.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
        holder = _quad("Holder")
        holder.modifiers.new("GN", "NODES").node_group = group
        bpy.context.view_layer.update()
        geometry = holder.evaluated_get(
            bpy.context.evaluated_depsgraph_get()
        ).evaluated_geometry()
        context = object_meta.ExtractionContext(holder, "stage.000")
        sections, _attributes, definitions = geometry_io.geometry_set_to_sections(
            geometry, metadata=context
        )
        meta = context.finalize()
        header = object_meta.metadata_header(meta)
        objs, _colls, mats, _indices = core_objects.validate_metadata(
            header, definitions=definitions
        )
        self.assertEqual(definitions, [{"name": "Source"}])
        by_name = {record["name"]: record for record in objs}
        self.assertIn("Holder", by_name)
        self.assertIn("Source", by_name)
        source_record = by_name["Source"]
        self.assertEqual(source_record["ids"], {"blender": "OBJECT:Source"})
        self.assertEqual(source_record["kind"], "geometry")
        self.assertEqual(source_record["geometry"], {"definition": 0, "part": 0})
        self.assertEqual(
            [mats[index]["name"] for index in source_record["slots"]], ["Paint"]
        )
        self.assertFalse(
            any(not record["name"] and record["kind"] == "instance" for record in objs)
        )
        source_index = objs.index(source_record)
        row_objects = next(
            values for name, _dtype, values in sections if name == "inst.object"
        )
        self.assertEqual(list(row_objects), [source_index, source_index])

    def test_helper_provenance_normalizes_to_original_identity(self):
        _quad("Chair")
        helper = _quad("Chair-stage.000")
        object_meta.stamp_helper(
            helper,
            {"ids": {"blender": "OBJECT:Chair"}, "name": "Chair",
             "collections": [], "slots": [], "kind": "geometry",
             "geometry": "base"},
            stage_key="stage.000", stage_id="stack",
        )
        ids, name, materialized, origin = object_meta.record_identity(helper)
        self.assertEqual(ids, {"blender": "OBJECT:Chair"})
        self.assertEqual(name, "Chair")
        self.assertEqual(materialized, "Chair-stage.000")
        self.assertEqual(origin, {"blender": "OBJECT:Chair"})


if __name__ == "__main__":
    unittest.main()
