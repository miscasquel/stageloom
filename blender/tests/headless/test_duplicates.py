"""Layer B: a stage name is its key; duplicate names are strict conflicts."""

import os
import shutil
import tempfile
import unittest

import bpy

from harness import add_triangle, isolate_data_root
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import apply as engine_apply
from stageloom.blender.engine import lifecycle as engine_lifecycle
from stageloom.blender.engine import messages as engine_messages
from stageloom.blender.engine import request as engine_request
from stageloom.blender.engine import triggers as engine_triggers
from stageloom.blender import helpers
from stageloom.blender import nodes

PARAMS = [
    {
        "id": "00000000-0000-4000-8000-0000000000aa",
        "label": "Scale",
        "type": "float",
        "default": 1.0,
        "min": 0.1,
        "max": 10.0,
        "step": 0.1,
    },
    {
        "id": "00000000-0000-4000-8000-0000000000bb",
        "label": "Driven",
        "type": "float",
        "default": 0.0,
        "min": 0.0,
        "max": 1.0,
        "step": 0.01,
    },
]


def enable(case):
    """A clean scene with the add-on enabled and no socket connection."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.preferences.addon_enable(module="stageloom")
    from stageloom.blender import bridge, engine, props
    from stageloom.blender import stack as stack_mod

    # A class owns one root for all its tests; a per-test setUp returns to the
    # default root after each test method.
    root = isolate_data_root("stageloom-duplicates-")
    if isinstance(case, type):
        case.enterClassContext(root)
    else:
        case.enterContext(root)
    # Direct passes only; no socket, no timer.
    bridge.state.update(connected=False, clients=0, listening=False)
    ENGINE.dirty.clear()
    return engine, helpers, nodes, props, stack_mod, bridge


def make_stack(name, label, params=PARAMS):
    bpy.ops.mesh.primitive_cube_add(size=2.0)
    obj = bpy.context.object
    obj.name = name
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.stageloom.add_stage(label=label)
    stage = obj.gh_stack.stages[-1]
    if params:
        from stageloom.blender import props as props_mod

        props_mod.apply_schema(obj, stage, params)
    return obj, stage


def duplicate_object(obj, name):
    copy = obj.copy()
    bpy.context.scene.collection.objects.link(copy)
    copy.name = name
    return copy


def _group_objects(group):
    """The Object Info datablocks a stage group reads."""
    if group is None:
        return set()
    return {
        node.inputs["Object"].default_value.name
        for node in group.nodes
        if node.bl_idname == "GeometryNodeObjectInfo"
        and node.inputs["Object"].default_value is not None
    }


class DuplicateStageTests(unittest.TestCase):
    """A duplicated object keeps the name and conflicts until resolved."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)
        self.obj, self.stage = make_stack("Original", "Original")
        self.original_key = self.stage.key
        self.dup = duplicate_object(self.obj, "Original.001")
        self.dup_stage = self.dup.gh_stack.stages[0]
        engine_lifecycle._rebuild_index()

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_the_copy_keeps_the_name_and_both_conflict(self):
        self.assertEqual(self.dup_stage.name, self.original_key)
        self.assertEqual(self.dup_stage.key, self.original_key)
        for obj, stage in ((self.obj, self.stage), (self.dup, self.dup_stage)):
            self.assertEqual(stage.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn(self.original_key, stage.error)
            self.assertIn("Original", stage.error)
            self.assertIn("Original.001", stage.error)
            self.assertIsNone(ENGINE.stage_owners.get(self.original_key))
            self.assertIn(self.original_key, ENGINE.stage_conflicts)
        self.assertEqual(list(engine_lifecycle._stage_views(self.original_key)), [])

        sends = ENGINE.stats()["sends"]
        applies = ENGINE.stats()["applies"]
        ENGINE.dirty.clear()
        engine_lifecycle._process_object(self.obj)
        engine_lifecycle._process_object(self.dup)
        engine_messages._handle_response(
            {
                "type": "response",
                "stage": self.original_key,
                "rid": "sha256:" + "0" * 64,
                "status": "ok",
                "out_hash": "sha256:" + "1" * 64,
            },
            {},
        )
        self.assertEqual(ENGINE.stats()["sends"], sends)
        self.assertEqual(ENGINE.stats()["applies"], applies)

    def test_02_removing_the_copy_leaves_the_survivor_clean(self):
        bpy.data.objects.remove(self.dup, do_unlink=True)
        engine_lifecycle._rebuild_index()
        self.assertEqual(self.stage.state, self.stack_mod.STATE_IDLE)
        self.assertEqual(self.stage.error, "")
        self.assertNotIn(self.original_key, ENGINE.stage_conflicts)
        self.assertIs(ENGINE.stage_owners[self.original_key], self.obj)

    def test_03_a_script_copy_is_not_silently_split(self):
        copy = self.obj.copy()
        bpy.context.scene.collection.objects.link(copy)
        copy.name = "Scripted Copy"
        engine_lifecycle._rebuild_index()
        copy_stage = copy.gh_stack.stages[0]
        self.assertEqual(copy_stage.name, self.original_key)
        self.assertEqual(copy_stage.key, self.original_key)
        self.assertEqual(copy_stage.state, self.stack_mod.STATE_CONFLICT)

    def test_04_undo_restoring_a_shared_name_is_a_conflict(self):
        # Resolve the copy, then undo restoring the shared name.
        bpy.context.view_layer.objects.active = self.dup
        self.dup.select_set(True)
        self.assertEqual(
            bpy.ops.stageloom.resolve_duplicate_key(index=0), {"FINISHED"}
        )
        new_key = self.dup_stage.key
        self.assertNotEqual(new_key, self.original_key)

        self.dup_stage.name = self.original_key
        engine_triggers._after_history_step()

        self.assertEqual(self.stage.key, self.original_key)
        self.assertEqual(self.dup_stage.name, self.original_key)
        for item in (self.stage, self.dup_stage):
            self.assertEqual(item.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn(self.original_key, item.error)
        self.assertIn(self.original_key, ENGINE.stage_conflicts)
        self.assertNotIn(self.original_key, ENGINE.stage_owners)


class ResolveDuplicateKeyTests(unittest.TestCase):
    """Resolution gives one claimant the next default name and keeps the other."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)
        self.chair, self.chair_stage = make_stack("Chair", "Chair")
        self.old_key = self.chair_stage.key
        self.old_scale = self.stack_mod.param_prop_name(
            self.old_key, PARAMS[0]["id"]
        )
        self.chair[self.old_scale] = 2.5
        self.plumbing = self._populate(self.chair, self.old_key)
        self.group = self.nodes.ensure_group(
            self.chair, self.old_key, nested_rows={0: [(1, None)]}
        )
        self.group_objects = _group_objects(self.group)
        self.copy = duplicate_object(self.chair, "AChair")
        self.copy_stage = self.copy.gh_stack.stages[0]
        engine_triggers._on_load()
        self.chair_stage.frozen = True
        engine_lifecycle.freeze(self.chair, self.chair_stage)

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def _populate(self, obj, key):
        h = self.helpers
        base = h.ensure_helpers(obj, key)
        add_triangle(base["mesh"].data)
        spline = base["curves"].data.splines.new("POLY")
        spline.points.add(1)
        base["points"].data.resize(2)
        base["points"].data.points.update()
        _coll0, parts0 = h.ensure_definition_parts(obj, key, 0, 2)
        _coll1, parts1 = h.ensure_definition_parts(obj, key, 1, 1)
        for part in parts0 + parts1:
            add_triangle(part["mesh"].data)
        instance = h.ensure_instance_cloud(obj, key, 0)
        instance.data.resize(2)
        nested = h.ensure_nested_cloud(obj, key, 0)
        nested.data.resize(1)
        return {
            "base": base,
            "parts0": parts0,
            "parts1": parts1,
            "instance": instance,
            "nested": nested,
        }

    def _assert_plumbing_intact(self, old_key):
        base = self.plumbing["base"]
        for kind in self.helpers.KINDS:
            self.assertIs(
                self.helpers.helper_for(self.chair, old_key, kind),
                base[kind],
                "survivor %s helper was deleted or recreated" % kind,
            )
        self.assertEqual(len(base["mesh"].data.vertices), 3)
        self.assertEqual(len(base["curves"].data.splines), 1)
        self.assertEqual(len(base["points"].data.points), 2)
        self.assertEqual(
            set(self.helpers.definition_collections(self.chair, old_key)), {0, 1}
        )
        self.assertEqual(
            self.helpers.definition_parts_count(self.chair, old_key, 0), 2
        )
        self.assertEqual(
            self.helpers.definition_parts_count(self.chair, old_key, 1), 1
        )
        for part in self.plumbing["parts0"] + self.plumbing["parts1"]:
            mesh_obj = part["mesh"]
            self.assertIs(bpy.data.objects.get(mesh_obj.name), mesh_obj)
            self.assertEqual(len(mesh_obj.data.vertices), 3)
        self.assertIs(
            self.helpers.instance_clouds(self.chair, old_key).get(0),
            self.plumbing["instance"],
        )
        self.assertEqual(len(self.plumbing["instance"].data.points), 2)
        self.assertIs(
            self.helpers.nested_clouds(self.chair, old_key).get(0),
            self.plumbing["nested"],
        )
        self.assertEqual(len(self.plumbing["nested"].data.points), 1)
        group = bpy.data.node_groups.get(self.nodes.group_name(old_key))
        self.assertIs(group, self.group)
        self.assertEqual(_group_objects(group), self.group_objects)
        self.assertIs(
            self.nodes.modifier_of(self.chair, self.chair_stage).node_group, group
        )

    def test_01_resolving_one_claimant_keeps_the_frozen_survivors_output(self):
        old_key = self.old_key
        base_names = {
            self.helpers.helper_name(self.chair, old_key, kind)
            for kind in self.helpers.KINDS
        }
        self.assertTrue(base_names <= self.group_objects)
        self.assertIn(self.plumbing["instance"].name, self.group_objects)
        self.assertIn(self.plumbing["nested"].name, self.group_objects)
        self._assert_plumbing_intact(old_key)

        bpy.context.view_layer.objects.active = self.copy
        self.copy.select_set(True)
        result = bpy.ops.stageloom.resolve_duplicate_key(index=0)

        self.assertEqual(result, {"FINISHED"})
        new_key = self.copy_stage.key
        self.assertEqual(self.copy_stage.name, new_key)
        self.assertEqual(new_key, "stage.000")
        self.assertNotEqual(new_key, old_key)
        self.assertEqual(self.chair_stage.key, old_key)
        self.assertNotIn(old_key, ENGINE.stage_conflicts)
        self.assertNotIn(new_key, ENGINE.stage_conflicts)
        self.assertIs(ENGINE.stage_owners[old_key], self.chair)
        self.assertIs(ENGINE.stage_owners[new_key], self.copy)
        self.assertEqual(ENGINE.stage_claims[old_key], 1)
        self.assertTrue(self.chair_stage.frozen, "resolution unfroze the survivor")
        self.assertEqual(self.chair_stage.state, self.stack_mod.STATE_FROZEN)
        self._assert_plumbing_intact(old_key)

        new_scale = self.stack_mod.param_prop_name(new_key, PARAMS[0]["id"])
        self.assertIn(self.old_scale, self.chair)
        self.assertAlmostEqual(float(self.chair[self.old_scale]), 2.5, places=5)
        self.assertNotIn(self.old_scale, self.copy)
        self.assertIn(new_scale, self.copy)
        self.assertAlmostEqual(float(self.copy[new_scale]), 2.5, places=5)
        self.assertEqual(self.copy_stage.params[0].stage_key, new_key)
        self.assertEqual(self.chair_stage.params[0].stage_key, old_key)

        # A frozen survivor keeps its displayed output untouched and needs no
        # request or repaired replacement after a pass.
        sends = ENGINE.stats()["sends"]
        engine_lifecycle._process_object(self.chair)
        self.assertEqual(ENGINE.stats()["sends"], sends)
        self.assertTrue(self.chair_stage.frozen)
        self.assertEqual(self.chair_stage.state, self.stack_mod.STATE_FROZEN)
        self.assertFalse(ENGINE.is_pending(self.chair.gh_stack.stack_id, old_key))
        self._assert_plumbing_intact(old_key)

        # The resolved stage repairs onto its own new-key group and helpers.
        engine_lifecycle._process_object(self.copy)
        modifier = self.nodes.modifier_of(self.copy, self.copy_stage)
        self.assertIsNotNone(modifier)
        self.assertIsNotNone(modifier.node_group)
        self.assertEqual(modifier.node_group.name, self.nodes.group_name(new_key))
        self.assertIsNot(modifier.node_group, self.group)
        for kind in self.helpers.KINDS:
            fresh = self.helpers.helper_for(self.copy, new_key, kind)
            self.assertIsNotNone(fresh, "new-key %s helper missing" % kind)
            self.assertIsNot(fresh, self.plumbing["base"][kind])
        self.assertNotIn(
            self.copy_stage.state,
            (self.stack_mod.STATE_ERROR, self.stack_mod.STATE_CONFLICT),
        )
        self._assert_plumbing_intact(old_key)

    def test_02_saved_conflict_error_clears_when_the_duplicate_is_deleted(self):
        bpy.data.objects.remove(self.copy, do_unlink=True)
        engine_triggers._on_load()
        self.assertEqual(self.chair_stage.key, self.old_key)
        self.assertEqual(self.chair_stage.error, "")
        self.assertNotIn(
            self.chair_stage.state,
            (self.stack_mod.STATE_ERROR, self.stack_mod.STATE_CONFLICT),
        )
        self.assertNotIn(self.old_key, ENGINE.stage_conflicts)

    def test_03_conflicted_keys_never_reach_process_or_response(self):
        def unexpected(*args, **kwargs):
            raise AssertionError("a conflicted key reached the send/apply path")

        real_process = engine_request._process_stage
        real_views = engine_lifecycle._stage_views
        real_apply = engine_apply._apply
        engine_request._process_stage = unexpected
        engine_lifecycle._stage_views = unexpected
        engine_apply._apply = unexpected
        try:
            engine_lifecycle._process_object(self.chair)
            engine_lifecycle._process_object(self.copy)
            engine_messages._handle_response(
                {
                    "type": "response",
                    "stage": self.old_key,
                    "rid": "sha256:" + "0" * 64,
                    "status": "ok",
                    "out_hash": "sha256:" + "1" * 64,
                },
                {},
            )
        finally:
            engine_request._process_stage = real_process
            engine_lifecycle._stage_views = real_views
            engine_apply._apply = real_apply


class SameObjectConflictTests(unittest.TestCase):
    """Two stage records on one object cannot share one name."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)
        self.obj, self.stage_a = make_stack("Stacked", "A")
        bpy.context.view_layer.objects.active = self.obj
        self.obj.select_set(True)
        bpy.ops.stageloom.add_stage(label="B")
        self.stage_b = self.obj.gh_stack.stages[-1]
        self.key = self.stage_a.key
        self.stage_b.name = self.key
        engine_lifecycle._reindex_object(self.obj)

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_same_object_claims_are_a_conflict(self):
        for stage in (self.stage_a, self.stage_b):
            self.assertEqual(stage.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn(self.key, stage.error)
            self.assertIn("2 stages", stage.error)
            self.assertIn(stage.key, ENGINE.stage_conflicts)
        self.assertEqual(list(engine_lifecycle._stage_views(self.key)), [])

        sends = ENGINE.stats()["sends"]
        ENGINE.dirty.clear()
        engine_lifecycle._process_object(self.obj)
        self.assertEqual(ENGINE.stats()["sends"], sends)

    def test_02_resolving_one_stage_leaves_the_other_on_the_old_name(self):
        bpy.context.view_layer.objects.active = self.obj
        self.obj.select_set(True)
        self.assertEqual(
            bpy.ops.stageloom.resolve_duplicate_key(index=0), {"FINISHED"}
        )
        new_key = self.stage_a.key
        self.assertNotEqual(new_key, self.key)
        self.assertEqual(self.stage_a.name, new_key)
        self.assertEqual(self.stage_b.name, self.key)
        self.assertEqual(self.stage_b.key, self.key)
        self.assertIs(ENGINE.stage_owners[self.key], self.obj)
        self.assertIs(ENGINE.stage_owners[new_key], self.obj)
        self.assertNotIn(self.key, ENGINE.stage_conflicts)
        self.assertNotIn(new_key, ENGINE.stage_conflicts)
        self.assertEqual(self.stage_a.error, "")
        self.assertEqual(self.stage_b.error, "")

    def test_03_same_object_resolution_keeps_the_survivors_plumbing_and_params(self):
        # Make both records actually share the namespace, like a duplicated
        # stack saved before a pass.
        self.stage_b.key = self.key
        engine_lifecycle._rebuild_index()
        mesh_helper = self.helpers.helper_for(self.obj, self.key, "mesh")
        add_triangle(mesh_helper.data)
        _collection, parts = self.helpers.ensure_definition_parts(
            self.obj, self.key, 0, 2
        )
        for part in parts:
            add_triangle(part["mesh"].data)
        instance = self.helpers.ensure_instance_cloud(self.obj, self.key, 0)
        instance.data.resize(1)
        nested = self.helpers.ensure_nested_cloud(self.obj, self.key, 0)
        nested.data.resize(1)
        group = self.nodes.ensure_group(self.obj, self.key)
        old_scale = self.stack_mod.param_prop_name(self.key, PARAMS[0]["id"])
        self.obj[old_scale] = 3.0

        bpy.context.view_layer.objects.active = self.obj
        self.obj.select_set(True)
        self.assertEqual(
            bpy.ops.stageloom.resolve_duplicate_key(index=0), {"FINISHED"}
        )
        new_key = self.stage_a.key
        new_scale = self.stack_mod.param_prop_name(new_key, PARAMS[0]["id"])

        self.assertEqual(self.stage_b.key, self.key)
        self.assertIs(
            self.helpers.helper_for(self.obj, self.key, "mesh"), mesh_helper
        )
        self.assertEqual(len(mesh_helper.data.vertices), 3)
        self.assertEqual(len(parts[0]["mesh"].data.vertices), 3)
        self.assertIs(self.helpers.instance_clouds(self.obj, self.key)[0], instance)
        self.assertIs(self.helpers.nested_clouds(self.obj, self.key)[0], nested)
        self.assertIs(bpy.data.node_groups.get(self.nodes.group_name(self.key)), group)
        self.assertIn(mesh_helper.name, _group_objects(group))
        # The survivor still owns the old parameter namespace; the resolved
        # stage copied its value to the fresh name instead of moving it away.
        self.assertIn(old_scale, self.obj)
        self.assertAlmostEqual(float(self.obj[old_scale]), 3.0, places=5)
        self.assertIn(new_scale, self.obj)
        self.assertAlmostEqual(float(self.obj[new_scale]), 3.0, places=5)
        self.assertEqual(self.stage_a.params[0].stage_key, new_key)
        self.assertIsNone(self.helpers.helper_for(self.obj, new_key, "mesh"))

    def test_04_removing_one_same_object_claimant_keeps_the_shared_namespace(self):
        self.stage_b.key = self.key
        engine_lifecycle._rebuild_index()
        mesh_helper = self.helpers.helper_for(self.obj, self.key, "mesh")
        add_triangle(mesh_helper.data)
        _collection, parts = self.helpers.ensure_definition_parts(
            self.obj, self.key, 0, 1
        )
        add_triangle(parts[0]["mesh"].data)
        instance = self.helpers.ensure_instance_cloud(self.obj, self.key, 0)
        instance.data.resize(1)
        group = self.nodes.ensure_group(self.obj, self.key)
        old_scale = self.stack_mod.param_prop_name(self.key, PARAMS[0]["id"])
        self.obj[old_scale] = 3.0
        modifier = self.nodes.modifier_of(self.obj, self.stage_a)
        self.assertIsNotNone(modifier)
        self.obj.modifiers.remove(modifier)

        removed = engine_lifecycle._drop_removed_stages(self.obj, self.obj.gh_stack)

        self.assertTrue(removed)
        self.assertEqual([stage.key for stage in self.obj.gh_stack.stages], [self.key])
        self.assertEqual(self.obj.gh_stack.stages[0].name, self.key)
        self.assertNotIn(self.key, ENGINE.stage_conflicts)
        self.assertIs(ENGINE.stage_owners[self.key], self.obj)
        self.assertIs(
            self.helpers.helper_for(self.obj, self.key, "mesh"), mesh_helper
        )
        self.assertEqual(len(mesh_helper.data.vertices), 3)
        self.assertEqual(len(parts[0]["mesh"].data.vertices), 3)
        self.assertIs(self.helpers.instance_clouds(self.obj, self.key)[0], instance)
        self.assertIs(bpy.data.node_groups.get(self.nodes.group_name(self.key)), group)
        self.assertIn(mesh_helper.name, _group_objects(group))
        self.assertIn(old_scale, self.obj)
        self.assertAlmostEqual(float(self.obj[old_scale]), 3.0, places=5)


class RenameCollisionTests(unittest.TestCase):
    """Renaming to an occupied name conflicts without stealing its data."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)
        self.obj, self.stage_a = make_stack("RenameConflict", "A")
        bpy.context.view_layer.objects.active = self.obj
        self.obj.select_set(True)
        bpy.ops.stageloom.add_stage(label="B")
        self.stage_b = self.obj.gh_stack.stages[-1]
        self.a_value = self.stack_mod.param_prop_name(self.stage_a.key, PARAMS[0]["id"])
        self.b_value = self.stack_mod.param_prop_name(self.stage_b.key, PARAMS[0]["id"])
        self.obj[self.a_value] = 1.5
        self.obj[self.b_value] = 7.5

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_rename_to_occupied_name_conflicts_and_keeps_both_values(self):
        self.stage_a.name = "B"
        engine_lifecycle._rebuild_index()

        self.assertEqual(self.stage_a.name, "B")
        self.assertEqual(self.stage_a.key, "A", "conflicted storage moved onto B's key")
        self.assertEqual(self.stage_b.name, "B")
        self.assertEqual(self.stage_b.key, "B")
        for stage in (self.stage_a, self.stage_b):
            self.assertEqual(stage.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn("'B'", stage.error)
            self.assertIn(stage.key, ENGINE.stage_conflicts)
        self.assertEqual(float(self.obj[self.a_value]), 1.5)
        self.assertEqual(float(self.obj[self.b_value]), 7.5)

    def test_02_renaming_to_a_free_name_resolves_and_migrates_data(self):
        self.stage_a.name = "B"
        engine_lifecycle._rebuild_index()
        self.stage_a.name = "C"
        engine_lifecycle._rebuild_index()

        self.assertEqual(self.stage_a.key, "C")
        self.assertEqual(self.stage_b.key, "B")
        self.assertNotIn("A", ENGINE.stage_conflicts)
        self.assertNotIn("B", ENGINE.stage_conflicts)
        self.assertNotIn("C", ENGINE.stage_conflicts)
        self.assertEqual(self.stage_a.state, self.stack_mod.STATE_IDLE)
        self.assertEqual(self.stage_b.state, self.stack_mod.STATE_IDLE)
        new_value = self.stack_mod.param_prop_name("C", PARAMS[0]["id"])
        self.assertNotIn(self.a_value, self.obj)
        self.assertIn(new_value, self.obj)
        self.assertEqual(float(self.obj[new_value]), 1.5)
        self.assertEqual(float(self.obj[self.b_value]), 7.5)

    def test_04_adding_a_duplicate_name_creates_its_own_modifier_and_conflicts(self):
        bpy.context.view_layer.objects.active = self.obj
        self.obj.select_set(True)
        bpy.ops.stageloom.add_stage(label="B")
        engine_lifecycle._rebuild_index()
        stages = list(self.obj.gh_stack.stages)
        self.assertEqual([stage.name for stage in stages], ["A", "B", "B"])
        self.assertEqual(len(self.obj.modifiers), 3)
        for stage in (self.stage_b, stages[-1]):
            self.assertEqual(stage.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn("'B'", stage.error)
        self.assertEqual(self.stage_a.state, self.stack_mod.STATE_IDLE)

    def test_03_swap_rename_cycle_keeps_both_datasets(self):
        self.stage_a.name = "B"
        self.stage_b.name = "A"
        engine_lifecycle._rebuild_index()

        self.assertEqual((self.stage_a.name, self.stage_a.key), ("B", "B"))
        self.assertEqual((self.stage_b.name, self.stage_b.key), ("A", "A"))
        new_a = self.stack_mod.param_prop_name("B", PARAMS[0]["id"])
        new_b = self.stack_mod.param_prop_name("A", PARAMS[0]["id"])
        self.assertEqual(float(self.obj[new_a]), 1.5)
        self.assertEqual(float(self.obj[new_b]), 7.5)
        self.assertNotIn("A", ENGINE.stage_conflicts)
        self.assertNotIn("B", ENGINE.stage_conflicts)


class NormalReloadTests(unittest.TestCase):
    """Distinct names keep their owner across a real save and reopen."""

    @classmethod
    def setUpClass(cls):
        cls.engine, cls.helpers, cls.nodes, cls.props, cls.stack_mod, cls.bridge = enable(cls)
        _obj_a, stage_a = make_stack("NormalA", "NormalA", params=None)
        _obj_b, stage_b = make_stack("NormalB", "NormalB", params=None)
        cls.keys = (stage_a.key, stage_b.key)
        blend_dir = tempfile.mkdtemp(prefix="stageloom-normal-reload-")
        cls.addClassCleanup(shutil.rmtree, blend_dir, ignore_errors=True)
        cls.blend = os.path.join(blend_dir, "normal.blend")
        bpy.ops.wm.save_as_mainfile(filepath=cls.blend)
        bpy.ops.wm.open_mainfile(filepath=cls.blend)

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_distinct_names_survive_the_reload(self):
        obj_a = bpy.data.objects["NormalA"]
        obj_b = bpy.data.objects["NormalB"]
        stage_a = obj_a.gh_stack.stages[0]
        stage_b = obj_b.gh_stack.stages[0]
        self.assertEqual((stage_a.name, stage_b.name), self.keys)
        self.assertEqual((stage_a.key, stage_b.key), self.keys)
        self.assertNotEqual(stage_a.key, stage_b.key)
        for obj, stage in ((obj_a, stage_a), (obj_b, stage_b)):
            self.assertNotIn(
                stage.state,
                (self.stack_mod.STATE_ERROR, self.stack_mod.STATE_CONFLICT),
            )
            self.assertNotIn(stage.key, ENGINE.stage_conflicts)
            self.assertIs(ENGINE.stage_owners[stage.key], obj)


class DuplicateLifecycleTests(unittest.TestCase):
    """Resolved duplicates own separate plumbing and delete independently."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)
        self.obj, self.stage = make_stack("DupLifeRoot", "DupLifeRoot", params=None)
        self.dup = duplicate_object(self.obj, "DupLifeCopy")
        bpy.context.view_layer.objects.active = self.dup
        self.dup.select_set(True)
        self.assertEqual(
            bpy.ops.stageloom.resolve_duplicate_key(index=0), {"FINISHED"}
        )
        engine_lifecycle._rebuild_index()
        self.dup_stage = self.dup.gh_stack.stages[0]
        # A definition and a row cloud on each side: delete/rename must address
        # every namespace, not only the three base helpers.
        for obj, stage in ((self.obj, self.stage), (self.dup, self.dup_stage)):
            self.helpers.ensure_definition_parts(obj, stage.key, 0, 2)
            self.helpers.ensure_instance_cloud(obj, stage.key, 0)
            helpers_map = self.helpers.ensure_helpers(obj, stage.key)
            add_triangle(helpers_map["mesh"].data)
            self.nodes.ensure_group(obj, stage.key)

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def _prefix(self, obj, stage):
        return self.helpers.helper_name(obj, stage.key)

    def _datablocks(self, prefix):
        return {
            item.name
            for item in list(bpy.data.objects) + list(bpy.data.collections)
            if item.name == prefix or item.name.startswith(prefix + ".")
        }

    def test_01_renaming_the_original_does_not_touch_the_duplicates_plumbing(self):
        helper = self.helpers.helper_for(self.obj, self.stage.key, "mesh")
        dup_helper = self.helpers.helper_for(self.dup, self.dup_stage.key, "mesh")
        original_prefix = self._prefix(self.obj, self.stage)
        dup_prefix = self._prefix(self.dup, self.dup_stage)
        original_blocks = self._datablocks(original_prefix)
        dup_blocks = self._datablocks(dup_prefix)

        self.obj.name = "DupLifeRoot Renamed"
        engine_lifecycle._process_object(self.obj)

        self.assertIs(self.helpers.helper_for(self.obj, self.stage.key, "mesh"), helper)
        self.assertIs(self.helpers.helper_for(self.dup, self.dup_stage.key, "mesh"), dup_helper)
        self.assertEqual(self._datablocks(original_prefix), original_blocks)
        self.assertEqual(self._datablocks(dup_prefix), dup_blocks)
        self.assertNotEqual(original_prefix, dup_prefix)
        self.assertEqual(
            _group_objects(self.nodes.modifier_of(self.obj, self.stage).node_group),
            {
                self.helpers.helper_name(self.obj, self.stage.key, "mesh"),
                self.helpers.instance_name(self.obj, self.stage.key, 0),
            },
        )

    def test_02_deleting_the_duplicate_keeps_the_original_and_removes_its_plumbing(self):
        prefix = self._prefix(self.dup, self.dup_stage)
        original_prefix = self._prefix(self.obj, self.stage)
        group_name = self.nodes.group_name(self.dup_stage.key)
        bpy.data.objects.remove(self.dup, do_unlink=True)
        engine_lifecycle._rebuild_index()

        self.assertEqual(self._datablocks(prefix), set(), "the duplicate's plumbing was orphaned")
        self.assertIsNone(bpy.data.node_groups.get(group_name))
        self.assertNotEqual(self._datablocks(original_prefix), set())
        self.assertIsNotNone(self.helpers.helper_for(self.obj, self.stage.key, "mesh"))


if __name__ == "__main__":
    unittest.main()
