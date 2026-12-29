"""Layer B: Blender instances <-> Grasshopper blocks (protocol §5.2)."""

import os
import time
import unittest

import bpy
import numpy as np

from harness import ManualSession
from stageloom.blender import geometry_io  # noqa: E402
from stageloom.core import codec  # noqa: E402
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import apply as engine_apply
from stageloom.blender.engine import request as engine_request
from stageloom.blender.engine import triggers as engine_triggers
from stageloom.blender import nodes
from stageloom.blender import server


def _quad(name):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(
        [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)]
    )
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _collection(name, *objects):
    coll = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(coll)
    for obj in objects:
        coll.objects.link(obj)
    return coll


def _points(name, positions, rotations=None, scales=None):
    cloud = bpy.data.pointclouds.new(name)
    cloud.resize(len(positions))
    cloud.points.foreach_set(
        "co", np.asarray(positions, dtype=np.float32).reshape(-1)
    )
    if rotations is not None:
        attr = cloud.attributes.new("rotation", "QUATERNION", "POINT")
        for i, quat in enumerate(rotations):
            attr.data[i].value = quat
    if scales is not None:
        attr = cloud.attributes.new("scale", "FLOAT_VECTOR", "POINT")
        for i, scale in enumerate(scales):
            attr.data[i].vector = scale
    cloud.points.update()
    obj = bpy.data.objects.new(name, cloud)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _instance_holder(name, points_obj, source, source_kind="collection",
                     separate_children=False):
    """An empty object whose GN modifier instances ``source`` at ``points_obj``'s
    points. ``source_kind`` selects the reference shape: a Collection (the
    Collection Info shape) or an Object (an Object Info shape).
    ``separate_children`` turns on the Collection Info mode that emits one
    instance per member (protocol §5.2 multi-part definitions)."""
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

    if source_kind == "collection":
        source_node = group.nodes.new("GeometryNodeCollectionInfo")
        source_node.inputs["Collection"].default_value = source
        source_node.inputs["Separate Children"].default_value = separate_children
        source_node.inputs["Reset Children"].default_value = False
        group.links.new(source_node.outputs["Instances"], iono.inputs["Instance"])
    else:
        source_node = group.nodes.new("GeometryNodeObjectInfo")
        source_node.inputs["Object"].default_value = source
        source_node.transform_space = "ORIGINAL"
        group.links.new(source_node.outputs["Geometry"], iono.inputs["Instance"])

    nattr_rot = group.nodes.new("GeometryNodeInputNamedAttribute")
    nattr_rot.data_type = "QUATERNION"
    nattr_rot.inputs["Name"].default_value = "rotation"
    nattr_scale = group.nodes.new("GeometryNodeInputNamedAttribute")
    nattr_scale.data_type = "FLOAT_VECTOR"
    nattr_scale.inputs["Name"].default_value = "scale"
    # Wire the fields only when the points carry them: a wired-but-missing
    # attribute evaluates to its zero value, which is a degenerate transform.
    if points_obj.data.attributes.get("rotation") is not None:
        group.links.new(nattr_rot.outputs["Attribute"], iono.inputs["Rotation"])
    if points_obj.data.attributes.get("scale") is not None:
        group.links.new(nattr_scale.outputs["Attribute"], iono.inputs["Scale"])

    group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
    holder = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(holder)
    holder.modifiers.new("GN", "NODES").node_group = group
    return holder


def _object_instance_group(name, target, points_obj):
    """A GN group that instances one object at another object's points."""
    group = bpy.data.node_groups.new(name, "GeometryNodeTree")
    group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    group.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    source = group.nodes.new("NodeGroupInput")
    output = group.nodes.new("NodeGroupOutput")
    iono = group.nodes.new("GeometryNodeInstanceOnPoints")
    join = group.nodes.new("GeometryNodeJoinGeometry")
    instance_info = group.nodes.new("GeometryNodeObjectInfo")
    instance_info.inputs["Object"].default_value = target
    instance_info.transform_space = "ORIGINAL"
    points_info = group.nodes.new("GeometryNodeObjectInfo")
    points_info.inputs["Object"].default_value = points_obj
    points_info.transform_space = "ORIGINAL"
    group.links.new(instance_info.outputs["Geometry"], iono.inputs["Instance"])
    group.links.new(points_info.outputs["Geometry"], iono.inputs["Points"])
    group.links.new(source.outputs["Geometry"], join.inputs["Geometry"])
    group.links.new(iono.outputs["Instances"], join.inputs["Geometry"])
    group.links.new(join.outputs["Geometry"], output.inputs["Geometry"])
    return group


def _serialize(holder, **kwargs):
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    geometry = holder.evaluated_get(depsgraph).evaluated_geometry()
    return geometry_io.geometry_set_to_sections(geometry, **kwargs)


def _by_name(sections):
    return {name: np.asarray(values) for name, _dtype, values in sections}


def _section_names(sections):
    return [name for name, _dtype, _values in sections]


def _assert_unique_section_names(case, sections):
    names = _section_names(sections)
    duplicates = sorted({name for name in names if names.count(name) > 1})
    case.assertEqual(duplicates, [], "duplicate section names: %r" % duplicates)


def _offset_mesh(obj, x):
    """Move a member's authored vertices inside its mesh, not its object: a
    member transform would ride an instance row and stop the definition from
    hoisting into parts."""
    for vertex in obj.data.vertices:
        vertex.co.x += x
    obj.data.update()


class InstanceReadTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)

    def test_collection_instance_becomes_a_definition(self):
        quad = _quad("read-quad")
        attr = quad.data.attributes.new("load", "FLOAT", "POINT")
        attr.data.foreach_set("value", np.array([0.5, 1.0, 1.5, 2.0], dtype=np.float32))
        coll = _collection("ProtoColl", quad)
        points = _points("Pts", [(0, 0, 0), (3, 0, 0)])
        holder = _instance_holder("Holder", points, coll, "collection")

        sections, attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        # The collection is one definition; each member is its own definition
        # placed by a row (a member's own transform applies).
        self.assertEqual([entry["name"] for entry in definitions], ["ProtoColl", "read-quad"])
        self.assertIn("idef.1.mesh.verts", by_name)
        self.assertEqual(by_name["idef.1.mesh.verts"].shape, (4, 3))
        self.assertEqual(by_name["idef.1.mesh.face_counts"].shape, (1,))
        self.assertEqual(list(by_name["idef.0.inst.ref_def"]), [1])
        np.testing.assert_allclose(
            by_name["idef.0.inst.transforms"].reshape(4, 4), np.eye(4), atol=1e-6
        )

        # The per-member attribute carries the member's definition index.
        load = [a for a in attributes if a["name"] == "load"]
        self.assertEqual(len(load), 1)
        self.assertEqual(load[0]["definition"], 1)
        self.assertTrue(load[0]["section"].startswith("idef.1.attr."))
        self.assertEqual(list(by_name[load[0]["section"]]), [0.5, 1.0, 1.5, 2.0])

        # Two top rows, one definition.
        self.assertEqual(list(by_name["inst.ref_def"]), [0, 0])
        transforms = by_name["inst.transforms"].reshape(-1, 16)
        self.assertEqual(transforms.shape, (2, 16))
        # Row-major, translation in the fourth column (protocol §5.2).
        self.assertEqual([transforms[0][3], transforms[0][7], transforms[0][11]], [0.0, 0.0, 0.0])
        self.assertEqual([transforms[1][3], transforms[1][7], transforms[1][11]], [3.0, 0.0, 0.0])
        np.testing.assert_allclose(transforms[0].reshape(4, 4), np.eye(4), atol=1e-6)

    def test_a_collection_member_transform_rides_its_row(self):
        # Blender applies a member's own transform when instancing a collection;
        # the wire carries it as the member's placement row.
        member = _quad("member-moved")
        member.location.x = 5.0
        coll = _collection("MovedColl", member)
        points = _points("MovedPts", [(0, 0, 0)])
        holder = _instance_holder("MovedHolder", points, coll, "collection")

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)
        self.assertEqual([entry["name"] for entry in definitions], ["MovedColl", "member-moved"])
        row = by_name["idef.0.inst.transforms"].reshape(4, 4)
        self.assertEqual([row[0][3], row[1][3], row[2][3]], [5.0, 0.0, 0.0])

    def test_two_collection_members_keep_separate_definitions(self):
        # Two members must not collapse into one definition with colliding
        # section names; all but one member was lost, and Python and the GH
        # codec disagreed on which survived.
        first = _quad("two-a")
        second = _quad("two-b")
        second.location.x = 10.0
        coll = _collection("TwoColl", first, second)
        points = _points("TwoPts", [(0, 0, 0)])
        holder = _instance_holder("TwoHolder", points, coll, "collection")

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)
        self.assertEqual([entry["name"] for entry in definitions], ["TwoColl", "two-a", "two-b"])
        self.assertEqual(by_name["idef.1.mesh.verts"].shape, (4, 3))
        self.assertEqual(by_name["idef.2.mesh.verts"].shape, (4, 3))
        self.assertEqual(list(by_name["idef.0.inst.ref_def"]), [1, 2])
        rows = by_name["idef.0.inst.transforms"].reshape(-1, 16)
        self.assertEqual([rows[1][3], rows[1][7], rows[1][11]], [10.0, 0.0, 0.0])

    def test_separate_children_with_two_members_emits_parts(self):
        # The audit's failing case: two members hoisted into one definition
        # used to write two `idef.0.mesh.verts` sections and collapse to one.
        first = _quad("parts-a")
        second = _quad("parts-b")
        _offset_mesh(second, 10.0)
        coll = _collection("PartsColl", first, second)
        points = _points("PartsPts", [(0, 0, 0), (3, 0, 0)])
        holder = _instance_holder(
            "PartsHolder", points, coll, separate_children=True
        )

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        self.assertEqual(definitions, [{"name": "PartsColl", "parts": 2}])
        # The same reference on two rows is still one definition (§5.2).
        self.assertEqual(list(by_name["inst.ref_def"]), [0, 0])
        self.assertEqual(by_name["inst.transforms"].reshape(-1, 16).shape, (2, 16))
        self.assertEqual(
            sorted(
                name.split(".")[2]
                for name in by_name
                if name.startswith("idef.0.") and name.endswith(".mesh.verts")
            ),
            ["0", "1"],
        )
        self.assertIn("idef.0.0.mesh.face_counts", by_name)
        self.assertIn("idef.0.1.mesh.face_indices", by_name)
        self.assertFalse(
            any(name.startswith("idef.0.mesh.") for name in by_name),
            "a multi-part definition must not also use the single-part namespace",
        )
        # Each part carries its own member's vertices: the mesh offset inside
        # the second member shows up only in part 1.
        spans = sorted(
            float(by_name["idef.0.%d.mesh.verts" % part][:, 0].max())
            for part in (0, 1)
        )
        self.assertEqual(spans, [1.0, 11.0])
        _assert_unique_section_names(self, sections)

    def test_separate_children_mixes_an_object_and_a_child_collection(self):
        # One direct object member plus one child collection: the object is the
        # definition's geometry and the collection's content is a nested row,
        # so this stays single-part with no duplicate names.
        cube = _quad("mixed-cube")
        _offset_mesh(cube, 4.0)
        child = bpy.data.collections.new("MixedChild")
        bpy.context.scene.collection.children.link(child)
        child.objects.link(cube)
        outer = bpy.data.collections.new("MixedOuter")
        bpy.context.scene.collection.children.link(outer)
        outer.objects.link(_quad("mixed-quad"))
        outer.children.link(child)
        points = _points("MixedPts", [(0, 0, 0)])
        holder = _instance_holder(
            "MixedHolder", points, outer, separate_children=True
        )

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        self.assertEqual(
            [entry["name"] for entry in definitions],
            ["MixedOuter", "mixed-cube"],
        )
        self.assertNotIn("parts", definitions[0])
        self.assertIn("idef.0.mesh.verts", by_name)
        self.assertIn("idef.1.mesh.verts", by_name)
        self.assertEqual(list(by_name["idef.0.inst.ref_def"]), [1])
        np.testing.assert_allclose(
            by_name["idef.0.inst.transforms"].reshape(4, 4), np.eye(4), atol=1e-6
        )
        _assert_unique_section_names(self, sections)

    def test_separate_children_keeps_two_levels_of_nesting_in_a_part(self):
        # A hoisted two-member definition whose first member instances another
        # object: the parts stay at definition level and the member's own
        # placements are the definition's `idef.<i>.inst.*` rows (§5.2).
        sphere = _quad("deep-sphere")
        inner_points = _points("deep-points", [(0, 0, 0), (2, 0, 0)])
        cube = _quad("deep-cube")
        cube.modifiers.new("GN", "NODES").node_group = _object_instance_group(
            "deep-group", sphere, inner_points
        )
        coll = _collection("DeepColl", cube, _quad("deep-plain"))
        points = _points("DeepPts", [(0, 0, 0)])
        holder = _instance_holder(
            "DeepHolder", points, coll, separate_children=True
        )

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        self.assertEqual(definitions[0], {"name": "DeepColl", "parts": 2})
        self.assertEqual(
            [entry["name"] for entry in definitions[1:]], ["deep-sphere"]
        )
        self.assertIn("idef.0.0.mesh.verts", by_name)
        self.assertIn("idef.0.1.mesh.verts", by_name)
        self.assertNotIn("idef.0.0.inst.ref_def", by_name)
        self.assertEqual(list(by_name["idef.0.inst.ref_def"]), [1, 1])
        nested = by_name["idef.0.inst.transforms"].reshape(-1, 16)
        self.assertEqual([nested[0][3], nested[1][3]], [0.0, 2.0])
        _assert_unique_section_names(self, sections)

    def test_separate_children_keeps_an_empty_part(self):
        empty = bpy.data.objects.new("empty-part", bpy.data.meshes.new("empty-part-mesh"))
        bpy.context.scene.collection.objects.link(empty)
        filled = _quad("filled-part")
        coll = _collection("EmptyPartColl", empty, filled)
        points = _points("EmptyPartPts", [(0, 0, 0)])
        holder = _instance_holder(
            "EmptyPartHolder", points, coll, separate_children=True
        )

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        # The empty member is still a part: the count is two and the index
        # sequence is complete even though one part carries no geometry.
        self.assertEqual(definitions, [{"name": "EmptyPartColl", "parts": 2}])
        with_geometry = [
            part
            for part in (0, 1)
            if "idef.0.%d.mesh.verts" % part in by_name
        ]
        self.assertEqual(len(with_geometry), 1)
        self.assertEqual(list(by_name["inst.ref_def"]), [0])
        _assert_unique_section_names(self, sections)

    def test_a_part_attribute_carries_its_definition_and_part(self):
        first = _quad("part-attr-a")
        second = _quad("part-attr-b")
        _offset_mesh(second, 10.0)
        load = second.data.attributes.new("load", "FLOAT", "POINT")
        load.data.foreach_set(
            "value", np.array([5.0, 6.0, 7.0, 8.0], dtype=np.float32)
        )
        coll = _collection("PartAttrColl", first, second)
        points = _points("PartAttrPts", [(0, 0, 0)])
        holder = _instance_holder(
            "PartAttrHolder", points, coll, separate_children=True
        )

        sections, attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)
        found = [entry for entry in attributes if entry["name"] == "load"]

        self.assertEqual(definitions, [{"name": "PartAttrColl", "parts": 2}])
        self.assertEqual(len(found), 1)
        descriptor = found[0]
        self.assertEqual(descriptor["definition"], 0)
        self.assertIn(descriptor["part"], (0, 1))
        prefix = "idef.0.%d." % descriptor["part"]
        self.assertTrue(descriptor["section"].startswith(prefix + "attr."))
        np.testing.assert_allclose(
            by_name[descriptor["section"]], [5.0, 6.0, 7.0, 8.0]
        )
        # The descriptor names the part that owns the marked member's vertices.
        self.assertEqual(float(by_name[prefix + "mesh.verts"][:, 0].max()), 11.0)
        _assert_unique_section_names(self, sections)

    def test_parts_keep_their_geometry_kinds(self):
        # The part namespace is a complete §5 group: a definition can hold a
        # mesh part and a point-cloud part without either kind leaking into the
        # other's namespace.
        quad = _quad("kind-quad")
        cloud = _points("kind-cloud", [(0, 0, 0), (1, 0, 0)])
        coll = _collection("KindColl", quad, cloud)
        points = _points("KindPts", [(0, 0, 0)])
        holder = _instance_holder(
            "KindHolder", points, coll, separate_children=True
        )

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)
        names = _section_names(sections)

        self.assertEqual(definitions, [{"name": "KindColl", "parts": 2}])
        parts = {}
        for name in names:
            if name.startswith("idef.0.") and name.endswith(".mesh.verts"):
                parts["mesh"] = name.split(".")[2]
            if name.startswith("idef.0.") and name.endswith(".pts.positions"):
                parts["points"] = name.split(".")[2]
        self.assertEqual(sorted(parts.values()), ["0", "1"])
        self.assertIn("idef.0.%s.mesh.verts" % parts["mesh"], by_name)
        self.assertEqual(
            by_name["idef.0.%s.pts.positions" % parts["points"]].shape, (2, 3)
        )
        self.assertNotIn("idef.0.%s.pts.positions" % parts["mesh"], by_name)
        _assert_unique_section_names(self, sections)

    def test_without_blocks_2_a_multipart_definition_splits(self):
        # §8: without the peer's `blocks/2`, the sender emits one single-part
        # definition per part and says so; an old peer would silently ignore
        # the part namespaces.
        first = _quad("fallback-a")
        second = _quad("fallback-b")
        _offset_mesh(second, 10.0)
        coll = _collection("FallbackColl", first, second)
        points = _points("FallbackPts", [(0, 0, 0), (3, 0, 0)])
        holder = _instance_holder(
            "FallbackHolder", points, coll, separate_children=True
        )

        notes = []
        sections, _attributes, definitions = _serialize(
            holder, notes=notes, blocks_2=False
        )
        by_name = _by_name(sections)
        names = _section_names(sections)

        self.assertEqual(len(definitions), 2)
        self.assertTrue(all("parts" not in entry for entry in definitions))
        self.assertEqual(
            [entry["name"] for entry in definitions],
            ["FallbackColl [part 0/2]", "FallbackColl [part 1/2]"],
        )
        self.assertIn("idef.0.mesh.verts", by_name)
        self.assertIn("idef.1.mesh.verts", by_name)
        self.assertFalse(any(name.startswith("idef.0.0.") for name in names))
        # Each top-level reference fans out to one row per part, at the same
        # placement, so neither part is lost; the two points stay two placements.
        self.assertEqual(list(by_name["inst.ref_def"]), [0, 1, 0, 1])
        transforms = by_name["inst.transforms"].reshape(-1, 16)
        self.assertEqual(transforms.shape, (4, 16))
        np.testing.assert_allclose(transforms[0], transforms[1], atol=1e-6)
        np.testing.assert_allclose(transforms[2], transforms[3], atol=1e-6)
        self.assertAlmostEqual(float(transforms[2][3]), 3.0, places=6)
        self.assertTrue(
            any("blocks/2" in note for note in notes), "fallback was silent: %r" % notes
        )
        _assert_unique_section_names(self, sections)

    def test_a_single_part_definition_keeps_its_namespace(self):
        quad = _quad("single-part")
        coll = _collection("SinglePartColl", quad)
        points = _points("SinglePartPts", [(0, 0, 0)])
        holder = _instance_holder("SinglePartHolder", points, coll)

        sections, _attributes, definitions = _serialize(holder)
        names = _section_names(sections)

        # A one-member collection keeps the original single-part shape: the
        # collection is definition 0, its nested row names the member's own
        # single-part definition, and no entry gains a `parts` field.
        self.assertEqual(
            definitions, [{"name": "SinglePartColl"}, {"name": "single-part"}]
        )
        self.assertTrue(all("parts" not in entry for entry in definitions))
        self.assertIn("idef.1.mesh.verts", names)
        self.assertEqual(list(_by_name(sections)["idef.0.inst.ref_def"]), [1])
        self.assertFalse(any(name.startswith("idef.1.0.") for name in names))
        _assert_unique_section_names(self, sections)

    def test_a_member_with_its_own_instances_carries_them(self):
        # The live shape: a cube whose own modifier instances a sphere, kept as
        # surface plus instances, instanced by a collection. The member's
        # definition must carry the sphere and its rows, not just the surface.
        sphere = _quad("nested-sphere")
        points = _points("nested-points", [(0, 0, 0), (2, 0, 0)])
        cube = _quad("nested-cube")
        group = bpy.data.node_groups.new("nested-cube-group", "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        group.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        source = group.nodes.new("NodeGroupInput")
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        join = group.nodes.new("GeometryNodeJoinGeometry")
        instance_info = group.nodes.new("GeometryNodeObjectInfo")
        instance_info.inputs["Object"].default_value = sphere
        instance_info.transform_space = "ORIGINAL"
        points_info = group.nodes.new("GeometryNodeObjectInfo")
        points_info.inputs["Object"].default_value = points
        points_info.transform_space = "ORIGINAL"
        group.links.new(instance_info.outputs["Geometry"], iono.inputs["Instance"])
        group.links.new(points_info.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(source.outputs["Geometry"], join.inputs["Geometry"])
        group.links.new(iono.outputs["Instances"], join.inputs["Geometry"])
        group.links.new(join.outputs["Geometry"], output.inputs["Geometry"])
        modifier = cube.modifiers.new("GN", "NODES")
        modifier.node_group = group
        coll = _collection("NestedColl", cube)
        holder_points = _points("NestedHolderPts", [(0, 0, 0)])
        holder = _instance_holder("NestedHolder", holder_points, coll, "collection")

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        self.assertEqual(
            [entry["name"] for entry in definitions],
            ["NestedColl", "nested-cube", "nested-sphere"],
        )
        self.assertIn("idef.1.mesh.verts", by_name)              # the cube's surface
        self.assertIn("idef.2.mesh.verts", by_name)              # the sphere
        self.assertEqual(list(by_name["idef.1.inst.ref_def"]), [2, 2])
        nested = by_name["idef.1.inst.transforms"].reshape(-1, 16)
        self.assertEqual([nested[1][3], nested[1][7], nested[1][11]], [2.0, 0.0, 0.0])

    def test_rotation_and_scale_ride_the_row_transform(self):
        import mathutils

        quad = _quad("rot-quad")
        points = _points(
            "RotPts",
            [(0, 0, 0)],
            rotations=[mathutils.Quaternion((0.0, 0.0, 0.0, 1.0))],  # 180° about Z
            scales=[(2.0, 2.0, 2.0)],
        )
        holder = _instance_holder("RotHolder", points, quad, "object")

        sections, _attributes, _definitions = _serialize(holder)
        transforms = _by_name(sections)["inst.transforms"].reshape(-1, 16)
        np.testing.assert_allclose(
            transforms[0].reshape(4, 4),
            np.array([
                [-2.0, 0.0, 0.0, 0.0],
                [0.0, -2.0, 0.0, 0.0],
                [0.0, 0.0, 2.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ]),
            atol=1e-6,
        )

    def test_nested_instances_keep_a_row_pair_on_the_definition(self):
        quad = _quad("nest-quad")
        inner_points = _points("InnerPts", [(0, 0, 0), (2, 0, 0)])
        inner = _instance_holder("Inner", inner_points, quad, "object")
        outer_points = _points("OuterPts", [(0, 0, 5)])
        outer = _instance_holder("Outer", outer_points, inner, "object")

        sections, _attributes, definitions = _serialize(outer)
        by_name = _by_name(sections)

        self.assertEqual(len(definitions), 2)
        self.assertEqual(list(by_name["inst.ref_def"]), [0])
        # The outer definition is pure nesting: its rows carry the inner rows.
        self.assertEqual(list(by_name["idef.0.inst.ref_def"]), [1, 1])
        nested = by_name["idef.0.inst.transforms"].reshape(-1, 16)
        self.assertEqual([nested[1][3], nested[1][7], nested[1][11]], [2.0, 0.0, 0.0])
        # Definition 1 is the quad itself.
        self.assertEqual(by_name["idef.1.mesh.verts"].shape, (4, 3))

    def test_a_collection_instance_inside_a_collection_is_a_nested_row(self):
        # The shape Blender's own collection instancing makes: an empty with
        # instance_collection inside the instanced collection. It must cross as
        # a nested row (the placement), not be dropped as "not readable".
        inner = _collection("nest-inner", _quad("nest-inner-cube"))
        outer = bpy.data.collections.new("nest-outer")
        bpy.context.scene.collection.children.link(outer)
        empty = bpy.data.objects.new("nest-empty", None)
        outer.objects.link(empty)
        empty.instance_type = "COLLECTION"
        empty.instance_collection = inner
        points = _points("nest-points", [(0, 0, 0)])
        holder = _instance_holder("nest-holder", points, outer, "collection")

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        # outer -> empty (row) -> inner cube (row): the empty is its own level,
        # as in the scene.
        self.assertEqual(
            [entry["name"] for entry in definitions],
            ["nest-outer", "nest-empty", "nest-inner-cube"],
        )
        self.assertIn("idef.2.mesh.verts", by_name)
        self.assertEqual(list(by_name["idef.0.inst.ref_def"]), [1])
        self.assertEqual(list(by_name["idef.1.inst.ref_def"]), [2])
        self.assertEqual(list(by_name["inst.ref_def"]), [0])

    def test_child_collection_becomes_a_nested_definition(self):
        # A child collection inside the instanced one keeps its own definition
        # and identity placement row, so the block hierarchy mirrors Blender's
        # collection hierarchy instead of flattening into the parent.
        child = bpy.data.collections.new("nest-child-coll")
        bpy.context.scene.collection.children.link(child)
        cube = _quad("nest-child-cube")
        cube.location.x = 4.0
        child.objects.link(cube)
        parent = bpy.data.collections.new("nest-parent-coll")
        bpy.context.scene.collection.children.link(parent)
        parent.children.link(child)
        points = _points("nest-b-points", [(0, 0, 0)])
        holder = _instance_holder("nest-b-holder", points, parent, "collection")

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)

        self.assertEqual(
            [entry["name"] for entry in definitions],
            ["nest-parent-coll", "nest-child-coll", "nest-child-cube"],
        )
        self.assertIn("idef.2.mesh.verts", by_name)
        self.assertEqual(list(by_name["inst.ref_def"]), [0])
        self.assertEqual(list(by_name["idef.0.inst.ref_def"]), [1])
        self.assertEqual(list(by_name["idef.1.inst.ref_def"]), [2])
        np.testing.assert_allclose(
            by_name["idef.0.inst.transforms"].reshape(4, 4), np.eye(4), atol=1e-6
        )
        row = by_name["idef.1.inst.transforms"].reshape(4, 4)
        self.assertEqual([row[0][3], row[1][3], row[2][3]], [4.0, 0.0, 0.0])

    def test_sibling_child_collections_keep_their_own_level(self):
        # The live hierarchy: one instanced collection whose children group
        # the mesh objects. Each child collection is its own nested definition,
        # and the mesh objects sit beneath it, not directly under the root.
        root = bpy.data.collections.new("Estat Actual")
        bpy.context.scene.collection.children.link(root)
        walls = bpy.data.collections.new("Walls")
        fusteries = bpy.data.collections.new("Fusteries")
        root.children.link(walls)
        root.children.link(fusteries)
        wall = _quad("wall-mesh")
        wall.location.x = 1.0
        fusterie = _quad("fusterie-mesh")
        fusterie.location.x = 2.0
        walls.objects.link(wall)
        fusteries.objects.link(fusterie)
        points = _points("category-points", [(0, 0, 0)])
        holder = _instance_holder("category-holder", points, root, "collection")

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)
        index = {entry["name"]: position for position, entry in enumerate(definitions)}

        self.assertEqual(
            set(index),
            {"Estat Actual", "Walls", "Fusteries", "wall-mesh", "fusterie-mesh"},
        )
        self.assertEqual(len(definitions), 5)
        self.assertEqual(list(by_name["inst.ref_def"]), [index["Estat Actual"]])
        root_def = "idef.%d." % index["Estat Actual"]
        self.assertEqual(
            sorted(int(value) for value in by_name[root_def + "inst.ref_def"]),
            sorted([index["Walls"], index["Fusteries"]]),
        )
        walls_def = "idef.%d." % index["Walls"]
        fusteries_def = "idef.%d." % index["Fusteries"]
        self.assertEqual(
            list(by_name[walls_def + "inst.ref_def"]), [index["wall-mesh"]]
        )
        self.assertEqual(
            list(by_name[fusteries_def + "inst.ref_def"]),
            [index["fusterie-mesh"]],
        )
        self.assertNotIn(root_def + "mesh.verts", by_name)
        root_rows = by_name[root_def + "inst.transforms"].reshape(-1, 4, 4)
        np.testing.assert_allclose(
            root_rows, np.broadcast_to(np.eye(4), root_rows.shape), atol=1e-6
        )
        wall_row = by_name[walls_def + "inst.transforms"].reshape(4, 4)
        fusterie_row = by_name[fusteries_def + "inst.transforms"].reshape(4, 4)
        self.assertEqual([wall_row[0][3], wall_row[1][3], wall_row[2][3]], [1.0, 0.0, 0.0])
        self.assertEqual(
            [fusterie_row[0][3], fusterie_row[1][3], fusterie_row[2][3]],
            [2.0, 0.0, 0.0],
        )
        self.assertIn("idef.%d.mesh.verts" % index["wall-mesh"], by_name)
        self.assertIn("idef.%d.mesh.verts" % index["fusterie-mesh"], by_name)

    def test_direct_object_and_child_collection_keep_their_levels(self):
        # A direct mesh member stays directly under the parent collection; a
        # child collection with its own mesh remains one level below it.
        child = bpy.data.collections.new("mixed-level-child")
        bpy.context.scene.collection.children.link(child)
        cube = _quad("mixed-level-cube")
        child.objects.link(cube)
        parent = bpy.data.collections.new("mixed-level-parent")
        bpy.context.scene.collection.children.link(parent)
        parent.children.link(child)
        quad = _quad("mixed-level-quad")
        parent.objects.link(quad)
        points = _points("mixed-level-points", [(0, 0, 0)])
        holder = _instance_holder("mixed-level-holder", points, parent, "collection")

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)
        index = {entry["name"]: position for position, entry in enumerate(definitions)}

        self.assertEqual(
            set(index),
            {"mixed-level-parent", "mixed-level-quad",
             "mixed-level-child", "mixed-level-cube"},
        )
        parent_def = "idef.%d." % index["mixed-level-parent"]
        child_def = "idef.%d." % index["mixed-level-child"]
        self.assertEqual(
            sorted(int(value) for value in by_name[parent_def + "inst.ref_def"]),
            sorted([index["mixed-level-quad"], index["mixed-level-child"]]),
        )
        self.assertEqual(
            list(by_name[child_def + "inst.ref_def"]), [index["mixed-level-cube"]]
        )

    def test_separate_children_does_not_apply_the_empty_twice(self):
        # With Separate Children on, Blender bakes the child's world transform
        # into the row that references it; the empty's own matrix must not be
        # applied again on top.
        inner = _collection("sep-inner", _quad("sep-cube"))
        outer = bpy.data.collections.new("sep-outer")
        bpy.context.scene.collection.children.link(outer)
        empty = bpy.data.objects.new("sep-empty", None)
        outer.objects.link(empty)
        empty.instance_type = "COLLECTION"
        empty.instance_collection = inner
        empty.location.x = 2.0
        points = _points("sep-points", [(0, 0, 0)])

        group = bpy.data.node_groups.new("sep-group", "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        cinfo = group.nodes.new("GeometryNodeCollectionInfo")
        cinfo.inputs["Collection"].default_value = outer
        cinfo.inputs["Separate Children"].default_value = True
        cinfo.inputs["Reset Children"].default_value = False
        pinfo = group.nodes.new("GeometryNodeObjectInfo")
        pinfo.inputs["Object"].default_value = points
        pinfo.transform_space = "ORIGINAL"
        group.links.new(cinfo.outputs["Instances"], iono.inputs["Instance"])
        group.links.new(pinfo.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
        holder = bpy.data.objects.new("sep-holder", None)
        bpy.context.scene.collection.objects.link(holder)
        holder.modifiers.new("GN", "NODES").node_group = group

        sections, _attributes, definitions = _serialize(holder)
        by_name = _by_name(sections)
        self.assertEqual(
            [entry["name"] for entry in definitions],
            ["sep-outer", "sep-empty", "sep-cube"],
        )
        # The empty's 2 appears once: in the row that places it inside the
        # collection's definition; the cube sits at the origin inside the
        # empty's definition (no second 2).
        top_row = by_name["inst.transforms"].reshape(4, 4)
        self.assertEqual([top_row[0][3], top_row[1][3], top_row[2][3]], [0.0, 0.0, 0.0])
        empty_row = by_name["idef.0.inst.transforms"].reshape(4, 4)
        self.assertEqual([empty_row[0][3], empty_row[1][3], empty_row[2][3]], [2.0, 0.0, 0.0])
        cube_row = by_name["idef.1.inst.transforms"].reshape(4, 4)
        self.assertEqual([cube_row[0][3], cube_row[1][3], cube_row[2][3]], [0.0, 0.0, 0.0])

    def test_definition_names_take_part_in_the_request_hash(self):

        quad = _quad("hash-quad")
        coll = _collection("HashColl", quad)
        points = _points("HashPts", [(0, 0, 0)])
        holder = _instance_holder("HashHolder", points, coll, "collection")

        sections, attributes, definitions = _serialize(holder)
        first = engine_request._sections_hash(sections, attributes, definitions)
        renamed = [dict(entry, name="Other") for entry in definitions]
        self.assertNotEqual(
            first, engine_request._sections_hash(sections, attributes, renamed)
        )

    def test_frames_encode_and_decode_with_instances(self):
        quad = _quad("frame-quad")
        coll = _collection("FrameColl", quad)
        points = _points("FramePts", [(1, 2, 3)])
        holder = _instance_holder("FrameHolder", points, coll, "collection")

        sections, attributes, definitions = _serialize(holder)
        header = {
            "type": "request",
            "stage": "inst-1a2b",
            "rid": "sha256:" + "0" * 64,
            "nonce": 1,
            "params": {},
            "geom": {"mode": "full", "hash": "sha256:" + "1" * 64, "subd": False},
            "units": "m",
            "space": "stack-local",
            "definitions": definitions,
            "attributes": attributes,
        }
        frame = codec.encode_frame(header, sections)
        decoded_header, decoded_sections = codec.decode_frame(frame)
        self.assertEqual(
            [entry["name"] for entry in decoded_header["definitions"]],
            ["FrameColl", "frame-quad"],
        )
        self.assertIn("idef.1.mesh.verts", decoded_sections)
        self.assertEqual(list(decoded_sections["inst.ref_def"]), [0])


class InstanceApplyTests(unittest.TestCase):
    """The GH -> Blender half: a response with definitions and rows lands as
    prototype collections + row clouds, and the stage's node group realizes the
    blocks through Instance on Points."""

    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")

    def _stage(self):
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        obj = bpy.context.object
        obj.name = "Blocks"
        bpy.ops.stageloom.add_stage(label="Blocks")
        return obj, obj.gh_stack.stages[0]

    @staticmethod
    def _quad_sections(prefix=""):
        verts = np.array(
            [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], dtype=np.float32
        ).reshape(-1)
        return {
            prefix + "mesh.verts": verts,
            prefix + "mesh.face_counts": np.array([4], dtype=np.uint32),
            prefix + "mesh.face_indices": np.array([0, 1, 2, 3], dtype=np.uint32),
        }

    @staticmethod
    def _wire_transform(translation):
        m = np.eye(4, dtype=np.float32)
        m[0, 3], m[1, 3], m[2, 3] = translation
        return m.reshape(-1)

    def _realized_mesh(self, obj):
        # The stage's output is instances; a native modifier after the stage is
        # what realizes them for an object mesh (to_mesh alone shows the empty
        # object mesh, because instancing is not part of it). A Realize Instances
        # group stands in for what the renderer, or the next native modifier,
        # actually sees.
        group = bpy.data.node_groups.new("RealizeProbe", "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        group.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        source = group.nodes.new("NodeGroupInput")
        destination = group.nodes.new("NodeGroupOutput")
        realize = group.nodes.new("GeometryNodeRealizeInstances")
        group.links.new(source.outputs["Geometry"], realize.inputs["Geometry"])
        group.links.new(realize.outputs["Geometry"], destination.inputs["Geometry"])
        modifier = obj.modifiers.new("RealizeProbe", "NODES")
        modifier.node_group = group
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        evaluated = obj.evaluated_get(depsgraph)
        return evaluated, evaluated.to_mesh()

    def test_apply_realizes_block_instances(self):

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0, 0], dtype=np.uint32)
        sections["inst.transforms"] = np.concatenate([
            self._wire_transform((0, 0, 0)),
            self._wire_transform((5, 0, 0)),
        ])

        engine_apply._apply(obj, stage, sections, None)

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 8)
            self.assertEqual(len(mesh.polygons), 2)
            xs = sorted(round(v.co.x, 3) for v in mesh.vertices)
            self.assertIn(5.0, xs)
        finally:
            evaluated.to_mesh_clear()

    def test_a_definition_collection_without_the_parts_key_is_one_part(self):
        """A definition saved before multi-part namespaces has no parts key;
        it must read as one part, and a malformed value must not invent more."""
        from stageloom.blender import helpers

        obj, stage = self._stage()
        name = helpers.definition_collection_name(obj, stage.key, 0)
        coll = bpy.data.collections.new(name)
        try:
            self.assertEqual(helpers.definition_parts_count(obj, stage.key, 0), 1)
            coll[helpers.DEFINITION_PARTS_KEY] = "two"
            self.assertEqual(helpers.definition_parts_count(obj, stage.key, 0), 1)
            coll[helpers.DEFINITION_PARTS_KEY] = 2
            self.assertEqual(helpers.definition_parts_count(obj, stage.key, 0), 2)
        finally:
            bpy.data.collections.remove(coll)

    def test_apply_builds_one_helper_per_part(self):
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = {}
        sections.update(self._quad_sections("idef.0.0."))
        sections.update(self._quad_sections("idef.0.1."))
        part_one = sections["idef.0.1.mesh.verts"].reshape(-1, 3).copy()
        part_one[:, 0] += 5.0
        sections["idef.0.1.mesh.verts"] = part_one.reshape(-1)
        sections["idef.0.0.attr.0.values"] = np.array(
            [1.0, 2.0, 3.0, 4.0], dtype=np.float32
        )
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        attributes = [{
            "group": "mesh",
            "name": "load",
            "domain": "POINT",
            "type": "FLOAT",
            "components": 1,
            "count": 4,
            "section": "idef.0.0.attr.0.values",
            "definition": 0,
            "part": 0,
        }]
        definitions = [{"name": "Parts", "parts": 2}]

        engine_apply._apply(obj, stage, sections, attributes, definitions)

        part_zero = bpy.data.objects[
            helpers.definition_name(obj, stage.key, 0, "mesh", part=0)
        ]
        part_one = bpy.data.objects[
            helpers.definition_name(obj, stage.key, 0, "mesh", part=1)
        ]
        self.assertEqual(len(part_zero.data.vertices), 4)
        self.assertEqual(len(part_one.data.vertices), 4)
        self.assertEqual(helpers.definition_parts_count(obj, stage.key, 0), 2)
        self.assertIsNotNone(part_zero.data.attributes.get("load"))
        self.assertIsNone(part_one.data.attributes.get("load"))
        self.assertAlmostEqual(float(part_one.data.vertices[0].co.x), 5.0, places=5)
        # The old single-part helper name is not left behind as ghost geometry.
        self.assertNotIn(
            helpers.definition_name(obj, stage.key, 0, "mesh"), bpy.data.objects
        )

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 8)
            self.assertEqual(len(mesh.polygons), 2)
            xs = sorted(round(vertex.co.x, 3) for vertex in mesh.vertices)
            self.assertIn(5.0, xs)
            self.assertIn(6.0, xs)
        finally:
            evaluated.to_mesh_clear()

    def test_apply_draws_a_multi_part_definition_with_nested_rows(self):
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = {}
        sections.update(self._quad_sections("idef.0.0."))
        sections.update(self._quad_sections("idef.0.1."))
        child = self._quad_sections("idef.1.")
        child_verts = child["idef.1.mesh.verts"].reshape(-1, 3).copy()
        child_verts[:, 0] += 10.0
        child["idef.1.mesh.verts"] = child_verts.reshape(-1)
        sections.update(child)
        # Nested rows stay at definition level, never under a part (§5.2).
        sections["idef.0.inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["idef.0.inst.transforms"] = self._wire_transform((0, 0, 0))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        definitions = [{"name": "Block", "parts": 2}, {"name": "Child"}]

        engine_apply._apply(obj, stage, sections, None, definitions)

        nested = helpers.nested_clouds(obj, stage.key)
        self.assertEqual(sorted(nested), [0])
        self.assertEqual(len(nested[0].data.points), 1)
        self.assertEqual(nested[0].data.attributes["child"].data[0].value, 1)
        self.assertEqual(
            sorted(helpers.definition_collections(obj, stage.key)), [0, 1]
        )

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 12)
            self.assertEqual(len(mesh.polygons), 3)
            xs = sorted(round(vertex.co.x, 3) for vertex in mesh.vertices)
            self.assertIn(10.0, xs)
            self.assertIn(11.0, xs)
        finally:
            evaluated.to_mesh_clear()

    def test_apply_reads_a_single_part_definitions_table(self):
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))

        engine_apply._apply(obj, stage, sections, None, [{"name": "Single"}])

        helper = bpy.data.objects[
            helpers.definition_name(obj, stage.key, 0, "mesh")
        ]
        self.assertEqual(len(helper.data.vertices), 4)
        self.assertEqual(helpers.definition_parts_count(obj, stage.key, 0), 1)
        self.assertNotIn(
            helpers.definition_name(obj, stage.key, 0, "mesh", part=0),
            bpy.data.objects,
        )

    def test_apply_rejects_a_multipart_frame_that_does_not_resolve(self):
        from stageloom.blender import helpers

        obj, stage = self._stage()
        quad = self._quad_sections("idef.0.0.")
        cases = {
            "parts is zero": ([{"name": "Bad", "parts": 0}], quad),
            "parts is a boolean": ([{"name": "Bad", "parts": True}], quad),
            "part outside the count": (
                [{"name": "Bad", "parts": 2}],
                self._quad_sections("idef.0.2."),
            ),
            "part on a single-part definition": (
                [{"name": "One"}],
                quad,
            ),
            "definition outside the table": (
                [{"name": "One"}],
                self._quad_sections("idef.1."),
            ),
            "definition-level geometry in a multi-part definition": (
                [{"name": "Bad", "parts": 2}],
                self._quad_sections("idef.0."),
            ),
            "unparsed definition name": (
                [{"name": "One"}],
                {"idef.x.mesh.verts": np.zeros((4, 3), dtype=np.float32)},
            ),
            "nested rows under a part": (
                [{"name": "Bad", "parts": 2}],
                {"idef.0.0.inst.ref_def": np.array([0], dtype=np.uint32)},
            ),
        }
        for label, (definitions, sections) in cases.items():
            with self.subTest(label):
                with self.assertRaises(geometry_io.GeometryIOError):
                    engine_apply._apply(obj, stage, sections, None, definitions)
                self.assertEqual(
                    helpers.definition_collections(obj, stage.key), {},
                    "a rejected frame created helpers",
                )

    def test_apply_rejects_a_descriptor_from_another_part(self):

        obj, stage = self._stage()
        sections = {}
        sections.update(self._quad_sections("idef.0.0."))
        sections.update(self._quad_sections("idef.0.1."))
        sections["idef.0.0.attr.0.values"] = np.array(
            [1.0, 2.0, 3.0, 4.0], dtype=np.float32
        )
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        attributes = [{
            "group": "mesh",
            "name": "load",
            "domain": "POINT",
            "type": "FLOAT",
            "components": 1,
            "count": 4,
            "section": "idef.0.0.attr.0.values",
            "definition": 0,
            "part": 1,
        }]

        with self.assertRaises(geometry_io.GeometryIOError):
            engine_apply._apply(
                obj, stage, sections, attributes, [{"name": "Parts", "parts": 2}]
            )

    def test_a_multipart_frame_round_trips_through_the_codec_into_helpers(self):
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = {}
        sections.update(self._quad_sections("idef.0.0."))
        sections.update(self._quad_sections("idef.0.1."))
        sections["idef.0.0.attr.0.values"] = np.array(
            [1.0, 2.0, 3.0, 4.0], dtype=np.float32
        )
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        attributes = [{
            "group": "mesh",
            "name": "load",
            "domain": "POINT",
            "type": "FLOAT",
            "components": 1,
            "count": 4,
            "section": "idef.0.0.attr.0.values",
            "definition": 0,
            "part": 0,
        }]
        definitions = [{"name": "Parts", "parts": 2}]
        encoded = [
            (
                name,
                "u32"
                if name.endswith(("face_counts", "face_indices", "ref_def"))
                else "f32",
                values,
            )
            for name, values in sections.items()
        ]
        frame = codec.encode_frame(
            {
                "type": "response",
                "stage": stage.key,
                "rid": "sha256:" + "0" * 64,
                "status": "ok",
                "out_hash": "multipart-round-trip",
                "definitions": definitions,
                "attributes": attributes,
            },
            encoded,
        )
        header, decoded = codec.decode_frame(frame)

        engine_apply._apply(
            obj, stage, decoded, header.get("attributes"),
            header.get("definitions"),
        )

        self.assertEqual(header["definitions"], definitions)
        part_zero = bpy.data.objects[
            helpers.definition_name(obj, stage.key, 0, "mesh", part=0)
        ]
        part_one = bpy.data.objects[
            helpers.definition_name(obj, stage.key, 0, "mesh", part=1)
        ]
        self.assertEqual(len(part_zero.data.vertices), 4)
        self.assertEqual(len(part_one.data.vertices), 4)
        loaded = np.empty(4, dtype=np.float32)
        part_zero.data.attributes["load"].data.foreach_get("value", loaded)
        np.testing.assert_allclose(loaded, [1.0, 2.0, 3.0, 4.0])
        self.assertIsNone(part_one.data.attributes.get("load"))

    def test_the_multipart_fixture_applies_to_its_helpers(self):
        # The Q10a golden response is the contract's own two-part frame: part 0
        # with a face attribute, part 1, and a definition-level nested row.
        from stageloom.blender import helpers

        path = os.path.join(
            os.path.dirname(__file__), "..", "..", "..",
            "protocol", "fixtures", "response-instances-multipart", "frame.bin",
        )
        with open(path, "rb") as stream:
            header, sections = codec.decode_frame(stream.read())
        obj, stage = self._stage()

        engine_apply._apply(
            obj, stage, sections, header.get("attributes"),
            header.get("definitions"),
        )

        self.assertEqual(helpers.definition_parts_count(obj, stage.key, 0), 2)
        part_zero = bpy.data.objects[
            helpers.definition_name(obj, stage.key, 0, "mesh", part=0)
        ]
        part_one = bpy.data.objects[
            helpers.definition_name(obj, stage.key, 0, "mesh", part=1)
        ]
        self.assertEqual(len(part_zero.data.vertices), 4)
        self.assertEqual(len(part_one.data.vertices), 3)
        panel = part_zero.data.attributes["panel_id"]
        self.assertEqual(panel.data[0].value, 7)
        self.assertIsNone(part_one.data.attributes.get("panel_id"))
        nested = helpers.nested_clouds(obj, stage.key)[0]
        self.assertEqual(len(nested.data.points), 1)
        self.assertEqual(nested.data.attributes["child"].data[0].value, 1)

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 10)
            self.assertEqual(len(mesh.polygons), 3)
        finally:
            evaluated.to_mesh_clear()

    def test_apply_rotates_and_scales_rows(self):

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        # 180° about Z with scale 2: x and y flip and double.
        m = np.zeros((4, 4), dtype=np.float32)
        m[0, 0] = -2.0
        m[1, 1] = -2.0
        m[2, 2] = 2.0
        m[3, 3] = 1.0
        sections["inst.transforms"] = m.reshape(-1)

        engine_apply._apply(obj, stage, sections, None)

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 4)
            xs = sorted(round(v.co.x, 3) for v in mesh.vertices)
            # The quad spans (0,0)..(1,1); -2× puts it at (-2,0)..(0,-2).
            self.assertEqual(xs, [-2.0, -2.0, 0.0, 0.0])
        finally:
            evaluated.to_mesh_clear()

    def test_apply_draws_nested_rows(self):
        # A nested placement is an instance of the child's prototype chain at
        # the parent's placement points — never a baked transformed copy — so
        # the parent's rows draw the nested content with it.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))

        engine_apply._apply(obj, stage, sections, None)

        collections = helpers.definition_collections(obj, stage.key)
        self.assertIn(0, collections)
        self.assertIn(1, collections)
        # Definition 1 is the top-level one (it has a row cloud); definition 0
        # is nested-only, so it has none. Definition 1 also has a nested cloud:
        # the placement of definition 0 inside it.
        self.assertEqual(list(helpers.instance_clouds(obj, stage.key)), [1])
        self.assertEqual(list(helpers.nested_clouds(obj, stage.key)), [1])
        nested = helpers.nested_clouds(obj, stage.key)[1]
        self.assertEqual(
            [nested.data.attributes["child"].data[i].value for i in range(len(nested.data.points))],
            [0],
        )
        for collection in collections.values():
            self.assertEqual([o for o in collection.objects if o.type == "EMPTY"], [])

        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        # True instancing: an Instance-on-Points into the child's chain; the
        # old chain baked a transformed copy per nested row through Transform.
        self.assertFalse(any(n.bl_idname == "GeometryNodeTransform" for n in group.nodes))
        self.assertTrue(any(n.bl_idname == "GeometryNodeInstanceOnPoints" for n in group.nodes))
        self.assertFalse(any(n.bl_idname == "GeometryNodeCollectionInfo" for n in group.nodes))

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 4)
            zs = sorted(round(v.co.z, 3) for v in mesh.vertices)
            self.assertEqual(zs, [3.0, 3.0, 3.0, 3.0])
        finally:
            evaluated.to_mesh_clear()

    def test_apply_draws_two_levels_of_nesting(self):
        # def0: a quad; def1 nests it 3 up; def2 nests def1 1 up; one top row
        # of def2 — the quad lands at z = 4. Each level stays its own instance.

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["idef.2.inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["idef.2.inst.transforms"] = self._wire_transform((0, 0, 1))
        sections["inst.ref_def"] = np.array([2], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))

        engine_apply._apply(obj, stage, sections, None)

        bpy.context.view_layer.update()
        geometry = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).evaluated_geometry()
        points = geometry.instances_pointcloud()
        references = geometry.instance_references()
        self.assertEqual(len(points.points), 1)  # one top row of definition 2
        self.assertEqual(len(references), 1)
        # def2's content is its single placement of def1 — an instance, not a
        # copy — and def1's content likewise places def0.
        child = references[0]
        child_points = child.instances_pointcloud()
        self.assertEqual(len(child_points.points), 1)
        grandchild = child.instance_references()[0]
        grandchild_points = grandchild.instances_pointcloud()
        self.assertEqual(len(grandchild_points.points), 1)

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 4)
            zs = sorted(round(v.co.z, 3) for v in mesh.vertices)
            self.assertEqual(zs, [4.0, 4.0, 4.0, 4.0])
        finally:
            evaluated.to_mesh_clear()

    def test_a_parent_instances_two_different_children(self):
        # One placement cloud, two children: each Instance-on-Points selects
        # only the points whose ``child`` names it, so both children land where
        # they belong inside a single cloud (rows interleaved on purpose).

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections.update(self._quad_sections("idef.1."))
        sections["idef.2.inst.ref_def"] = np.array([0, 1, 1, 0], dtype=np.uint32)
        scaled = np.eye(4, dtype=np.float32)
        scaled[0, 0] = scaled[1, 1] = scaled[2, 2] = 2.0
        scaled[0, 3] = 10.0
        sections["idef.2.inst.transforms"] = np.concatenate([
            self._wire_transform((0, 0, 2)),
            scaled.reshape(-1),
            self._wire_transform((10, 0, 5)),
            self._wire_transform((0, 0, 7)),
        ])
        sections["inst.ref_def"] = np.array([2], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))

        engine_apply._apply(obj, stage, sections, None)

        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        ionos = [n for n in group.nodes if n.bl_idname == "GeometryNodeInstanceOnPoints"]
        self.assertEqual(len(ionos), 3)  # one top-level + one per child

        evaluated, mesh = self._realized_mesh(obj)
        try:
            # def2 has no geometry of its own; four quads want to draw: two of
            # def0 (z 2 and 7) and two of def1 (the second scaled 2× at x 10).
            self.assertEqual(len(mesh.polygons), 4)
            zs = sorted(round(v.co.z, 2) for v in mesh.vertices)
            self.assertEqual(
                zs, [0.0] * 4 + [2.0] * 4 + [5.0] * 4 + [7.0] * 4
            )
            # def0 spans 0..1; the unscaled def1 quad 10..11, the 2× one 10..12.
            xs = sorted(set(round(v.co.x, 1) for v in mesh.vertices))
            self.assertEqual(xs, [0.0, 1.0, 10.0, 11.0, 12.0])
        finally:
            evaluated.to_mesh_clear()

    def test_a_self_nesting_placement_is_skipped(self):
        # A definition placed inside itself is a wire error: the placement is
        # skipped (with a note), the rest of the chain still wires, and the
        # group stays a real graph.

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([1, 0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = np.concatenate([
            self._wire_transform((0, 0, 100)),
            self._wire_transform((0, 0, 3)),
        ])
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))

        engine_apply._apply(obj, stage, sections, None)

        evaluated, mesh = self._realized_mesh(obj)
        try:
            # Only the def0 placement draws: one quad at z = 3, not at z = 100.
            self.assertEqual(len(mesh.vertices), 4)
            zs = sorted(round(v.co.z, 3) for v in mesh.vertices)
            self.assertEqual(zs, [3.0, 3.0, 3.0, 3.0])
        finally:
            evaluated.to_mesh_clear()

    def test_moving_a_nested_placement_does_not_rebuild_the_group(self):
        # Transforms are data now: the placement cloud carries them, exactly
        # like the top-level rows, so moving a nested placement updates the
        # drawing without churning the node group. The old chain baked each
        # matrix into a Transform node, so every move rebuilt the chain.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        helpers_map = helpers.ensure_helpers(obj, stage.key)
        nested = engine_apply._nested_rows_of(sections)
        definitions = nodes._definitions(obj, stage.key, nested)
        signature = group["gh_stack_nested"]
        self.assertEqual(signature, "1>0")
        self.assertTrue(nodes._group_matches(group, helpers_map, definitions, signature, nested))
        self.assertFalse(nodes._group_matches(group, helpers_map, definitions, "changed", nested))

        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 5))
        engine_apply._apply(obj, stage, sections, None)
        self.assertIs(bpy.data.node_groups[nodes.group_name(stage.key)], group)
        self.assertEqual(group["gh_stack_nested"], signature)
        self.assertTrue(nodes._group_matches(group, helpers_map, definitions, signature, nested))

        evaluated, mesh = self._realized_mesh(obj)
        try:
            zs = sorted(round(v.co.z, 3) for v in mesh.vertices)
            self.assertEqual(zs, [5.0, 5.0, 5.0, 5.0])
        finally:
            evaluated.to_mesh_clear()

    def test_the_group_rebuilds_when_the_nested_structure_changes(self):
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        self.assertEqual(group["gh_stack_nested"], "1>0")

        # Definition 1 now nests definition 2 instead: the structure changed,
        # so the frame rebuilds the chain rather than keeping the old child.
        sections = dict(self._quad_sections("idef.0."))
        sections.update(self._quad_sections("idef.2."))
        sections["idef.1.inst.ref_def"] = np.array([2], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)
        self.assertEqual(group["gh_stack_nested"], "1>2")

        helpers_map = helpers.ensure_helpers(obj, stage.key)
        nested = engine_apply._nested_rows_of(sections)
        definitions = nodes._definitions(obj, stage.key, nested)
        self.assertTrue(nodes._group_matches(group, helpers_map, definitions, "1>2", nested))
        self.assertFalse(any(n.bl_idname == "GeometryNodeTransform" for n in group.nodes))

        evaluated, mesh = self._realized_mesh(obj)
        try:
            zs = sorted(round(v.co.z, 3) for v in mesh.vertices)
            self.assertEqual(zs, [3.0, 3.0, 3.0, 3.0])
        finally:
            evaluated.to_mesh_clear()

    def test_nested_placements_stay_instances_at_scale(self):
        # The owner's critique: the old chain baked a transformed copy of the
        # child into the parent's prototype per nested row — one Transform node
        # per row — so a child placed at many nested rows scaled with copies.
        # The output must hold one instance per placement instead, reachable
        # through the instance references, with no baked mesh at the top.

        obj, stage = self._stage()
        placements = 1000
        rows = 50
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.zeros(placements, dtype=np.uint32)
        matrices = np.tile(np.eye(4, dtype=np.float32).reshape(-1), (placements, 1))
        matrices[:, 3] = np.arange(placements, dtype=np.float32)
        sections["idef.1.inst.transforms"] = matrices.reshape(-1)
        sections["inst.ref_def"] = np.ones(rows, dtype=np.uint32)
        sections["inst.transforms"] = np.tile(self._wire_transform((0, 0, 0)), (rows, 1))

        started = time.monotonic()
        engine_apply._apply(obj, stage, sections, None)
        bpy.context.view_layer.update()
        geometry = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).evaluated_geometry()
        elapsed = time.monotonic() - started

        points = geometry.instances_pointcloud()
        references = geometry.instance_references()
        self.assertEqual(len(points.points), rows)      # one instance per top row
        self.assertEqual(len(references), 1)            # ... of one definition
        # ... whose content is one instance per nested placement, not a baked
        # mesh of 1000 transformed copies.
        self.assertEqual(len(references[0].instances_pointcloud().points), placements)
        baked = len(geometry.mesh.vertices) if geometry.mesh is not None else 0
        self.assertEqual(baked, 0)
        # One node per parent and child, not per row: the old chain built one
        # Transform per nested placement.
        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        self.assertLess(len(group.nodes), 40)
        self.assertLess(elapsed, 2.0)

    def test_the_nested_output_draws_in_cycles(self):
        # Evaluation is not drawing: a tiny Cycles CPU render with lit pixels
        # counted is what proves the renderer sees the nested instances (the
        # method that showed geometry copies drawing where references did not,
        # 2026-10-17).

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        scene = bpy.context.scene
        scene.render.engine = "CYCLES"
        scene.cycles.samples = 1
        scene.cycles.device = "CPU"
        scene.cycles.use_denoising = False
        scene.render.resolution_x = scene.render.resolution_y = 32

        camera_data = bpy.data.cameras.new("draw-camera")
        camera_data.type = "ORTHO"
        camera_data.ortho_scale = 2.0
        camera = bpy.data.objects.new("draw-camera", camera_data)
        scene.collection.objects.link(camera)
        camera.location = (0.5, 0.5, 6.0)
        scene.camera = camera

        world = bpy.data.worlds.new("draw-world")
        world.use_nodes = True
        world.node_tree.nodes["Background"].inputs[0].default_value = (0.01, 0.01, 0.01, 1.0)
        scene.world = world
        sun_data = bpy.data.lights.new("draw-sun", "SUN")
        sun_data.energy = 5.0
        scene.collection.objects.link(bpy.data.objects.new("draw-sun", sun_data))

        path = os.path.join(bpy.app.tempdir, "stageloom-nested-draw.png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(path)
        try:
            pixels = np.array(image.pixels[:], dtype=np.float32).reshape(-1, 4)
        finally:
            bpy.data.images.remove(image)
            os.remove(path)
        lit = int((pixels[:, :3].max(axis=1) > 0.1).sum())
        # The quad is 1×1 under a 2-unit ortho view at 32×32: 16×16 pixels.
        self.assertGreaterEqual(lit, 200)
        self.assertLessEqual(lit, 400)

    def test_a_group_without_the_format_stamp_is_rebuilt(self):
        # A group written by an older build has no format stamp (and no nested
        # chain): a same-hash frame must still be able to repair it, so the
        # stamp is part of the match.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        helpers_map = helpers.ensure_helpers(obj, stage.key)
        nested = engine_apply._nested_rows_of(sections)
        definitions = nodes._definitions(obj, stage.key, nested)

        group["gh_stack_format"] = 1  # what an older build left behind
        self.assertFalse(nodes._group_matches(group, helpers_map, definitions,
                                              group["gh_stack_nested"], nested))
        nodes.ensure_group(obj, stage.key, nested)
        self.assertEqual(group["gh_stack_format"], nodes.GROUP_FORMAT)
        self.assertTrue(nodes._group_matches(group, helpers_map, definitions,
                                             group["gh_stack_nested"], nested))

    def test_an_orphan_definition_is_not_expected_in_the_group(self):
        # A definition no row reaches gets no chain; expecting its objects would
        # make every apply see a mismatch and rebuild forever.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        helpers_map = helpers.ensure_helpers(obj, stage.key)
        definitions = nodes._definitions(obj, stage.key)
        definitions[99] = definitions[0]  # a definition with no row anywhere
        self.assertTrue(nodes._group_matches(group, helpers_map, definitions,
                                             group["gh_stack_nested"], {}))

    def test_apply_combined_base_and_blocks(self):
        # The live shape: base mesh + definition geometry + a definition-marked
        # attribute + four rows, all in one response. The base mesh draws as
        # real geometry, the four quads as instances, and each attribute lands
        # on its own helper.

        obj, stage = self._stage()
        sections = dict(self._quad_sections())
        sections.update(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0, 0, 0, 0], dtype=np.uint32)
        sections["inst.transforms"] = np.concatenate([
            self._wire_transform((0, 0, 0)),
            self._wire_transform((3, 0, 0)),
            self._wire_transform((3, 3, 0)),
            self._wire_transform((0, 3, 0)),
        ])
        attributes = [
            {
                "group": "mesh", "name": "base_load", "domain": "POINT", "type": "FLOAT",
                "components": 1, "count": 4, "section": "attr.0.values",
            },
            {
                "group": "mesh", "name": "def_load", "domain": "POINT", "type": "FLOAT",
                "components": 1, "count": 4, "definition": 0,
                "section": "idef.0.attr.1.values",
            },
        ]
        sections["attr.0.values"] = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32)
        sections["idef.0.attr.1.values"] = np.array([5.0, 6.0, 7.0, 8.0], dtype=np.float32)

        engine_apply._apply(obj, stage, sections, attributes)

        evaluated, mesh = self._realized_mesh(obj)
        try:
            # 4 base vertices + 4 quads of 4.
            self.assertEqual(len(mesh.vertices), 20)
            self.assertEqual(len(mesh.polygons), 5)
        finally:
            evaluated.to_mesh_clear()

        from stageloom.blender import helpers

        base = helpers.helper_for(obj, stage.key, "mesh")
        definition = helpers.definition_name(obj, stage.key, 0)
        definition_object = bpy.data.objects[definition]
        self.assertIsNotNone(base.data.attributes.get("base_load"))
        self.assertIsNone(base.data.attributes.get("def_load"))
        self.assertIsNotNone(definition_object.data.attributes.get("def_load"))
        self.assertIsNone(definition_object.data.attributes.get("base_load"))

    def test_the_group_is_reused_when_nothing_changed(self):
        # The rebuild check must agree with the wiring it just produced (it
        # must not count the base points helper as a row cloud and rebuild on
        # every apply.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        group = bpy.data.node_groups[nodes.group_name(stage.key)]
        helpers_map = helpers.ensure_helpers(obj, stage.key)
        definitions = nodes._definitions(obj, stage.key)
        self.assertTrue(nodes._group_matches(group, helpers_map, definitions))
        self.assertFalse(any(n.bl_idname == "GeometryNodeCollectionInfo" for n in group.nodes))

        # A definition leaving the *expected* set must make the current group
        # stale, so the next ensure_group rebuilds instead of drawing a ghost.
        self.assertFalse(nodes._group_matches(group, helpers_map, {}))

        # And a response without blocks must actually remove it.
        engine_apply._apply(obj, stage, {}, None)
        self.assertEqual(helpers.definition_collections(obj, stage.key), {})
        self.assertEqual(helpers.instance_clouds(obj, stage.key), {})

    def test_a_definition_only_output_is_not_reapplied_forever(self):
        # The 2026-10-20 FiraTower report: a stage whose output is only
        # definitions + rows has empty top-level helpers. The old emptiness
        # check looked only there, so every pass looked "missing" and applied
        # the same frame again. Check the helper each section actually writes.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        self.assertFalse(engine_apply._needs_repair(obj, stage, sections))

        # Clear only the definition prototype: the frame still names geometry
        # the helper no longer holds, so a replay must repair it.
        definition = bpy.data.objects[helpers.definition_name(obj, stage.key, 0)]
        definition.data.clear_geometry()
        self.assertTrue(engine_apply._needs_repair(obj, stage, sections))

    def test_a_mixed_frame_still_reapplies_a_cleared_base_helper(self):
        # Definition helpers must not mask a missing base helper: both are
        # checked against the sections that name them.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections())
        sections.update(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)
        self.assertFalse(engine_apply._needs_repair(obj, stage, sections))

        helpers.helper_for(obj, stage.key, "mesh").data.clear_geometry()
        self.assertTrue(engine_apply._needs_repair(obj, stage, sections))

    def test_apply_clears_definitions_that_go_away(self):

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        # A later response without blocks removes the prototype and its cloud.
        from stageloom.blender import helpers

        engine_apply._apply(obj, stage, {}, None)
        self.assertEqual(helpers.definition_collections(obj, stage.key), {})
        self.assertEqual(helpers.instance_clouds(obj, stage.key), {})

        evaluated, mesh = self._realized_mesh(obj)
        try:
            self.assertEqual(len(mesh.vertices), 0)
        finally:
            evaluated.to_mesh_clear()


    def test_plumbing_lives_in_the_stage_scene(self):
        # Helpers, definitions and row clouds are owned by the dedicated
        # "Stageloom Stage" scene, so the user's outliner holds only their own
        # collections; the node graph still resolves them across scenes.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["idef.1.inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["idef.1.inst.transforms"] = self._wire_transform((0, 0, 3))
        sections["inst.ref_def"] = np.array([1], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        stage_scene = helpers.stage_scene()
        user_scene = bpy.context.scene
        owned = [
            coll for coll in bpy.data.collections
            if coll.name.startswith(helpers.HELPER_PREFIX)
            or coll.name == helpers.COLLECTION_NAME
        ]
        self.assertTrue(owned)
        for coll in owned:
            self.assertIn(coll.name, [c.name for c in stage_scene.collection.children])
            self.assertNotIn(coll.name, [c.name for c in user_scene.collection.children])

        # Across scenes, the chain still draws.
        evaluated, mesh = self._realized_mesh(obj)
        try:
            zs = sorted(round(v.co.z, 3) for v in mesh.vertices)
            self.assertEqual(zs, [3.0, 3.0, 3.0, 3.0])
        finally:
            evaluated.to_mesh_clear()

    def test_old_layout_collections_are_adopted(self):
        # Sessions from before the stage scene have their plumbing linked into
        # the user's scene; the next use moves it, so no manual cleanup is
        # needed. A deleted stage scene is recreated the same way.
        from stageloom.blender import helpers

        obj, stage = self._stage()
        sections = dict(self._quad_sections("idef.0."))
        sections["inst.ref_def"] = np.array([0], dtype=np.uint32)
        sections["inst.transforms"] = self._wire_transform((0, 0, 0))
        engine_apply._apply(obj, stage, sections, None)

        user_scene = bpy.context.scene
        stage_scene = helpers.stage_scene()
        definitions = helpers.definition_collections(obj, stage.key)
        # The old layout: everything linked at the user's scene root.
        for coll in [bpy.data.collections[helpers.COLLECTION_NAME], definitions[0]]:
            user_scene.collection.children.link(coll)

        helpers.ensure_helpers(obj, stage.key)
        helpers.ensure_definition_parts(obj, stage.key, 0, 1)
        for coll in [bpy.data.collections[helpers.COLLECTION_NAME], definitions[0]]:
            self.assertNotIn(coll.name, [c.name for c in user_scene.collection.children])
            self.assertIn(coll.name, [c.name for c in stage_scene.collection.children])

        # adopt_existing() (register / file load) does it without a use.
        for coll in [bpy.data.collections[helpers.COLLECTION_NAME], definitions[0]]:
            user_scene.collection.children.link(coll)
        helpers.adopt_existing()
        for coll in [bpy.data.collections[helpers.COLLECTION_NAME], definitions[0]]:
            self.assertNotIn(coll.name, [c.name for c in user_scene.collection.children])

        # Deleting the stage scene is repaired on the next use.
        bpy.data.scenes.remove(stage_scene)
        helpers.collection()
        self.assertIsNotNone(bpy.data.scenes.get(helpers.SCENE_NAME))
        self.assertIn(
            helpers.COLLECTION_NAME,
            [c.name for c in helpers.stage_scene().collection.children],
        )


def _rotation_matrix(rng):
    import mathutils

    quaternion = mathutils.Quaternion(
        (rng.normal(), rng.normal(), rng.normal(), rng.normal())
    )
    quaternion.normalize()
    return np.array(quaternion.to_matrix(), dtype=np.float32)


def _wire_basis(basis, translation):
    matrix = np.eye(4, dtype=np.float32)
    matrix[:3, :3] = basis
    matrix[:3, 3] = translation
    return matrix.reshape(-1)


def _mathutils_rows(rows):
    """The per-row decomposition the batch path replaced, for comparison."""
    from stageloom.blender import helpers

    positions = np.empty((len(rows), 3), dtype=np.float32)
    rotations = np.empty((len(rows), 4), dtype=np.float32)
    scales = np.empty((len(rows), 3), dtype=np.float32)
    for row, (_target, matrix) in enumerate(rows):
        local = helpers.matrix_of(matrix)
        position = local.to_translation()
        quaternion = local.to_quaternion()
        positions[row] = position
        rotations[row] = (quaternion.w, quaternion.x, quaternion.y, quaternion.z)
        scales[row] = local.to_scale()
    return positions, rotations, scales


class InstanceRowBatchTests(unittest.TestCase):
    """The batch row write keeps mathutils' decomposition, including the
    det<0 sign convention, and reports the first sheared row once."""

    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)

    def _cloud(self, name):
        cloud = bpy.data.objects.new(name, bpy.data.pointclouds.new(name))
        bpy.context.scene.collection.objects.link(cloud)
        return cloud

    def _read(self, cloud, count):
        data = cloud.data
        positions = np.empty(count * 3, dtype=np.float32)
        data.points.foreach_get("co", positions)
        rotations = np.empty(count * 4, dtype=np.float32)
        data.attributes["rotation"].data.foreach_get("value", rotations)
        scales = np.empty(count * 3, dtype=np.float32)
        data.attributes["scale"].data.foreach_get("vector", scales)
        children = np.empty(count, dtype=np.int32)
        data.attributes["child"].data.foreach_get("value", children)
        return (
            positions.reshape(count, 3),
            rotations.reshape(count, 4),
            scales.reshape(count, 3),
            children,
        )

    def test_batch_rows_match_the_mathutils_decomposition(self):
        rng = np.random.default_rng(20261122)
        rows = []
        for index in range(128):
            basis = _rotation_matrix(rng) * rng.uniform(
                0.2, 4.0, 3
            ).astype(np.float32)[None, :]
            if index % 5 == 0:
                # A mirrored transform: mathutils folds the sign into all three
                # scales, and the rotation is the sign-normalized basis.
                basis[:, index % 3] *= -1.0
            rows.append(
                (index % 3, _wire_basis(basis, rng.uniform(-9.0, 9.0, 3)))
            )
        cloud = self._cloud("batch-cloud")
        engine_apply._write_rows_cloud(cloud, rows, "batch", with_child=True)
        positions, rotations, scales, children = self._read(cloud, len(rows))
        expected_positions, expected_rotations, expected_scales = _mathutils_rows(rows)

        np.testing.assert_array_equal(positions, expected_positions)
        np.testing.assert_array_equal(scales, expected_scales)
        # q and -q are the same rotation; the sign convention is not part of
        # what the node group reads.
        dots = np.abs(np.sum(rotations * expected_rotations, axis=1))
        np.testing.assert_allclose(dots, 1.0, atol=1e-5)
        np.testing.assert_array_equal(children, [target for target, _m in rows])

    def test_a_sheared_row_is_warned_once_and_named(self):
        from unittest import mock

        rng = np.random.default_rng(7)
        rows = [
            (0, _wire_basis(_rotation_matrix(rng), (0.0, 0.0, 0.0))),
            (0, _wire_basis(_rotation_matrix(rng), (1.0, 0.0, 0.0))),
        ]
        sheared = _rotation_matrix(rng)
        sheared[0, 1] += 0.5
        rows.append((0, _wire_basis(sheared, (2.0, 0.0, 0.0))))
        another = _rotation_matrix(rng)
        another[1, 0] += 0.5
        rows.append((0, _wire_basis(another, (3.0, 0.0, 0.0))))

        cloud = self._cloud("shear-cloud")
        with mock.patch.object(engine_apply.prefs, "log") as log:
            engine_apply._write_rows_cloud(cloud, rows, "shear-key")

        lines = [call.args[0] for call in log.call_args_list]
        self.assertEqual(len(lines), 1)
        self.assertIn("instance transform 2 has shear", lines[0])
        self.assertIn("shear-key", lines[0])

    def test_a_degenerate_transform_keeps_its_mathutils_decomposition(self):
        rng = np.random.default_rng(11)
        zero = np.zeros((4, 4), dtype=np.float32)
        zero[3, 3] = 1.0
        rank_one = np.outer(
            rng.normal(size=3).astype(np.float32),
            rng.normal(size=3).astype(np.float32),
        )
        flat_axis = _rotation_matrix(rng)
        flat_axis[:, 1] = 0.0
        rows = [
            (0, zero.reshape(-1)),
            (0, _wire_basis(rank_one, (4.0, 0.0, 0.0))),
            (0, _wire_basis(flat_axis, (5.0, 0.0, 0.0))),
            (0, _wire_basis(_rotation_matrix(rng), (6.0, 0.0, 0.0))),
        ]

        cloud = self._cloud("degenerate-cloud")
        engine_apply._write_rows_cloud(cloud, rows, "degenerate", with_child=True)
        positions, rotations, scales, _children = self._read(cloud, len(rows))
        expected_positions, expected_rotations, expected_scales = _mathutils_rows(rows)

        np.testing.assert_array_equal(positions, expected_positions)
        np.testing.assert_allclose(scales, expected_scales, atol=1e-6)
        dots = np.abs(np.sum(rotations * expected_rotations, axis=1))
        np.testing.assert_allclose(dots, 1.0, atol=1e-6)


class EnginePrefixTests(unittest.TestCase):
    """The product's prefix path end to end: a real stack object, a real
    Instance-on-Points modifier, a real stage added through the operator.
    Locks the setup the live loop depends on and the two semantics that are
    easy to trip over."""

    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")

    def _instance_group(self, name, points_obj, source_obj):
        group = bpy.data.node_groups.new(name, "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        source = group.nodes.new("GeometryNodeObjectInfo")
        source.inputs["Object"].default_value = source_obj
        source.transform_space = "ORIGINAL"
        points = group.nodes.new("GeometryNodeObjectInfo")
        points.inputs["Object"].default_value = points_obj
        points.transform_space = "ORIGINAL"
        group.links.new(source.outputs["Geometry"], iono.inputs["Instance"])
        group.links.new(points.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
        return group

    def _scene(self):
        from stageloom.blender import stack as stack_mod

        source = _quad("prefix-source")
        points = _points("prefix-points", [(0, 0, 0), (3, 0, 0)])
        holder = _quad("prefix-holder")
        group = self._instance_group("prefix-IoP", points, source)
        modifier = holder.modifiers.new("GN", "NODES")
        modifier.node_group = group
        bpy.context.view_layer.objects.active = holder
        holder.modifiers.active = modifier
        bpy.ops.stageloom.add_stage(label="Prefix")
        stage = holder.gh_stack.stages[-1]
        return holder, stage, group, modifier, stack_mod

    def _multipart_scene(self):
        from stageloom.blender import stack as stack_mod

        first = _quad("multi-source-a")
        second = _quad("multi-source-b")
        _offset_mesh(second, 10.0)
        coll = _collection("multi-sources", first, second)
        points = _points("multi-points", [(0, 0, 0)])
        holder = _quad("multi-holder")
        group = bpy.data.node_groups.new("multi-IoP", "GeometryNodeTree")
        group.interface.new_socket(
            "Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
        )
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        cinfo = group.nodes.new("GeometryNodeCollectionInfo")
        cinfo.inputs["Collection"].default_value = coll
        cinfo.inputs["Separate Children"].default_value = True
        cinfo.inputs["Reset Children"].default_value = False
        pinfo = group.nodes.new("GeometryNodeObjectInfo")
        pinfo.inputs["Object"].default_value = points
        pinfo.transform_space = "ORIGINAL"
        group.links.new(cinfo.outputs["Instances"], iono.inputs["Instance"])
        group.links.new(pinfo.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
        modifier = holder.modifiers.new("GN", "NODES")
        modifier.node_group = group
        bpy.context.view_layer.objects.active = holder
        holder.modifiers.active = modifier
        bpy.ops.stageloom.add_stage(label="Multi")
        stage = holder.gh_stack.stages[-1]
        return holder, stage, stack_mod

    @staticmethod
    def _prefix(holder, stage, stack_mod):
        # The add-on's module copy, not `blender.stageloom`: the registered
        # depsgraph handler and the engine state (`_prefix_epoch`, `_dirty`,
        # the memos) live in the module Blender enabled.

        return engine_request._prefix_sections(holder, stack_mod.stack_of(holder), stage)

    def test_stage_after_the_instance_modifier_ships_definitions(self):
        holder, stage, _group, _modifier, stack_mod = self._scene()
        sections, _hash, _attributes, definitions = self._prefix(holder, stage, stack_mod)
        names = [name for name, _dtype, _values in sections]
        self.assertEqual(definitions, [{"name": "prefix-source"}])
        self.assertIn("idef.0.mesh.verts", names)
        self.assertIn("inst.ref_def", names)
        self.assertEqual(list(dict((n, v) for n, _d, v in sections)["inst.ref_def"]), [0, 0])

    def test_a_peer_without_blocks_2_gets_split_definitions_and_a_warning(self):
        # §8: the capability is retained from the peer's `hello`; without it a
        # multi-part definition is shipped as one single-part definition per
        # part with a visible note, never as a frame an old peer would collapse.
        holder, stage, stack_mod = self._multipart_scene()
        session = ManualSession([stage.key], caps=[])
        ENGINE.prefix_memo.clear()
        ENGINE.prefix_batch.clear()
        ENGINE.prefix_batch_built = False
        try:
            sections, _hash, _attributes, definitions = self._prefix(
                holder, stage, stack_mod
            )
            names = [name for name, _dtype, _values in sections]
            self.assertEqual(len(definitions), 2)
            self.assertTrue(all("parts" not in entry for entry in definitions))
            self.assertIn("idef.0.mesh.verts", names)
            self.assertIn("idef.1.mesh.verts", names)
            self.assertFalse(any(name.startswith("idef.0.0.") for name in names))
            self.assertIn("blocks/2", stage.input_warnings)
            self.assertEqual(
                list(dict((n, v) for n, _d, v in sections)["inst.ref_def"]), [0, 1]
            )

            # A peer that does advertise it gets the native two-part frame and
            # the warning goes away.
            session.update(caps=["blocks/2"])
            ENGINE.prefix_memo.clear()
            ENGINE.prefix_batch.clear()
            ENGINE.prefix_batch_built = False
            sections, _hash, _attributes, definitions = self._prefix(
                holder, stage, stack_mod
            )
            names = [name for name, _dtype, _values in sections]
            self.assertEqual(definitions[0].get("parts"), 2)
            self.assertIn("idef.0.0.mesh.verts", names)
            self.assertIn("idef.0.1.mesh.verts", names)
            self.assertEqual(stage.input_warnings, "")
        finally:
            session.close()

    def test_stage_before_the_instance_modifier_ships_none(self):
        holder, stage, _group, _modifier, stack_mod = self._scene()
        order = [m.name for m in holder.modifiers]
        holder.modifiers.move(order.index("Stageloom · Prefix"), 0)
        sections, _hash, _attributes, definitions = self._prefix(holder, stage, stack_mod)
        self.assertEqual(definitions, [])
        self.assertFalse(any(name == "inst.ref_def" for name, _d, _v in sections))

    def test_graph_edit_after_the_first_read_is_seen(self):
        # The memo follows edits inside the node group: a graph that stops
        # creating instances stops shipping definitions, and one that starts
        # again ships them. The edit is evaluated, which is what a session's
        # event loop does between the write and the next pass; `-b` has no loop,
        # so it is asked for explicitly.
        holder, stage, group, modifier, stack_mod = self._scene()
        _sections, _hash, _attributes, definitions = self._prefix(holder, stage, stack_mod)
        self.assertEqual(len(definitions), 1)

        group.nodes.clear()
        group.interface.clear()
        bpy.context.view_layer.update()
        _sections, _hash, _attributes, definitions = self._prefix(holder, stage, stack_mod)
        self.assertEqual(definitions, [])

        points = bpy.data.objects["prefix-points"]
        source = bpy.data.objects["prefix-source"]
        modifier.node_group = self._instance_group("prefix-IoP2", points, source)
        bpy.context.view_layer.update()
        _sections, _hash, _attributes, definitions = self._prefix(holder, stage, stack_mod)
        self.assertEqual(len(definitions), 1)


class EngineUpdateTests(unittest.TestCase):
    """A geometry edit the prefix reads must ship a new full frame with the new
    definition. The depsgraph handler cannot fire under ``-b``, so these tests
    bump the epoch keys it would name (its exact behavior in a session) and
    capture what the engine would send.

    Regression for the live report "updating the instance geometry does not
    update the blocks": instancing a *collection* left its members out of the
    reference list, so editing one never moved the revision."""

    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")

        self.server = server
        self._original_send = server.SERVER.send
        self.session = None
        self.frames = []
        server.SERVER.send = lambda frame: self.frames.append(frame) or True

    def tearDown(self):
        if self.session is not None:
            self.session.close()
        self.server.SERVER.send = self._original_send

    def _capture(self, obj, record, stage):
        from stageloom.core import codec

        if self.session is None or stage.key not in self.session.stages:
            if self.session is not None:
                self.session.close()
            self.session = ManualSession([stage.key])
        engine_request._process_stage(obj, record, stage)
        header, sections = codec.decode_frame(self.frames[-1])
        return header, sections

    @staticmethod
    def _edit(owner, object_name):

        owner.data.vertices[0].co.x += 0.5
        owner.data.update()
        # The engine's own writing of UI edits stands in for the tag Blender
        # gives a real edit: one global depsgraph generation, no per-datablock
        # counters (the live path is depsgraph-authoritative now).
        engine_request._bump_epochs(None)

    def _collection_scene(self):
        from stageloom.blender import stack as stack_mod

        member = _quad("update-member")
        collection = bpy.data.collections.new("update-coll")
        bpy.context.scene.collection.children.link(collection)
        collection.objects.link(member)
        points = _points("update-points", [(0, 0, 0), (1, 0, 0)])
        holder = _quad("update-holder")

        group = bpy.data.node_groups.new("update-IoP", "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        cinfo = group.nodes.new("GeometryNodeCollectionInfo")
        cinfo.inputs["Collection"].default_value = collection
        cinfo.inputs["Separate Children"].default_value = False
        cinfo.inputs["Reset Children"].default_value = False
        pinfo = group.nodes.new("GeometryNodeObjectInfo")
        pinfo.inputs["Object"].default_value = points
        pinfo.transform_space = "ORIGINAL"
        group.links.new(cinfo.outputs["Instances"], iono.inputs["Instance"])
        group.links.new(pinfo.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])

        modifier = holder.modifiers.new("GN", "NODES")
        modifier.node_group = group
        bpy.context.view_layer.objects.active = holder
        holder.modifiers.active = modifier
        bpy.ops.stageloom.add_stage(label="Update")
        stage = holder.gh_stack.stages[-1]
        return holder, member, stage, stack_mod.stack_of(holder)

    def test_a_collection_members_edit_ships_a_new_definition(self):

        holder, member, stage, record = self._collection_scene()
        header, sections = self._capture(holder, record, stage)
        self.assertEqual((header.get("geom") or {}).get("mode"), "full")
        self.assertEqual(
            [entry["name"] for entry in header.get("definitions")],
            ["update-coll", "update-member"],
        )
        before = np.asarray(sections["idef.1.mesh.verts"], dtype=np.float32)

        self._edit(member, "update-member")
        ENGINE.pending_of(record.stack_id, stage.key).clear()
        header, sections = self._capture(holder, record, stage)

        self.assertEqual((header.get("geom") or {}).get("mode"), "full")
        after = np.asarray(sections["idef.1.mesh.verts"], dtype=np.float32)
        self.assertFalse(np.array_equal(before, after))

    def test_a_lost_answer_is_retried_without_an_edit(self):
        # The timeout lives in the per-stage pass, which runs only for dirty
        # objects; a lost answer (a disconnect) dirties nothing, so the timer
        # nudges a stage that has waited past the timeout.
        import time


        holder, member, stage, record = self._collection_scene()
        self._capture(holder, record, stage)
        self.assertGreater(
            ENGINE.waiting_seconds(record.stack_id, stage.key),
            0.0,
            "the captured request is not reported as in flight",
        )

        pending = ENGINE.pending_of(record.stack_id, stage.key)
        self.assertTrue(pending)
        for rid in list(pending):
            pending[rid] = time.monotonic() - 1000.0
        ENGINE.dirty.clear()
        ENGINE.last_stall_check = 0.0
        engine_triggers._nudge_stalled_waits()
        self.assertIn(holder.name, ENGINE.dirty)

    def test_an_object_sources_edit_ships_a_new_definition(self):

        source = _quad("update-source")
        points = _points("update-opoints", [(0, 0, 0), (1, 0, 0)])
        holder = _quad("update-oholder")
        group = bpy.data.node_groups.new("update-oIoP", "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        output = group.nodes.new("NodeGroupOutput")
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        src = group.nodes.new("GeometryNodeObjectInfo")
        src.inputs["Object"].default_value = source
        src.transform_space = "ORIGINAL"
        pinfo = group.nodes.new("GeometryNodeObjectInfo")
        pinfo.inputs["Object"].default_value = points
        pinfo.transform_space = "ORIGINAL"
        group.links.new(src.outputs["Geometry"], iono.inputs["Instance"])
        group.links.new(pinfo.outputs["Geometry"], iono.inputs["Points"])
        group.links.new(iono.outputs["Instances"], output.inputs["Geometry"])
        modifier = holder.modifiers.new("GN", "NODES")
        modifier.node_group = group
        bpy.context.view_layer.objects.active = holder
        holder.modifiers.active = modifier
        bpy.ops.stageloom.add_stage(label="UpdateO")
        stage = holder.gh_stack.stages[-1]
        from stageloom.blender import stack as stack_mod

        record = stack_mod.stack_of(holder)

        header, sections = self._capture(holder, record, stage)
        self.assertEqual(header.get("definitions"), [{"name": "update-source"}])
        before = np.asarray(sections["idef.0.mesh.verts"], dtype=np.float32)

        self._edit(source, "update-source")
        ENGINE.pending_of(record.stack_id, stage.key).clear()
        header, sections = self._capture(holder, record, stage)

        self.assertEqual((header.get("geom") or {}).get("mode"), "full")
        after = np.asarray(sections["idef.0.mesh.verts"], dtype=np.float32)
        self.assertFalse(np.array_equal(before, after))


if __name__ == "__main__":
    unittest.main()
