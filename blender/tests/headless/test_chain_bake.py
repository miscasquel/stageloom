"""Layer B: stage dependencies upstream and downstream, and the chain bake.

Run with:

    scripts/test-blender

A stage depends on the stages before it on its own object and on the stages of
objects or collections its prefix reads, transitively. Its dependents are the
later stages on its object and the stages of objects whose prefix reads its
object, transitively. Bake uses both: upstream stages are frozen for a stable
input, downstream stages are triggered once with the baked output and frozen,
but only the selected stage gets native bake data (ADR 0015).
"""

import hashlib
import os
import shutil
import tempfile
import time
import unittest

import bpy
import numpy as np

from harness import (
    SCALE,
    free_port,
    isolate_data_root,
    keyframe_scale,
    pump,
    report_of,
    requests_of,
    start_fake,
    stop_fake,
)
from test_duplicates import enable, make_stack  # noqa: E402
from stageloom.blender.engine.dependencies import (  # noqa: E402
    stage_closure,
    stage_dependencies,
    stage_dependents,
    topological_stage_order,
)
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import lifecycle as engine_lifecycle
from stageloom.blender.engine import triggers as engine_triggers


def _cube(name, calc_uvs=True):
    bpy.ops.mesh.primitive_cube_add(size=2.0, calc_uvs=calc_uvs)
    obj = bpy.context.object
    obj.name = name
    return obj


def _add_stage(obj, label):
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.stageloom.add_stage(label=label)
    return obj.gh_stack.stages[-1]


def _reading_group(name, reference, join=False):
    """A Geometry Nodes group that reads an Object or a Collection.

    With ``join`` the read geometry is added to the prefix the modifier
    receives, instead of replacing it, so a stage after it sees both.
    """
    group = bpy.data.node_groups.new(name, "GeometryNodeTree")
    group.interface.new_socket(
        "Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
    )
    if join:
        group.interface.new_socket(
            "Geometry", in_out="INPUT", socket_type="NodeSocketGeometry"
        )
    if isinstance(reference, bpy.types.Collection):
        node = group.nodes.new("GeometryNodeCollectionInfo")
        node.inputs["Collection"].default_value = reference
        output = node.outputs["Instances"]
    else:
        node = group.nodes.new("GeometryNodeObjectInfo")
        node.inputs["Object"].default_value = reference
        node.transform_space = "ORIGINAL"
        output = node.outputs["Geometry"]
    if join:
        group_in = group.nodes.new("NodeGroupInput")
        join_node = group.nodes.new("GeometryNodeJoinGeometry")
        group.links.new(group_in.outputs["Geometry"], join_node.inputs["Geometry"])
        group.links.new(output, join_node.inputs["Geometry"])
        output = join_node.outputs["Geometry"]
    group_out = group.nodes.new("NodeGroupOutput")
    group.links.new(output, group_out.inputs["Geometry"])
    return group


def _read_before(obj, name, reference, join=False):
    """Insert a reading modifier so a stage added next sits after it."""
    modifier = obj.modifiers.new(name, "NODES")
    modifier.node_group = _reading_group(name + "Group", reference, join=join)
    obj.modifiers.active = modifier
    return modifier


def _mesh_geometry(mesh):
    """A stable (vertex count, coordinate hash, max coordinate) for a mesh."""
    count = len(mesh.vertices)
    if not count:
        return (0, hashlib.sha256(b"").hexdigest(), 0.0)
    co = np.empty(count * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    return (
        count,
        hashlib.sha256(co.tobytes()).hexdigest(),
        float(np.abs(co).max()),
    )


def _evaluated_geometry(obj):
    """The object's evaluated output, through every modifier in the stack."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    if mesh is None:
        return (0, "", 0.0)
    try:
        return _mesh_geometry(mesh)
    finally:
        evaluated.to_mesh_clear()


def _helper_mesh_geometry(obj, stage_key):
    """The mesh a stage's helper holds: its last applied Grasshopper output."""
    from stageloom.blender import helpers

    helper = helpers.helper_for(obj, stage_key, "mesh")
    if helper is None:
        raise AssertionError("the stage has no mesh helper")
    return _mesh_geometry(helper.data)


class DependencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.helpers, cls.nodes, cls.props, cls.stack_mod, cls.bridge = enable(cls)

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def setUp(self):
        # Every test owns its scene: remove the user objects and the staging
        # plumbing they link, then build the few objects the test names.
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)

    def _assert_stages(self, pairs, expected):
        self.assertEqual(len(pairs), len(expected), "dependency count differs")
        for (owner, stage), (want_owner, want_stage) in zip(pairs, expected):
            self.assertEqual(
                owner.as_pointer(),
                want_owner.as_pointer(),
                "dependency object differs",
            )
            self.assertEqual(
                stage.as_pointer(),
                want_stage.as_pointer(),
                "dependency stage differs",
            )

    def test_01_same_object_chain_is_upstream_only(self):
        obj = _cube("Chain")
        stage_a = _add_stage(obj, "A")
        bevel = obj.modifiers.new("MidBevel", "BEVEL")
        obj.modifiers.active = bevel
        stage_b = _add_stage(obj, "B")

        self._assert_stages(stage_dependencies(obj, stage_b), [(obj, stage_a)])
        self.assertEqual(
            stage_dependencies(obj, stage_a),
            [],
            "the first stage depends on a downstream stage",
        )

    def test_02_a_prefix_object_reference_reaches_its_stage(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        holder = _cube("Holder")
        _read_before(holder, "ReadsSource", source)
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage), [(source, source_stage)]
        )

    def test_03_transitive_object_references_are_walked(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        middle = _cube("Middle")
        _read_before(middle, "ReadsSource", source)
        middle_stage = _add_stage(middle, "Middle")
        holder = _cube("Holder")
        _read_before(holder, "ReadsMiddle", middle)
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage),
            [(middle, middle_stage), (source, source_stage)],
        )

    def test_04_a_collection_reference_contributes_its_members(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        collection = bpy.data.collections.new("DependencySources")
        bpy.context.scene.collection.children.link(collection)
        collection.objects.link(source)
        holder = _cube("Holder")
        _read_before(holder, "ReadsCollection", collection)
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage), [(source, source_stage)]
        )

    def test_05_a_downstream_consumer_is_not_upstream(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        holder = _cube("Holder")
        _read_before(holder, "ReadsSource", source)
        holder_stage = _add_stage(holder, "Holder")

        dependencies = stage_dependencies(source, source_stage)
        self.assertEqual(
            dependencies, [], "a stage that reads the selected stage was included"
        )
        self.assertNotIn(
            holder_stage.key,
            [stage.key for _obj, stage in dependencies],
            "the downstream consumer stage was included",
        )

    def test_06_an_unrelated_object_is_absent(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        holder = _cube("Holder")
        _read_before(holder, "ReadsSource", source)
        holder_stage = _add_stage(holder, "Holder")
        _unrelated, unrelated_stage = make_stack("Unrelated", "Unrelated", params=None)

        dependencies = stage_dependencies(holder, holder_stage)
        self._assert_stages(dependencies, [(source, source_stage)])
        self.assertNotIn(
            unrelated_stage.key,
            [stage.key for _obj, stage in dependencies],
            "an unrelated object's stage was included",
        )

    def test_07_a_cycle_terminates_and_returns_each_stage_once(self):
        first = _cube("First")
        second = _cube("Second")
        _read_before(first, "ReadsSecond", second)
        first_stage = _add_stage(first, "First")
        _read_before(second, "ReadsFirst", first)
        second_stage = _add_stage(second, "Second")

        first_dependencies = stage_dependencies(first, first_stage)
        second_dependencies = stage_dependencies(second, second_stage)
        self._assert_stages(first_dependencies, [(second, second_stage)])
        self._assert_stages(second_dependencies, [(first, first_stage)])
        self.assertEqual(
            len(first_dependencies),
            len(set((owner.as_pointer(), stage.key) for owner, stage in first_dependencies)),
            "the cycle returned a stage twice",
        )

    def test_08_an_intermediate_object_without_a_stage_is_traversed(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        middle = _cube("Middle")
        _read_before(middle, "ReadsSource", source)
        holder = _cube("Holder")
        _read_before(holder, "ReadsMiddle", middle)
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage), [(source, source_stage)]
        )

    def test_09_nested_node_groups_are_walked(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        inner = _reading_group("InnerReadsSource", source)
        outer = bpy.data.node_groups.new("OuterReadsSource", "GeometryNodeTree")
        outer.interface.new_socket(
            "Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
        )
        group_node = outer.nodes.new("GeometryNodeGroup")
        group_node.node_tree = inner
        group_out = outer.nodes.new("NodeGroupOutput")
        outer.links.new(group_node.outputs["Geometry"], group_out.inputs["Geometry"])

        holder = _cube("Holder")
        modifier = holder.modifiers.new("ReadsNested", "NODES")
        modifier.node_group = outer
        holder.modifiers.active = modifier
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage), [(source, source_stage)]
        )

    def test_10_a_geometry_nodes_modifier_object_input_is_read(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        group = bpy.data.node_groups.new("InputReadsSource", "GeometryNodeTree")
        group.interface.new_socket(
            "Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
        )
        group.interface.new_socket("Source", in_out="INPUT", socket_type="NodeSocketObject")
        group_in = group.nodes.new("NodeGroupInput")
        info = group.nodes.new("GeometryNodeObjectInfo")
        group.links.new(group_in.outputs["Source"], info.inputs["Object"])
        group_out = group.nodes.new("NodeGroupOutput")
        group.links.new(info.outputs["Geometry"], group_out.inputs["Geometry"])

        holder = _cube("Holder")
        modifier = holder.modifiers.new("ReadsInput", "NODES")
        modifier.node_group = group
        for key in modifier.properties.inputs.keys():
            modifier.properties.inputs[key]["value"] = source
        holder.modifiers.active = modifier
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage), [(source, source_stage)]
        )

    def test_11_a_native_modifier_object_property_is_read(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        holder = _cube("Holder")
        boolean = holder.modifiers.new("ReadsSource", "BOOLEAN")
        boolean.object = source
        holder.modifiers.active = boolean
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage), [(source, source_stage)]
        )

    def test_12_a_generator_stage_has_no_upstream_stages(self):
        source, _source_stage = make_stack("Source", "Source", params=None)
        obj = _cube("Generator")
        _read_before(obj, "ReadsSource", source)
        _add_stage(obj, "Earlier")
        generator = _add_stage(obj, "Generator")
        generator.input_mode = self.stack_mod.INPUT_GENERATOR

        self.assertEqual(
            stage_dependencies(obj, generator),
            [],
            "a generator stage depends on a prefix it never reads",
        )

    def test_13_a_referenced_objects_post_stage_modifier_is_walked(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        target, target_stage = make_stack("Target", "Target", params=None)
        boolean = source.modifiers.new("ReadsTarget", "BOOLEAN")
        boolean.object = target
        holder = _cube("Holder")
        _read_before(holder, "ReadsSource", source)
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage),
            [(source, source_stage), (target, target_stage)],
        )

    def test_14_sl_named_user_data_is_not_plumbing(self):
        source, source_stage = make_stack("SL Source", "Source", params=None)
        collection = bpy.data.collections.new("SL User Sources")
        bpy.context.scene.collection.children.link(collection)
        collection.objects.link(source)
        holder = _cube("Holder")
        _read_before(holder, "ReadsCollection", collection)
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependencies(holder, holder_stage), [(source, source_stage)]
        )

    def test_15_same_object_dependents_follow_stack_order(self):
        obj = _cube("Chain")
        stage_a = _add_stage(obj, "A")
        obj.modifiers.active = obj.modifiers.new("MidBevel1", "BEVEL")
        stage_b = _add_stage(obj, "B")
        obj.modifiers.active = obj.modifiers.new("MidBevel2", "BEVEL")
        stage_c = _add_stage(obj, "C")

        self._assert_stages(
            stage_dependents(obj, stage_a), [(obj, stage_b), (obj, stage_c)]
        )
        self._assert_stages(stage_dependents(obj, stage_b), [(obj, stage_c)])
        self.assertEqual(
            stage_dependents(obj, stage_c),
            [],
            "the last stage returned a downstream dependent",
        )

    def test_16_cross_object_and_transitive_dependents_are_walked(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        middle = _cube("Middle")
        _read_before(middle, "ReadsSource", source)
        middle_stage = _add_stage(middle, "Middle")
        holder = _cube("Holder")
        _read_before(holder, "ReadsMiddle", middle)
        holder_stage = _add_stage(holder, "Holder")

        self._assert_stages(
            stage_dependents(source, source_stage),
            [(middle, middle_stage), (holder, holder_stage)],
        )
        self._assert_stages(
            stage_dependents(middle, middle_stage), [(holder, holder_stage)]
        )

    def test_17_a_self_object_reference_does_not_return_the_stage_itself(self):
        obj = _cube("SelfReader")
        _read_before(obj, "ReadsSelf", obj)
        stage = _add_stage(obj, "Self")
        obj.modifiers.active = obj.modifiers.new("After", "BEVEL")
        later = _add_stage(obj, "Later")

        self._assert_stages(stage_dependents(obj, stage), [(obj, later)])

    def test_18_a_dependent_cycle_terminates_and_returns_each_stage_once(self):
        first = _cube("First")
        second = _cube("Second")
        _read_before(first, "ReadsSecond", second)
        first_stage = _add_stage(first, "First")
        _read_before(second, "ReadsFirst", first)
        second_stage = _add_stage(second, "Second")

        first_dependents = stage_dependents(first, first_stage)
        second_dependents = stage_dependents(second, second_stage)
        self._assert_stages(first_dependents, [(second, second_stage)])
        self._assert_stages(second_dependents, [(first, first_stage)])
        self.assertEqual(
            len(first_dependents),
            len(set((owner.as_pointer(), stage.key) for owner, stage in first_dependents)),
            "the cycle returned a stage twice",
        )

    def test_19_a_generator_does_not_read_the_prefix_before_it(self):
        obj = _cube("GeneratorStack")
        stage_a = _add_stage(obj, "A")
        generator = _add_stage(obj, "Generator")
        generator.input_mode = self.stack_mod.INPUT_GENERATOR

        self.assertEqual(
            stage_dependents(obj, stage_a),
            [],
            "a generator stage was reported as a prefix dependent",
        )

    def test_20_cross_object_dependency_order_is_topological(self):
        # Create the consumer object before its source so the object index order
        # is the opposite of the dependency.
        holder = _cube("ConsumerCreatedFirst")
        source, source_stage = make_stack("SourceCreatedSecond", "Source", params=None)
        _read_before(holder, "ReadsSource", source)
        holder_stage = _add_stage(holder, "Consumer")
        self.assertLess(
            [obj.name for obj in bpy.data.objects].index(holder.name),
            [obj.name for obj in bpy.data.objects].index(source.name),
            "the consumer was not created before the source object",
        )

        order = topological_stage_order(
            [(holder, holder_stage), (source, source_stage)]
        )
        self._assert_stages(order, [(source, source_stage), (holder, holder_stage)])

        upstream, dependents = stage_closure(holder, holder_stage)
        self._assert_stages(upstream, [(source, source_stage)])
        self.assertEqual(dependents, [])

        chain = _cube("OrderChain")
        stage_a = _add_stage(chain, "A")
        chain.modifiers.active = chain.modifiers.new("MidBevel", "BEVEL")
        stage_b = _add_stage(chain, "B")
        self._assert_stages(
            topological_stage_order([(chain, stage_a), (chain, stage_b)]),
            [(chain, stage_a), (chain, stage_b)],
        )


class _BakeFixture(unittest.TestCase):
    """The real operator, native Bake node and add-on server, one fake client
    per stage. The native bake steps the scene frames headlessly, so the gate
    is exercised for real rather than through a bookkeeping seam."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-bake-freeze-"))
        import stageloom.blender.bridge as bridge
        import stageloom.blender.engine as engine
        import stageloom.blender.nodes as nodes

        cls.bridge = bridge
        cls.engine = engine
        cls.nodes = nodes
        cls.port = free_port()
        if not engine.start_server(cls.port):
            raise AssertionError("the add-on server did not start")
        time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def setUp(self):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        ENGINE.prefix_memo.clear()
        ENGINE.clear_runtimes()
        ENGINE.verify.clear()
        ENGINE.dirty.clear()
        ENGINE.playback_sync = False
        ENGINE.bake_sync = False
        ENGINE.bake_progress = None
        self.fakes = []
        self.reports = {}
        scene = bpy.context.scene
        scene.frame_start = 1
        scene.frame_end = 3
        scene.frame_set(1)
        scene.sync_mode = "NONE"
        self.blend_dir = tempfile.mkdtemp(prefix="stageloom-bake-freeze-blend-")
        self.addCleanup(shutil.rmtree, self.blend_dir, ignore_errors=True)

    def tearDown(self):
        self._stop_fakes()
        ENGINE.playback_sync = False
        ENGINE.bake_sync = False
        ENGINE.bake_progress = None

    def _stop_fakes(self):
        for fake in self.fakes:
            stop_fake(fake)
        self.fakes = []
        if not pump(seconds=5.0, until=lambda: not self.bridge.state["clients"]):
            raise AssertionError("the bake fakes never disconnected")

    def _start_fake(self, stage, *extra):
        report = os.path.join(
            tempfile.gettempdir(), "fake_gh_bake_%s.json" % stage.key
        )
        if os.path.exists(report):
            os.remove(report)
        self.fakes.append(
            start_fake(stage.key, report, "--delay-ms", "10", *extra, port=self.port)
        )
        self.reports[stage.key] = report

    def _wait_clients(self, count):
        deadline = time.time() + 10.0
        while time.time() < deadline and self.bridge.state["clients"] < count:
            time.sleep(0.02)
        if self.bridge.state["clients"] < count:
            raise AssertionError("the bake fakes never connected")

    def _settle(self, *stages):
        if not pump(
            seconds=15.0, until=lambda: all(stage.state == "ok" for stage in stages)
        ):
            raise AssertionError(
                "the stages never settled: %r"
                % [(stage.key, stage.state, stage.error) for stage in stages]
            )

    def _save(self):
        bpy.ops.wm.save_as_mainfile(
            filepath=os.path.join(self.blend_dir, "bake.blend")
        )

    @staticmethod
    def _failure_marker(stage):
        path = os.path.join(
            tempfile.gettempdir(), "fake_gh_fail_%s.marker" % stage.key
        )
        try:
            os.remove(path)
        except OSError:
            pass
        return path

    @staticmethod
    def _arm_failure(path):
        with open(path, "w") as handle:
            handle.write("fail the next request once\n")

    @staticmethod
    def _disarm_failure(path):
        try:
            os.remove(path)
        except OSError:
            pass

    def _same_object_chain(self):
        obj = _cube("BakeChain", calc_uvs=False)
        stage_a = _add_stage(obj, "A")
        bevel = obj.modifiers.new("BakeBevel", "BEVEL")
        bevel.width = 0.1
        obj.modifiers.active = bevel
        stage_b = _add_stage(obj, "B")
        return obj, stage_a, stage_b

    def _three_stage_chain(self):
        obj, stage_a, stage_b = self._same_object_chain()
        bevel = obj.modifiers.new("BakeBevel2", "BEVEL")
        bevel.width = 0.1
        obj.modifiers.active = bevel
        stage_c = _add_stage(obj, "C")
        return obj, stage_a, stage_b, stage_c

    def _bake(self, obj, index):
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        return bpy.ops.stageloom.bake(index=index)

    def _clear(self, obj, index):
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        return bpy.ops.stageloom.clear_bake(index=index)

    def _frame_geometry(self, obj, frame):
        """Evaluate ``obj`` at ``frame`` through the depsgraph, no client pass."""
        bpy.context.scene.frame_set(frame)
        bpy.context.view_layer.update()
        return _evaluated_geometry(obj)

    def _helper_geometry(self, obj, stage):
        return _helper_mesh_geometry(obj, stage.key)


class BakeFreezeTests(_BakeFixture):
    """W2.1: Bake stage freezes its upstream closure; Clear Bake undoes it."""

    def test_01_same_object_bake_freezes_upstream_and_clear_undoes_it(self):
        obj, stage_a, stage_b = self._same_object_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        before = requests_of(self.reports[stage_a.key])
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        self.assertTrue(stage_b.baked, "the baked stage is not marked baked")
        self.assertTrue(stage_b.frozen, "the baked stage is not frozen")
        token = stage_b.bake_token
        self.assertEqual(len(token), 16, "the bake did not mint a token")
        self.assertTrue(stage_a.frozen, "the upstream stage was not frozen")
        self.assertEqual(
            stage_a.frozen_by_bake, token, "the upstream stage carries another token"
        )
        self.assertFalse(stage_a.baked, "an upstream stage is marked baked")
        self.assertEqual(stage_a.state, "frozen")
        self.assertGreater(
            requests_of(self.reports[stage_a.key]),
            before,
            "the upstream stage did not run live during the bake",
        )

        self.assertEqual(self._clear(obj, 1), {"FINISHED"})
        self.assertFalse(stage_b.baked)
        self.assertFalse(stage_b.frozen)
        self.assertFalse(stage_a.frozen, "Clear Bake left the upstream frozen")
        self.assertEqual(stage_b.bake_token, "")
        self.assertEqual(stage_a.frozen_by_bake, "")

    def test_02_a_cross_object_upstream_is_frozen_and_unfrozen(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        holder = _cube("Holder", calc_uvs=False)
        _read_before(holder, "ReadsSource", source)
        holder_stage = _add_stage(holder, "Holder")
        self._start_fake(source_stage)
        self._start_fake(holder_stage)
        self._wait_clients(2)
        self._settle(source_stage, holder_stage)
        self._save()

        self.assertEqual(self._bake(holder, 0), {"FINISHED"})
        token = holder_stage.bake_token
        self.assertTrue(holder_stage.baked)
        self.assertTrue(source_stage.frozen, "the referenced stage was not frozen")
        self.assertEqual(source_stage.frozen_by_bake, token)

        self.assertEqual(self._clear(holder, 0), {"FINISHED"})
        self.assertFalse(source_stage.frozen, "Clear Bake left the source frozen")
        self.assertEqual(source_stage.frozen_by_bake, "")
        self.assertEqual(holder_stage.bake_token, "")

    def test_03_a_downstream_stage_is_triggered_and_frozen(self):
        obj, stage_a, stage_b = self._same_object_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        before = requests_of(self.reports[stage_b.key])
        self._save()

        self.assertEqual(self._bake(obj, 0), {"FINISHED"})
        token = stage_a.bake_token
        self.assertTrue(stage_a.baked)
        self.assertTrue(stage_a.frozen)
        self.assertFalse(stage_b.baked, "the downstream stage was baked")
        self.assertTrue(stage_b.frozen, "the downstream stage stayed live")
        self.assertEqual(
            stage_b.frozen_by_bake, token, "the downstream stage carries another token"
        )
        self.assertGreater(
            requests_of(self.reports[stage_b.key]),
            before,
            "the downstream stage was not asked to see the baked output",
        )

    def test_04_a_pre_frozen_upstream_stays_frozen_and_unmarked(self):
        obj, stage_a, stage_b = self._same_object_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        stage_a.frozen = True
        self.engine.freeze(obj, stage_a)
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        token = stage_b.bake_token
        self.assertTrue(stage_a.frozen, "the user's freeze was lost")
        self.assertEqual(
            stage_a.frozen_by_bake, "", "a pre-frozen stage was marked by the bake"
        )
        self.assertNotEqual(token, "")

        self.assertEqual(self._clear(obj, 1), {"FINISHED"})
        self.assertTrue(stage_a.frozen, "Clear Bake unfroze a pre-frozen stage")
        self.assertEqual(stage_a.frozen_by_bake, "")
        self.assertFalse(stage_b.baked)

    def test_05_a_failed_bake_freezes_nothing_and_reports_the_error(self):
        obj, stage_a, stage_b = self._same_object_chain()
        # The first request settles the stage; the next one lands inside the
        # native bake and fails the solve.
        marker = self._failure_marker(stage_a)
        self._start_fake(stage_a, "--fail-marker", marker)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        self._save()

        # The operator reports the failure as an ERROR; Blender raises it here
        # instead of returning a result, which is exactly the visible failure.
        self._arm_failure(marker)
        try:
            with self.assertRaises(RuntimeError) as caught:
                self._bake(obj, 1)
        finally:
            self._disarm_failure(marker)
        self.assertIn("bake failed", str(caught.exception))
        self.assertFalse(stage_b.baked, "a failed bake left the stage baked")
        self.assertFalse(stage_b.frozen, "a failed bake left the stage frozen")
        self.assertEqual(stage_b.bake_token, "", "a failed bake left a token")
        self.assertFalse(stage_a.frozen, "a failed bake froze an upstream stage")
        self.assertEqual(stage_a.frozen_by_bake, "")
        self.assertGreater(
            ENGINE.stats()["playback_failures"], 0, "the failure was not counted"
        )
        self.assertTrue(
            any(
                line.startswith("bake:") and "fake solve failure" in line
                for line in ENGINE.trace_lines
            ),
            "the failed bake left no visible error: %r" % (list(ENGINE.trace_lines),),
        )

    def test_06_a_rebake_replaces_the_old_upstream_token(self):
        obj, stage_a, stage_b = self._same_object_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        old_token = stage_b.bake_token
        self.assertTrue(stage_a.frozen)
        self.assertEqual(stage_a.frozen_by_bake, old_token)

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        new_token = stage_b.bake_token
        self.assertNotEqual(new_token, old_token, "the rebake kept the old token")
        self.assertTrue(stage_a.frozen, "the rebake did not refreeze the upstream")
        self.assertEqual(stage_a.frozen_by_bake, new_token)

        self.assertEqual(self._clear(obj, 1), {"FINISHED"})
        self.assertFalse(stage_a.frozen)
        self.assertEqual(stage_a.frozen_by_bake, "")

    def test_07_an_unsettled_upstream_aborts_before_the_native_bake(self):
        obj, stage_a, stage_b = self._same_object_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        self._save()

        for state in ("error", "waiting", "unbound"):
            with self.subTest(state=state):
                stage_a.state = state
                with self.assertRaises(RuntimeError) as caught:
                    self._bake(obj, 1)
                self.assertIn("not ready", str(caught.exception))
                self.assertFalse(stage_b.baked)
                self.assertFalse(stage_b.frozen)

        stage_a.state = "ok"
        for state in ("error", "waiting", "unbound"):
            with self.subTest(selected=state):
                stage_b.state = state
                with self.assertRaises(RuntimeError) as caught:
                    self._bake(obj, 1)
                self.assertIn("not ready", str(caught.exception))
                self.assertFalse(stage_b.baked)
        stage_b.state = "ok"

        pending_key = (obj.gh_stack.stack_id, stage_a.key)
        ENGINE.runtime(*pending_key).pending = {"rid": 0.0}
        try:
            with self.assertRaises(RuntimeError) as caught:
                self._bake(obj, 1)
            self.assertIn("request pending", str(caught.exception))
        finally:
            ENGINE.runtime(*pending_key).pending.clear()
        self.assertFalse(stage_b.baked)

        selected_pending = (obj.gh_stack.stack_id, stage_b.key)
        ENGINE.runtime(*selected_pending).pending = {"rid": 0.0}
        try:
            with self.assertRaises(RuntimeError) as caught:
                self._bake(obj, 1)
            self.assertIn("request pending", str(caught.exception))
        finally:
            ENGINE.runtime(*selected_pending).pending.clear()
        self.assertFalse(stage_b.baked)

    def test_08_a_split_stage_drops_the_old_bake_markers(self):
        obj, stage_a, _stage_b = self._same_object_chain()
        stage_a.bake_token = "old-token"
        stage_a.frozen_by_bake = "upstream-token"
        old_key = stage_a.key

        new_key = engine_lifecycle._split_stage(obj, stage_a)

        self.assertNotEqual(new_key, old_key)
        self.assertEqual(stage_a.key, new_key)
        self.assertEqual(stage_a.bake_token, "", "a split kept the old bake token")
        self.assertEqual(
            stage_a.frozen_by_bake, "", "a split kept the old freeze marker"
        )

    def _trace_count(self, text):
        return sum(1 for line in ENGINE.trace_lines if text in line)

    def test_09_baking_the_middle_triggers_and_freezes_its_dependents(self):
        obj, stage_a, stage_b, stage_c = self._three_stage_chain()
        for stage in (stage_a, stage_b, stage_c):
            self._start_fake(stage)
        self._wait_clients(3)
        self._settle(stage_a, stage_b, stage_c)
        self.assertTrue(
            pump(
                seconds=10.0,
                until=lambda: any(param.param_id == SCALE for param in stage_b.params),
            ),
            "the fake never published the middle stage's parameter",
        )
        keyframe_scale(obj, stage_b, [1.0, 2.0, 3.0])
        bpy.context.scene.frame_set(1)
        self._save()
        before_c = requests_of(self.reports[stage_c.key])

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        token = stage_b.bake_token
        self.assertEqual(len(token), 16, "the bake did not mint a token")
        self.assertTrue(stage_b.baked, "the selected stage is not baked")
        self.assertTrue(stage_b.frozen, "the selected stage is not frozen")
        for stage in (stage_a, stage_c):
            self.assertTrue(stage.frozen, "a chain stage was not frozen")
            self.assertEqual(
                stage.frozen_by_bake, token, "a chain stage carries another token"
            )
            self.assertFalse(stage.baked, "a dependent or upstream stage was baked")
        self.assertGreater(
            requests_of(self.reports[stage_c.key]),
            before_c,
            "the downstream dependent was not asked to see the baked output",
        )
        self.assertEqual(
            self._trace_count(
                "bake: triggered dependent %s/%s" % (obj.name, stage_c.key)
            ),
            1,
            "the dependent was not triggered exactly once: %r"
            % (list(ENGINE.trace_lines),),
        )
        # The bake ended at frame 1. C's last live answer during the bake was
        # frame 3 (scale 3); the forced request must carry the baked frame 1
        # (scale 1), not leave C on the bake's last frame.
        self.assertAlmostEqual(
            report_of(self.reports[stage_c.key]).get("received_max", 0.0),
            1.0,
            places=2,
            msg="the dependent did not receive the baked input",
        )
        self.assertAlmostEqual(
            self._helper_geometry(obj, stage_c)[2],
            1.0,
            places=2,
            msg="the frozen dependent does not hold the baked input frame",
        )

        # Frozen stages must not ask again when the playhead moves.
        sends = ENGINE.stats()["sends"]
        frozen_helper = self._helper_geometry(obj, stage_c)
        for frame in (2, 3, 1):
            bpy.context.scene.frame_set(frame)
            engine_triggers._timer()
            self.assertEqual(sends, ENGINE.stats()["sends"], "a scrub sent a request")
            self.assertEqual(
                frozen_helper,
                self._helper_geometry(obj, stage_c),
                "the frozen dependent changed on a scrub",
            )

        self.assertEqual(self._clear(obj, 1), {"FINISHED"})
        self.assertFalse(stage_b.baked)
        self.assertFalse(stage_b.frozen)
        self.assertFalse(stage_a.frozen, "Clear Bake left the upstream frozen")
        self.assertFalse(stage_c.frozen, "Clear Bake left the dependent frozen")
        self.assertEqual(stage_a.frozen_by_bake, "")
        self.assertEqual(stage_c.frozen_by_bake, "")

    def test_10_a_cross_object_dependent_is_triggered_and_frozen(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        holder = _cube("Holder", calc_uvs=False)
        _read_before(holder, "ReadsSource", source, join=True)
        holder_stage = _add_stage(holder, "Holder")
        self._start_fake(source_stage)
        self._start_fake(holder_stage)
        self._wait_clients(2)
        self._settle(source_stage, holder_stage)
        before = requests_of(self.reports[holder_stage.key])
        self._save()

        self.assertEqual(self._bake(source, 0), {"FINISHED"})
        token = source_stage.bake_token
        self.assertTrue(source_stage.baked)
        self.assertTrue(holder_stage.frozen, "the reader stage was not frozen")
        self.assertEqual(holder_stage.frozen_by_bake, token)
        self.assertFalse(holder_stage.baked, "the reader stage was baked")
        self.assertGreater(
            requests_of(self.reports[holder_stage.key]),
            before,
            "the cross-object dependent was not asked again",
        )

        self.assertEqual(self._clear(source, 0), {"FINISHED"})
        self.assertFalse(source_stage.baked)
        self.assertFalse(holder_stage.frozen, "Clear Bake left the reader frozen")
        self.assertEqual(holder_stage.frozen_by_bake, "")

    def test_11_clear_bake_leaves_a_dependents_own_bake_alone(self):
        obj, stage_a, stage_b, stage_c = self._three_stage_chain()
        for stage in (stage_a, stage_b, stage_c):
            self._start_fake(stage)
        self._wait_clients(3)
        self._settle(stage_a, stage_b, stage_c)
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        old_token = stage_b.bake_token
        self.assertEqual(stage_c.frozen_by_bake, old_token)

        # Bake the dependent in turn. It owns its bake now, so the marker from
        # the middle bake must not survive to make Clear Bake unfreeze it.
        self.assertEqual(self._bake(obj, 2), {"FINISHED"})
        self.assertTrue(stage_c.baked, "the dependent did not get its own bake")
        self.assertFalse(stage_c.frozen_by_bake, "its own bake kept the old marker")
        own_token = stage_c.bake_token
        self.assertNotEqual(own_token, old_token)

        # A marker saved by an older flow (or restored by undo) must still not
        # let the other bake's Clear Bake touch this stage.
        stage_c.frozen_by_bake = old_token

        self.assertEqual(self._clear(obj, 1), {"FINISHED"})
        self.assertFalse(stage_b.baked)
        self.assertFalse(stage_b.frozen)
        self.assertFalse(stage_a.frozen, "Clear Bake left the upstream frozen")
        self.assertTrue(stage_c.baked, "Clear Bake deleted another stage's bake")
        self.assertTrue(stage_c.frozen, "Clear Bake unfroze a stage with its own bake")
        self.assertEqual(stage_c.bake_token, own_token)
        self.assertEqual(stage_c.frozen_by_bake, "")
        self.assertEqual(stage_a.frozen_by_bake, "")

    def test_12_a_pre_frozen_dependent_is_asked_once_and_stays_frozen(self):
        obj, stage_a, stage_b, stage_c = self._three_stage_chain()
        for stage in (stage_a, stage_b, stage_c):
            self._start_fake(stage)
        self._wait_clients(3)
        self._settle(stage_a, stage_b, stage_c)
        stage_c.frozen = True
        self.engine.freeze(obj, stage_c)
        before = requests_of(self.reports[stage_c.key])
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        token = stage_b.bake_token
        self.assertTrue(stage_a.frozen)
        self.assertEqual(stage_a.frozen_by_bake, token)
        self.assertTrue(stage_c.frozen, "the user's freeze was lost")
        self.assertEqual(
            stage_c.frozen_by_bake, "", "a pre-frozen stage was marked by the bake"
        )
        self.assertFalse(stage_c.baked)
        self.assertEqual(
            requests_of(self.reports[stage_c.key]),
            before + 1,
            "a pre-frozen dependent was asked more than once",
        )

        self.assertEqual(self._clear(obj, 1), {"FINISHED"})
        self.assertFalse(stage_a.frozen, "Clear Bake left the upstream frozen")
        self.assertTrue(stage_c.frozen, "Clear Bake unfroze a pre-frozen stage")
        self.assertEqual(stage_c.frozen_by_bake, "")

    def test_13_a_failed_dependent_rolls_back_the_bake(self):
        obj, stage_a, stage_b, stage_c = self._three_stage_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        marker = self._failure_marker(stage_c)
        self._start_fake(stage_c, "--fail-marker", marker)
        self._wait_clients(3)
        self._settle(stage_a, stage_b, stage_c)
        stage_c.frozen = True
        self.engine.freeze(obj, stage_c)
        self._save()

        self._arm_failure(marker)
        try:
            with self.assertRaises(RuntimeError) as caught:
                self._bake(obj, 1)
        finally:
            self._disarm_failure(marker)
        self.assertIn("bake failed: dependent", str(caught.exception))
        self.assertIn(stage_c.key, str(caught.exception))
        self.assertIn("frame 1", str(caught.exception))
        self.assertFalse(stage_b.baked, "a failed dependent bake left the target baked")
        self.assertFalse(stage_b.frozen, "a failed dependent bake left the target frozen")
        self.assertEqual(stage_b.bake_token, "", "a failed bake left a token")
        self.assertFalse(stage_a.frozen, "a failed bake left the upstream frozen")
        self.assertEqual(stage_a.frozen_by_bake, "")
        self.assertTrue(stage_c.frozen, "the user's freeze was lost on rollback")
        self.assertEqual(stage_c.frozen_by_bake, "")
        self.assertFalse(stage_c.baked)
        self.assertTrue(
            any(
                line.startswith("bake:") and "fake solve failure" in line
                for line in ENGINE.trace_lines
            ),
            "the failed dependent left no visible error: %r"
            % (list(ENGINE.trace_lines),),
        )

    def test_14_a_one_way_dependent_is_skipped_with_a_warning(self):
        obj, stage_a, stage_b, stage_c = self._three_stage_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._start_fake(stage_c, "--no-stage-out")
        self._wait_clients(3)
        self._settle(stage_a, stage_b)
        self.assertTrue(
            pump(seconds=10.0, until=lambda: not stage_c.has_stage_out),
            "the one-way fake never published its Stage In-only status",
        )
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        token = stage_b.bake_token
        self.assertTrue(stage_b.baked)
        self.assertTrue(stage_a.frozen)
        self.assertEqual(stage_a.frozen_by_bake, token)
        self.assertFalse(stage_c.frozen, "a one-way dependent was frozen")
        self.assertEqual(stage_c.frozen_by_bake, "")
        self.assertFalse(stage_c.baked)
        self.assertTrue(
            any(
                "skipped dependent" in line and "one-way" in line
                for line in ENGINE.trace_lines
            ),
            "the one-way dependent was skipped silently: %r"
            % (list(ENGINE.trace_lines),),
        )

    def test_15_save_reload_preserves_the_bake_and_its_markers(self):
        obj, stage_a, stage_b, stage_c = self._three_stage_chain()
        for stage in (stage_a, stage_b, stage_c):
            self._start_fake(stage)
        self._wait_clients(3)
        self._settle(stage_a, stage_b, stage_c)
        modifier = self.nodes.modifier_of(obj, stage_b)
        self.assertIsNotNone(modifier)
        modifier.bake_target = "PACKED"
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        token = stage_b.bake_token
        keys = (stage_a.key, stage_b.key, stage_c.key)
        self._save()
        blend = os.path.join(self.blend_dir, "bake.blend")
        self._stop_fakes()

        bpy.ops.wm.open_mainfile(filepath=blend)
        obj = bpy.data.objects["BakeChain"]
        stages = [
            next((item for item in obj.gh_stack.stages if item.key == key), None)
            for key in keys
        ]
        self.assertNotIn(None, stages, "a stage is missing after the reload")
        stage_a, stage_b, stage_c = stages
        modifier = self.nodes.modifier_of(obj, stage_b)
        self.assertIsNotNone(modifier, "the reload lost the middle stage modifier")
        self.assertTrue(stage_b.baked, "the reload lost the baked marker")
        self.assertTrue(stage_b.frozen, "the reload lost the target freeze")
        self.assertEqual(stage_b.bake_token, token, "the reload lost the bake token")
        for stage in (stage_a, stage_c):
            self.assertTrue(stage.frozen, "the reload lost a freeze")
            self.assertEqual(
                stage.frozen_by_bake, token, "the reload lost a freeze marker"
            )
            self.assertFalse(stage.baked)
        entry = next(
            (
                item
                for item in modifier.bakes
                if item.node is not None
                and item.node.bl_idname == "GeometryNodeBake"
            ),
            None,
        )
        self.assertIsNotNone(entry, "the reload lost the native bake entry")
        self.assertEqual(
            getattr(entry, "directory", ""),
            "",
            "the packed bake became a disk bake across the reload",
        )

    def test_17_bake_orders_a_consumer_before_its_source_by_dependency(self):
        # The holder is created first; the source is created second and is
        # referenced by a modifier above the holder stage. The bake gate must
        # still step the source before the consumer on every frame.
        holder = _cube("ConsumerFirst", calc_uvs=False)
        source, source_stage = make_stack("SourceSecond", "Source", params=None)
        self.assertLess(
            [obj.name for obj in bpy.data.objects].index(holder.name),
            [obj.name for obj in bpy.data.objects].index(source.name),
            "the consumer was not created before the source object",
        )
        _read_before(holder, "ReadsSource", source)
        holder_stage = _add_stage(holder, "Holder")

        self._start_fake(source_stage)
        self._start_fake(holder_stage)
        self._wait_clients(2)
        self._settle(source_stage, holder_stage)
        self.assertTrue(
            pump(
                seconds=10.0,
                until=lambda: any(param.param_id == SCALE for param in source_stage.params),
            ),
            "the fake never published the source stage's parameter",
        )
        keyframe_scale(source, source_stage, [1.0, 2.0, 3.0])
        bpy.context.scene.frame_set(1)
        modifier = self.nodes.modifier_of(holder, holder_stage)
        self.assertIsNotNone(modifier)
        modifier.bake_target = "PACKED"
        self._save()

        self.assertEqual(self._bake(holder, 0), {"FINISHED"})
        self.assertTrue(holder_stage.baked, "the selected consumer was not baked")
        self.assertTrue(source_stage.frozen, "the cross-object upstream was not frozen")
        self.assertEqual(source_stage.frozen_by_bake, holder_stage.bake_token)
        self._save()

        baked = {
            frame: self._frame_geometry(holder, frame)[2]
            for frame in (1, 2, 3)
        }
        self.assertEqual(
            [round(baked[frame], 3) for frame in (1, 2, 3)],
            [1.0, 2.0, 3.0],
            "the baked consumer did not see the source's current-frame output",
        )

    def test_18_an_unrelated_broken_stage_does_not_roll_back_the_bake(self):
        obj, stage_a, stage_b = self._same_object_chain()
        _unrelated, unrelated_stage = make_stack("Unrelated", "Unrelated", params=None)
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        self._save()

        self.assertEqual(self._bake(obj, 1), {"FINISHED"})
        self.assertTrue(stage_b.baked, "the completed bake was not kept baked")
        self.assertTrue(stage_b.frozen, "the completed bake was not frozen")
        self.assertTrue(stage_a.frozen, "the upstream stage was not frozen")
        self.assertEqual(stage_a.frozen_by_bake, stage_b.bake_token)
        self.assertFalse(unrelated_stage.baked)
        self.assertFalse(
            unrelated_stage.frozen,
            "the unrelated broken stage was frozen by this bake",
        )
        self.assertEqual(
            ENGINE.bake_scope_failures,
            0,
            "an unrelated stage failure was counted against the bake closure",
        )
        self.assertGreater(
            ENGINE.stats()["playback_failures"],
            0,
            "the unrelated stage failure was not diagnosed",
        )
        self.assertTrue(
            any(
                line.startswith("bake:")
                and unrelated_stage.key in line
                and "no Grasshopper document answered this stage" in line
                for line in ENGINE.trace_lines
            ),
            "the unrelated failure left no diagnostic trace: %r"
            % (list(ENGINE.trace_lines),),
        )

    def test_19_a_closure_failure_still_rolls_back_the_bake(self):
        obj, stage_a, stage_b = self._same_object_chain()
        _unrelated, _unrelated_stage = make_stack("Unrelated", "Unrelated", params=None)
        # The upstream closure stage fails on the request inside the native
        # bake; the unrelated unbound stage must not mask that failure.
        marker = self._failure_marker(stage_a)
        self._start_fake(stage_a, "--fail-marker", marker)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        self._save()

        self._arm_failure(marker)
        try:
            with self.assertRaises(RuntimeError) as caught:
                self._bake(obj, 1)
        finally:
            self._disarm_failure(marker)
        self.assertIn("bake failed", str(caught.exception))
        self.assertFalse(stage_b.baked, "a closure failure left the stage baked")
        self.assertFalse(stage_b.frozen, "a closure failure left the stage frozen")
        self.assertEqual(stage_b.bake_token, "")
        self.assertFalse(stage_a.frozen, "a closure failure froze an upstream stage")
        self.assertGreater(
            ENGINE.bake_scope_failures,
            0,
            "the closure stage failure was not counted against the bake",
        )

    def test_16_clear_bake_leaves_manual_and_unrelated_freezes_alone(self):
        obj, stage_a, stage_b = self._same_object_chain()
        self._start_fake(stage_a)
        self._start_fake(stage_b)
        self._wait_clients(2)
        self._settle(stage_a, stage_b)
        stage_a.frozen = True
        self.engine.freeze(obj, stage_a)
        stage_b.frozen = True
        stage_b.frozen_by_bake = "another-bake"
        self.engine.freeze(obj, stage_b)
        self._save()

        self.assertEqual(self._clear(obj, 0), {"FINISHED"})
        self.assertTrue(stage_a.frozen, "Clear Bake unfroze a manual freeze")
        self.assertEqual(stage_a.frozen_by_bake, "")
        self.assertTrue(stage_b.frozen, "Clear Bake unfroze another bake's stage")
        self.assertEqual(
            stage_b.frozen_by_bake,
            "another-bake",
            "Clear Bake cleared an unrelated token",
        )


class OfflineBakeAcceptanceTests(_BakeFixture):
    """W2.3: the baked chain renders offline and survives save/reload.

    The selected stage has both kinds of upstream: A is earlier on the same
    object, C is another object read through Object Info. B's own parameter is
    keyframed 1/2/3, so the bake covers its range; A and C stay at one value.
    That is the honest static-upstream shape: the baked stage has per-frame
    data, the frozen upstream objects do not animate.
    """

    def _stage(self, obj, key):
        stage = next((item for item in obj.gh_stack.stages if item.key == key), None)
        self.assertIsNotNone(stage, "stage %s is missing after the reload" % key)
        return stage

    def _native_entry(self, modifier):
        return next(
            (
                item
                for item in modifier.bakes
                if item.node is not None
                and item.node.bl_idname == "GeometryNodeBake"
            ),
            None,
        )

    def test_01_offline_chain_bake_survives_save_reload_and_clear(self):
        source, source_stage = make_stack("Source", "Source", params=None)
        holder = _cube("Holder", calc_uvs=False)
        holder_stage_a = _add_stage(holder, "A")
        bevel = holder.modifiers.new("BakeBevel", "BEVEL")
        bevel.width = 0.1
        holder.modifiers.active = bevel
        _read_before(holder, "ReadsSource", source, join=True)
        selected = _add_stage(holder, "B")

        self.assertEqual(
            [
                (owner.name, stage.key)
                for owner, stage in stage_dependencies(holder, selected)
            ],
            [(holder.name, holder_stage_a.key), (source.name, source_stage.key)],
            "the chain lacks its same-object or cross-object upstream stage",
        )

        for stage in (source_stage, holder_stage_a, selected):
            self._start_fake(stage)
        self._wait_clients(3)
        self._settle(source_stage, holder_stage_a, selected)
        self.assertTrue(
            pump(
                seconds=10.0,
                until=lambda: any(
                    param.param_id == SCALE for param in selected.params
                ),
            ),
            "the fake never published the selected stage's parameter",
        )

        scene = bpy.context.scene
        scene.frame_set(1)
        keyframe_scale(holder, selected, [1.0, 2.0, 3.0])
        scene.frame_set(1)

        upstream_before = {
            "A": self._helper_geometry(holder, holder_stage_a),
            "C": self._helper_geometry(source, source_stage),
        }
        for name, geometry in upstream_before.items():
            self.assertGreater(geometry[0], 0, "the %s helper is empty" % name)
            self.assertAlmostEqual(
                geometry[2], 1.0, places=3, msg="the %s helper has the wrong scale" % name
            )

        modifier = self.nodes.modifier_of(holder, selected)
        self.assertIsNotNone(modifier)
        group = bpy.data.node_groups[self.nodes.group_name(selected.key)]
        self.assertTrue(
            any(node.bl_idname == "GeometryNodeBake" for node in group.nodes),
            "the selected stage has no native Bake node",
        )
        modifier.bake_target = "PACKED"
        self.assertEqual(modifier.bake_target, "PACKED")
        self._save()
        blend = os.path.join(self.blend_dir, "bake.blend")

        self.assertEqual(self._bake(holder, 1), {"FINISHED"})
        self.assertTrue(selected.baked, "the selected stage is not baked")
        self.assertTrue(selected.frozen, "the selected stage is not frozen")
        token = selected.bake_token
        self.assertEqual(len(token), 16, "the bake did not mint a token")
        for stage in (holder_stage_a, source_stage):
            self.assertTrue(stage.frozen, "an upstream stage was not frozen")
            self.assertEqual(
                stage.frozen_by_bake, token, "an upstream stage carries another token"
            )
            self.assertFalse(stage.baked, "an upstream stage is marked baked")

        # Save again: the packed native bake and the freeze bookkeeping are only
        # durable once the file is written after the bake.
        self._save()
        self.assertTrue(os.path.exists(blend))

        sends = ENGINE.stats()["sends"]
        self._stop_fakes()
        baked = {}
        for frame in (1, 2, 3):
            baked[frame] = self._frame_geometry(holder, frame)
            engine_triggers._timer()  # the offline engine pass must not ask anyone
            self.assertEqual(
                ENGINE.stats()["sends"], sends, "evaluation sent a request"
            )
        self.assertEqual(
            len({geometry[1] for geometry in baked.values()}),
            3,
            "the baked stage did not hold per-frame output: %r" % (baked,),
        )
        self.assertEqual(
            [round(baked[frame][2], 3) for frame in (1, 2, 3)],
            [1.0, 2.0, 3.0],
            "the baked stage did not cover its keyed range",
        )

        for frame in (1, 2, 3):
            self.assertEqual(
                self._frame_geometry(holder, frame),
                baked[frame],
                "the baked stage changed on a second evaluation",
            )
            # The upstream objects are static: no per-frame assertion here.
            self.assertEqual(
                self._helper_geometry(holder, holder_stage_a),
                upstream_before["A"],
                "the frozen same-object upstream changed",
            )
            self.assertEqual(
                self._helper_geometry(source, source_stage),
                upstream_before["C"],
                "the frozen cross-object upstream changed",
            )
            self.assertEqual(ENGINE.stats()["sends"], sends)

        keys = (source_stage.key, holder_stage_a.key, selected.key)
        bpy.ops.wm.open_mainfile(filepath=blend)

        holder = bpy.data.objects["Holder"]
        source = bpy.data.objects["Source"]
        source_stage = self._stage(source, keys[0])
        holder_stage_a = self._stage(holder, keys[1])
        selected = self._stage(holder, keys[2])
        self.assertTrue(selected.baked, "the reload lost the baked marker")
        self.assertTrue(selected.frozen, "the reload lost the selected freeze")
        self.assertEqual(selected.bake_token, token, "the reload lost the bake token")
        for stage in (holder_stage_a, source_stage):
            self.assertTrue(stage.frozen, "the reload lost an upstream freeze")
            self.assertEqual(
                stage.frozen_by_bake, token, "the reload lost an upstream marker"
            )
            self.assertFalse(stage.baked)
        self.assertFalse(
            self.bridge.state["connected"], "a client survived the offline check"
        )

        modifier = self.nodes.modifier_of(holder, selected)
        self.assertIsNotNone(modifier)
        self.assertEqual(
            modifier.bake_target,
            "PACKED",
            "the reloaded modifier lost its packed bake target",
        )
        entry = self._native_entry(modifier)
        self.assertIsNotNone(entry, "the native bake entry is missing after the reload")
        self.assertEqual(
            getattr(entry, "directory", ""),
            "",
            "the bake is a disk bake, not the packed bake the test asked for",
        )

        sends = ENGINE.stats()["sends"]
        for frame in (1, 2, 3):
            self.assertEqual(
                self._frame_geometry(holder, frame),
                baked[frame],
                "the packed bake did not survive save/reload at frame %d" % frame,
            )
            engine_triggers._timer()
            self.assertEqual(
                self._helper_geometry(holder, holder_stage_a),
                upstream_before["A"],
                "the reloaded same-object upstream changed",
            )
            self.assertEqual(
                self._helper_geometry(source, source_stage),
                upstream_before["C"],
                "the reloaded cross-object upstream changed",
            )
            self.assertEqual(
                ENGINE.stats()["sends"], sends, "a reloaded evaluation sent a request"
            )

        self.assertEqual(self._clear(holder, 1), {"FINISHED"})
        self.assertFalse(selected.baked, "Clear Bake left the stage baked")
        self.assertFalse(selected.frozen, "Clear Bake left the stage frozen")
        self.assertFalse(
            holder_stage_a.frozen, "Clear Bake left the same-object upstream frozen"
        )
        self.assertFalse(
            source_stage.frozen, "Clear Bake left the cross-object upstream frozen"
        )
        self.assertEqual(selected.bake_token, "")
        self.assertEqual(selected.frozen_by_bake, "")
        for stage in (holder_stage_a, source_stage):
            self.assertEqual(stage.frozen_by_bake, "", "a freeze marker survived Clear Bake")

        sends = ENGINE.stats()["sends"]
        self._start_fake(source_stage)
        self._start_fake(holder_stage_a)
        self._start_fake(selected)
        self._wait_clients(3)
        self._settle(source_stage, holder_stage_a, selected)
        self.assertGreater(
            ENGINE.stats()["sends"],
            sends,
            "the live chain did not request again after Clear Bake",
        )
        for key in keys:
            self.assertGreater(
                requests_of(self.reports[key]),
                0,
                "stage %s never asked Grasshopper again" % key,
            )
