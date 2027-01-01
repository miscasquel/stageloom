"""Layer B: objects/1 apply, reconciliation, rollback and stage lifecycle."""

import copy
import unittest

import bpy
import numpy as np

from harness import ManualSession
from stageloom.blender import geometry_io, helpers, nodes, object_meta
from stageloom.blender import stack as stack_mod
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import apply as engine_apply
from stageloom.blender.engine import lifecycle as engine_lifecycle
from stageloom.blender.engine import request as engine_request


def _scene_two_materials():
    bpy.ops.mesh.primitive_cube_add(size=2.0)
    obj = bpy.context.object
    obj.name = "Chair"
    wood = bpy.data.materials.new("Wood")
    wood.diffuse_color = (0.6, 0.4, 0.2, 1.0)
    steel = bpy.data.materials.new("Steel")
    steel.diffuse_color = (0.5, 0.5, 0.5, 1.0)
    obj.data.materials.append(wood)
    obj.data.materials.append(steel)
    obj.data.polygons[1].material_index = 1
    parent = bpy.data.collections.new("Furniture")
    bpy.context.scene.collection.children.link(parent)
    child = bpy.data.collections.new("Chairs")
    parent.children.link(child)
    for coll in list(obj.users_collection):
        coll.objects.unlink(obj)
    child.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    return obj, wood, steel


def _add_stage(obj, label):
    bpy.ops.stageloom.add_stage(label=label)
    return obj.gh_stack.stages[-1]


def _prefix(obj, stage):
    ENGINE.prefix_memo.clear()
    ENGINE.prefix_batch.clear()
    ENGINE.prefix_batch_built = False
    engine_request._bump_epochs(None)
    return engine_request._prefix_sections(obj, stack_mod.stack_of(obj), stage)


def _frame(result, section_names=None):
    sections, _hash, attrs, defs = result[:4]
    metadata = result[4] if len(result) > 4 else None
    secmap = {
        name: np.asarray(values)
        for name, _dtype, values in sections
    }
    if section_names is not None:
        keep = set(section_names)
        sections = [entry for entry in sections if entry[0] in keep]
        secmap = {name: value for name, value in secmap.items() if name in keep}
    return sections, secmap, attrs, defs, metadata


class ObjectsApplyTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        ENGINE.prefix_memo.clear()
        ENGINE.prefix_batch.clear()
        ENGINE.prefix_batch_built = False

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_apply_creates_named_prototype_tree_and_reuses_unchanged_materials(self):
        obj, wood, steel = _scene_two_materials()
        stage = _add_stage(obj, "stage.000")
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(obj, stage)
            sections, secmap, attrs, defs, metadata = _frame(result)
            hdr = object_meta.metadata_header(metadata)
            engine_apply._apply(
                obj, stage, secmap, attrs, defs,
                metadata_header_value=hdr,
            )
        prototypes = object_meta.owned_prototypes(obj, stage.key)
        self.assertEqual([p.name for p in prototypes], ["Chair-stage.000"])
        proto = prototypes[0]
        self.assertEqual(
            [slot.material.name if slot.material else None for slot in proto.material_slots],
            ["Wood", "Steel"],
        )
        self.assertEqual([c.name for c in proto.users_collection], ["Chairs-stage.000"])
        self.assertEqual(
            {c.name for c in object_meta.owned_stage_collections(obj, stage.key)},
            {"Furniture-stage.000", "Chairs-stage.000"},
        )
        # Unchanged materials are reused, not copied; per-face index survived.
        self.assertIs(proto.material_slots[0].material, wood)
        self.assertEqual(proto.data.polygons[1].material_index, 1)
        self.assertIsNone(bpy.data.materials.get("Wood-stage.000"))
        # The geometry datablock itself carries the materials, not only an
        # object-linked slot: Geometry Nodes output and the renderer read it.
        helper = helpers.helper_for(obj, stage.key, "mesh")
        self.assertIs(helper.data, proto.data)
        self.assertEqual(
            [material.name if material else None for material in helper.data.materials],
            ["Wood", "Steel"],
        )
        self.assertEqual(
            [slot.link for slot in proto.material_slots],
            ["DATA", "DATA"],
        )
        bpy.context.view_layer.update()
        evaluated = obj.evaluated_get(
            bpy.context.evaluated_depsgraph_get()
        ).evaluated_geometry()
        self.assertEqual(
            [material.name if material else None
             for material in evaluated.mesh.materials],
            ["Wood", "Steel"],
        )

    def test_geometry_output_skips_empty_kinds_and_uses_the_staged_name(self):
        obj, _wood, _steel = _scene_two_materials()
        stage = _add_stage(obj, "stage.000")
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(obj, stage)
            _sections, secmap, attrs, defs, metadata = _frame(result)
            hdr = object_meta.metadata_header(metadata)
            engine_apply._apply(
                obj, stage, secmap, attrs, defs,
                metadata_header_value=hdr,
            )
        helper = helpers.helper_for(obj, stage.key, "mesh")
        group = bpy.data.node_groups.get(nodes.group_name(stage.key))
        name_nodes = [
            node for node in group.nodes
            if node.bl_idname == "GeometryNodeSetGeometryName"
        ]
        self.assertEqual(len(name_nodes), 1)
        self.assertEqual(
            name_nodes[0].inputs["Name"].default_value, "Chair-stage.000"
        )
        referenced = [
            node.inputs["Object"].default_value
            for node in group.nodes
            if node.bl_idname == "GeometryNodeObjectInfo"
        ]
        self.assertEqual(referenced, [helper])
        self.assertFalse(
            any(node.inputs["Object"].default_value
                for node in group.nodes
                if node.bl_idname == "GeometryNodeObjectInfo"
                and node.inputs["Object"].default_value is not None
                and node.inputs["Object"].default_value.type in ("CURVE", "POINTCLOUD"))
        )
        bpy.context.view_layer.update()
        geometry = obj.evaluated_get(
            bpy.context.evaluated_depsgraph_get()
        ).evaluated_geometry()
        self.assertEqual(geometry.name, "Chair-stage.000")
        self.assertIsNotNone(geometry.mesh)
        self.assertIsNone(geometry.curves)
        self.assertIsNone(geometry.pointcloud)

    def test_changed_material_is_stage_suffixed_copy_and_style_only_skips_geometry(self):
        obj, wood, steel = _scene_two_materials()
        stage = _add_stage(obj, "stage.000")
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(obj, stage)
            sections, secmap, attrs, defs, metadata = _frame(result)
            hdr = object_meta.metadata_header(metadata)
            engine_apply._apply(obj, stage, secmap, attrs, defs,
                                metadata_header_value=hdr)
            changed = copy.deepcopy(metadata)
            for material in changed["materials"]:
                if material["name"] == "Wood":
                    material["viewport_color"] = [0.1, 0.2, 0.3, 1.0]
            hdr2 = object_meta.metadata_header(changed)
            original_writer = geometry_io.sections_to_mesh

            def refuse(*_args, **_kwargs):
                raise AssertionError("style-only apply rewrote geometry")

            geometry_io.sections_to_mesh = refuse
            try:
                engine_apply._apply_metadata_only(
                    obj, stage, secmap, attrs, defs, metadata_header_value=hdr2
                )
            finally:
                geometry_io.sections_to_mesh = original_writer
        proto = object_meta.owned_prototypes(obj, stage.key)[0]
        self.assertEqual(
            [slot.material.name for slot in proto.material_slots],
            ["Wood-stage.000", "Steel"],
        )
        copy_mat = bpy.data.materials["Wood-stage.000"]
        self.assertAlmostEqual(copy_mat.diffuse_color[0], 0.1, places=5)
        self.assertAlmostEqual(copy_mat.diffuse_color[1], 0.2, places=5)
        self.assertAlmostEqual(copy_mat.diffuse_color[2], 0.3, places=5)
        # The source material was never mutated.
        self.assertAlmostEqual(wood.diffuse_color[0], 0.6, places=5)
        self.assertAlmostEqual(wood.diffuse_color[1], 0.4, places=5)

    def test_two_stages_have_independent_prototypes_and_materials(self):
        obj, _wood, _steel = _scene_two_materials()
        stage_a = _add_stage(obj, "stage.000")
        stage_b = _add_stage(obj, "stage.001")
        with ManualSession([stage_a.key, stage_b.key],
                           caps=["objects/1", "blocks/2"]):
            base = _frame(_prefix(obj, stage_a))
            for stage in (stage_a, stage_b):
                sections, secmap, attrs, defs, metadata = base
                changed = copy.deepcopy(metadata)
                for material in changed["materials"]:
                    if material["name"] == "Wood":
                        material["viewport_color"] = [0.1, 0.2, 0.3, 1.0]
                hdr = object_meta.metadata_header(changed)
                engine_apply._apply(obj, stage, secmap, attrs, defs,
                                    metadata_header_value=hdr)
        names = {p.name for p in bpy.data.objects}
        self.assertIn("Chair-stage.000", names)
        self.assertIn("Chair-stage.001", names)
        self.assertIn("Furniture-stage.000", bpy.data.collections)
        self.assertIn("Furniture-stage.001", bpy.data.collections)
        self.assertIn("Wood-stage.000", bpy.data.materials)
        self.assertIn("Wood-stage.001", bpy.data.materials)

    def test_failed_apply_rolls_back_names_and_materials(self):
        obj, wood, _steel = _scene_two_materials()
        stage = _add_stage(obj, "stage.000")
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(obj, stage)
            sections, secmap, attrs, defs, metadata = _frame(result)
            hdr = object_meta.metadata_header(metadata)
            engine_apply._apply(obj, stage, secmap, attrs, defs,
                                metadata_header_value=hdr)
            changed = copy.deepcopy(metadata)
            for material in changed["materials"]:
                if material["name"] == "Wood":
                    material["viewport_color"] = [0.1, 0.2, 0.3, 1.0]
            hdr2 = object_meta.metadata_header(changed)
            original_group = nodes.ensure_group

            def fail_group(*_args, **_kwargs):
                raise RuntimeError("injected failure")

            nodes.ensure_group = fail_group
            try:
                with self.assertRaises(RuntimeError):
                    engine_apply._apply(obj, stage, secmap, attrs, defs,
                                        metadata_header_value=hdr2)
            finally:
                nodes.ensure_group = original_group
        proto = object_meta.owned_prototypes(obj, stage.key)[0]
        self.assertEqual(proto.name, "Chair-stage.000")
        self.assertEqual(
            [slot.material.name for slot in proto.material_slots],
            ["Wood", "Steel"],
        )
        self.assertIsNone(bpy.data.materials.get("Wood-stage.000"))
        self.assertAlmostEqual(wood.diffuse_color[0], 0.6, places=5)
        self.assertAlmostEqual(wood.diffuse_color[1], 0.4, places=5)

    def test_stage_rename_and_delete_reflect_on_owned_datablocks(self):
        obj, _wood, _steel = _scene_two_materials()
        stage = _add_stage(obj, "stage.000")
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(obj, stage)
            _sections, secmap, attrs, defs, metadata = _frame(result)
            hdr = object_meta.metadata_header(metadata)
            engine_apply._apply(obj, stage, secmap, attrs, defs,
                                metadata_header_value=hdr)
        stage.name = "panels"
        engine_lifecycle._reconcile_stage_names()
        self.assertEqual(stage.key, "panels")
        self.assertIn("Chair-panels", bpy.data.objects)
        self.assertIn("Furniture-panels", bpy.data.collections)
        group = bpy.data.node_groups.get(nodes.group_name(stage.key))
        name_nodes = [
            node for node in group.nodes
            if node.bl_idname == "GeometryNodeSetGeometryName"
        ]
        self.assertEqual(len(name_nodes), 1)
        self.assertEqual(name_nodes[0].inputs["Name"].default_value, "Chair-panels")
        object_meta.remove_stage_objects(obj, "panels")
        self.assertNotIn("Chair-panels", bpy.data.objects)
        self.assertNotIn("Furniture-panels", bpy.data.collections)

    def test_object_info_instance_member_keeps_name_data_and_material(self):
        bpy.ops.mesh.primitive_cube_add(size=1.0)
        source = bpy.context.object
        source.name = "Source"
        paint = bpy.data.materials.new("Paint")
        paint.diffuse_color = (0.8, 0.2, 0.1, 1.0)
        source.data.materials.append(paint)
        cloud = bpy.data.pointclouds.new("InstancePoints")
        cloud.resize(2)
        cloud.points.foreach_set(
            "co", np.asarray([0, 0, 0, 2, 0, 0], dtype=np.float32)
        )
        cloud.points.update()
        points_obj = bpy.data.objects.new("InstancePoints", cloud)
        bpy.context.scene.collection.objects.link(points_obj)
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
        points_info.inputs["Object"].default_value = points_obj
        points_info.transform_space = "ORIGINAL"
        group.links.new(source_info.outputs["Geometry"], iono.inputs["Instance"])
        group.links.new(points_info.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        holder = bpy.context.object
        holder.name = "Holder"
        holder.modifiers.new("GN", "NODES").node_group = group
        bpy.context.view_layer.objects.active = holder
        holder.select_set(True)
        stage = _add_stage(holder, "stage.000")
        with ManualSession([stage.key], caps=["objects/1", "blocks/2"]):
            result = _prefix(holder, stage)
            _sections, secmap, attrs, defs, metadata = _frame(result)
            self.assertEqual(
                {record["name"] for record in metadata["objects"]},
                {"Holder", "Source"},
            )
            hdr = object_meta.metadata_header(metadata)
            engine_apply._apply(
                holder, stage, secmap, attrs, defs,
                metadata_header_value=hdr,
            )
        prototypes = {
            proto.name: proto
            for proto in object_meta.owned_prototypes(holder, stage.key)
        }
        self.assertEqual(set(prototypes), {"Holder-stage.000", "Source-stage.000"})
        source_proto = prototypes["Source-stage.000"]
        self.assertEqual(
            [slot.material.name if slot.material else None
             for slot in source_proto.material_slots],
            ["Paint"],
        )
        self.assertEqual(
            [material.name if material else None
             for material in source_proto.data.materials],
            ["Paint"],
        )
        definition_helper = bpy.data.objects[
            helpers.definition_name(holder, stage.key, 0, "mesh")
        ]
        self.assertIs(definition_helper.data, source_proto.data)
        self.assertIs(source_proto.data.materials[0], paint)
        group_node = bpy.data.node_groups[nodes.group_name(stage.key)]
        definition_names = {
            node.name: node.inputs["Name"].default_value
            for node in group_node.nodes
            if node.bl_idname == "GeometryNodeSetGeometryName"
        }
        self.assertEqual(
            definition_names.get("Set Geometry Name def0"), "Source-stage.000"
        )
        bpy.context.view_layer.update()
        geometry = holder.evaluated_get(
            bpy.context.evaluated_depsgraph_get()
        ).evaluated_geometry()
        self.assertEqual(geometry.name, "Holder-stage.000")
        references = list(geometry.instance_references())
        self.assertEqual(len(references), 1)
        self.assertEqual(references[0].name, "Source-stage.000")
        self.assertEqual(
            [material.name if material else None
             for material in references[0].mesh.materials],
            ["Paint"],
        )

    def test_shared_definition_two_objects_keep_distinct_ids_names_and_styles(self):
        # Build a frame with two object records referencing the same geometry
        # definition part but different one-slot materials.
        mesh_sections = [
            ("idef.0.mesh.verts", "f32", np.asarray(
                [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0], dtype=np.float32)),
            ("idef.0.mesh.face_counts", "u32", np.asarray([4], dtype=np.uint32)),
            ("idef.0.mesh.face_indices", "u32", np.asarray([0, 1, 2, 3], dtype=np.uint32)),
            ("inst.ref_def", "u32", np.asarray([0, 0], dtype=np.uint32)),
            ("inst.transforms", "f32", np.asarray(
                [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1,
                 1, 0, 0, 2, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
                dtype=np.float32)),
            ("inst.object", "u32", np.asarray([0, 1], dtype=np.uint32)),
        ]
        header = {
            "definitions": [{"name": "Shared"}],
            "collections": [
                {"ids": {"blender": "COLLECTION:Root"}, "name": "Root",
                 "parents": [], "children": [], "objects": [0, 1]},
            ],
            "objects": [
                {"ids": {"blender": "OBJECT:Left"}, "name": "Left",
                 "collections": [0], "primary_path": ["Root"],
                 "kind": "geometry",
                 "geometry": {"definition": 0, "part": 0}, "slots": [0]},
                {"ids": {"blender": "OBJECT:Right"}, "name": "Right",
                 "collections": [0], "primary_path": ["Root"],
                 "kind": "geometry",
                 "geometry": {"definition": 0, "part": 0}, "slots": [1]},
            ],
            "materials": [
                {"ids": {"blender": "MATERIAL:Red"}, "name": "Red",
                 "viewport_color": [0.8, 0.1, 0.1, 1.0],
                 "base_color": [0.8, 0.8, 0.8, 1.0],
                 "emission_color": [1.0, 1.0, 1.0, 1.0]},
                {"ids": {"blender": "MATERIAL:Blue"}, "name": "Blue",
                 "viewport_color": [0.1, 0.1, 0.8, 1.0],
                 "base_color": [0.8, 0.8, 0.8, 1.0],
                 "emission_color": [1.0, 1.0, 1.0, 1.0]},
            ],
        }
        red = bpy.data.materials.new("Red")
        red.diffuse_color = (0.8, 0.1, 0.1, 1.0)
        blue = bpy.data.materials.new("Blue")
        blue.diffuse_color = (0.1, 0.1, 0.8, 1.0)
        bpy.ops.mesh.primitive_cube_add(size=1.0)
        obj = bpy.context.object
        obj.name = "Carrier"
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        stage = _add_stage(obj, "stage.000")
        secmap = {name: values for name, _dtype, values in mesh_sections}
        engine_apply._apply(
            obj, stage, secmap, [], header["definitions"],
            metadata_header_value=header,
        )
        protos = {p.name: p for p in object_meta.owned_prototypes(obj, stage.key)}
        self.assertEqual(set(protos), {"Left-stage.000", "Right-stage.000"})
        self.assertEqual(protos["Left-stage.000"].material_slots[0].material.name, "Red")
        self.assertEqual(protos["Right-stage.000"].material_slots[0].material.name, "Blue")
        self.assertIsNot(protos["Left-stage.000"].data, None)
        # Both prototypes share the definition geometry datablock.
        self.assertEqual(protos["Left-stage.000"].data, protos["Right-stage.000"].data)
        ids = [
            object_meta.record_identity(p)[0] for p in protos.values()
        ]
        self.assertNotEqual(ids[0], ids[1])


    def test_collection_instance_extraction_applies_into_stage_tree(self):
        def quad(name):
            mesh = bpy.data.meshes.new(name + "-mesh")
            mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
            mesh.update()
            obj = bpy.data.objects.new(name, mesh)
            bpy.context.scene.collection.objects.link(obj)
            return obj

        chair = quad("Chair")
        leg = quad("Leg")
        parent = bpy.data.collections.new("Furniture")
        bpy.context.scene.collection.children.link(parent)
        children = bpy.data.collections.new("Chairs")
        parent.children.link(children)
        children.objects.link(chair)
        children.objects.link(leg)
        source = bpy.data.collections.new("Instance")
        bpy.context.scene.collection.children.link(source)
        source.children.link(children)
        points = bpy.data.pointclouds.new("Points")
        points.resize(1)
        points.points.foreach_set("co", np.asarray([0, 0, 0], dtype=np.float32))
        points.points.update()
        points_obj = bpy.data.objects.new("PointsObj", points)
        bpy.context.scene.collection.objects.link(points_obj)
        group = bpy.data.node_groups.new("HolderGroup", "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        info = group.nodes.new("GeometryNodeObjectInfo")
        info.inputs["Object"].default_value = points_obj
        info.transform_space = "ORIGINAL"
        group.links.new(info.outputs["Geometry"], iono.inputs["Points"])
        collection_info = group.nodes.new("GeometryNodeCollectionInfo")
        collection_info.inputs["Collection"].default_value = source
        collection_info.inputs["Separate Children"].default_value = False
        collection_info.inputs["Reset Children"].default_value = False
        group.links.new(collection_info.outputs["Instances"], iono.inputs["Instance"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
        holder = bpy.data.objects.new("Holder", None)
        bpy.context.scene.collection.objects.link(holder)
        holder.modifiers.new("GN", "NODES").node_group = group
        bpy.context.view_layer.update()
        geometry = holder.evaluated_get(
            bpy.context.evaluated_depsgraph_get()
        ).evaluated_geometry()
        context = object_meta.ExtractionContext(holder, "stage.000")
        sections, attributes, definitions = geometry_io.geometry_set_to_sections(
            geometry, metadata=context
        )
        metadata = context.finalize()

        bpy.ops.mesh.primitive_cube_add(size=1.0)
        carrier = bpy.context.object
        carrier.name = "Carrier"
        bpy.context.view_layer.objects.active = carrier
        carrier.select_set(True)
        stage = _add_stage(carrier, "stage.000")
        secmap = {name: values for name, _dtype, values in sections}
        engine_apply._apply(
            carrier, stage, secmap, attributes, definitions,
            metadata_header_value=object_meta.metadata_header(metadata),
        )
        names = {p.name for p in object_meta.owned_prototypes(carrier, stage.key)}
        self.assertIn("Chair-stage.000", names)
        self.assertIn("Leg-stage.000", names)
        # The carrying object and the node-generated collection wrapper are
        # represented too; every authored member kept its own identity/name.
        self.assertTrue(any(name.startswith("Chair") for name in names))
        self.assertTrue(any(name.startswith("Leg") for name in names))

if __name__ == "__main__":
    unittest.main()
