"""Layer B: duplicated stacks get independent stage keys, or a strict conflict."""

import os
import shutil
import tempfile
import unittest

import bpy

from harness import isolate_data_root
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


def _add_triangle(mesh):
    mesh.from_pydata(
        [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)], [], [(0, 1, 2)]
    )
    mesh.update()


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
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.helpers, cls.nodes, cls.props, cls.stack_mod, cls.bridge = enable(cls)

        bpy.ops.mesh.primitive_cube_add(size=2.0)
        cls.obj = bpy.context.object
        cls.obj.name = "Original"
        bpy.ops.stageloom.add_stage(label="Original")
        cls.stage = cls.obj.gh_stack.stages[0]
        cls.original_key = cls.stage.key
        cls.props.apply_schema(cls.obj, cls.stage, PARAMS)

        cls.scale = cls.stack_mod.param_prop_name(cls.stage.key, PARAMS[0]["id"])
        cls.driven = cls.stack_mod.param_prop_name(cls.stage.key, PARAMS[1]["id"])
        cls.obj[cls.scale] = 2.5
        cls.obj.keyframe_insert(data_path='["%s"]' % cls.scale, frame=1)
        cls.obj.keyframe_insert(data_path='["%s"]' % cls.scale, frame=10)
        cls.obj[cls.driven] = 0.25
        driver = cls.obj.driver_add('["%s"]' % cls.driven)
        driver.driver.type = "SCRIPTED"
        driver.driver.expression = "0.25"

        cls.stage.applied_topology = "sha256:" + "a" * 64
        cls.dup = cls.obj.copy()
        bpy.context.scene.collection.objects.link(cls.dup)
        cls.dup.name = "Original.001"
        # Simulate the copy having been the last to rebuild the shared group.
        cls.nodes.ensure_group(cls.dup, cls.stage.key)
        engine_lifecycle._process_object(cls.dup)

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def _paths(self, obj):
        return [fcurve.data_path for _bag, fcurve in self.props._fcurve_slots(obj)]

    def _drivers(self, obj):
        return [driver.data_path for driver in obj.animation_data.drivers]

    def test_01_the_copy_gets_its_own_stage(self):
        dup_stage = self.dup.gh_stack.stages[0]
        self.assertNotEqual(dup_stage.key, self.stage.key, "the copy kept the stage key")
        self.assertNotEqual(
            self.dup.gh_stack.stack_id,
            self.obj.gh_stack.stack_id,
            "the copy kept the stack session identity",
        )
        self.assertEqual(
            dup_stage.key,
            self.stack_mod.duplicate_stage_key(self.stage.key, self.dup.name),
            "the split key is not deterministic",
        )
        self.assertEqual(dup_stage.state, "unbound")
        self.assertEqual(dup_stage.applied_out_hash, "", "the copy inherited an applied output")
        self.assertEqual(
            dup_stage.applied_topology, "", "the copy inherited an applied topology"
        )
        self.assertEqual(dup_stage.params[0].stage_key, dup_stage.key)

        orig_group = self.nodes.modifier_of(self.obj, self.stage).node_group
        dup_group = self.nodes.modifier_of(self.dup, dup_stage).node_group
        self.assertEqual(orig_group.name, self.nodes.group_name(self.stage.key))
        self.assertEqual(dup_group.name, self.nodes.group_name(dup_stage.key))
        self.assertNotEqual(orig_group.name, dup_group.name)
        self.assertEqual(
            _group_objects(orig_group),
            {self.helpers.helper_name(self.obj, self.stage.key, kind) for kind in self.helpers.KINDS},
            "the original group points at the copy's helpers",
        )
        self.assertEqual(
            _group_objects(dup_group),
            {self.helpers.helper_name(self.dup, dup_stage.key, kind) for kind in self.helpers.KINDS},
        )

    def test_02_parameters_move_with_the_stage(self):
        dup_stage = self.dup.gh_stack.stages[0]
        new_scale = self.stack_mod.param_prop_name(dup_stage.key, PARAMS[0]["id"])
        new_driven = self.stack_mod.param_prop_name(dup_stage.key, PARAMS[1]["id"])

        self.assertNotIn(self.scale, self.dup, "the copy kept the old parameter property")
        self.assertNotIn(self.driven, self.dup)
        self.assertIn(new_scale, self.dup)
        self.assertIn(new_driven, self.dup)
        self.assertAlmostEqual(float(self.dup[new_scale]), 2.5, places=5)
        self.assertAlmostEqual(float(self.dup[new_driven]), 0.25, places=5)
        # UI settings survive with the value.
        ui = self.dup.id_properties_ui(new_scale).as_dict()
        self.assertAlmostEqual(ui["min"], 0.1, places=5)
        self.assertAlmostEqual(ui["max"], 10.0, places=5)

        # The original still owns its properties and its animation.
        self.assertIn(self.scale, self.obj)
        self.assertIn(self.driven, self.obj)
        self.assertEqual(self.obj.animation_data.action.users, 1)
        self.assertEqual(self.dup.animation_data.action.users, 1)
        self.assertIn('["%s"]' % self.scale, self._paths(self.obj))
        self.assertNotIn('["%s"]' % new_scale, self._paths(self.obj))
        self.assertIn('["%s"]' % new_scale, self._paths(self.dup))
        self.assertIn('["%s"]' % self.driven, self._drivers(self.obj))
        self.assertIn('["%s"]' % new_driven, self._drivers(self.dup))

        fcurve = next(
            fcurve
            for _bag, fcurve in self.props._fcurve_slots(self.dup)
            if fcurve.data_path == '["%s"]' % new_scale
        )
        self.assertEqual(len(fcurve.keyframe_points), 2, "the copy lost keyframes")

    def test_03_one_object_cannot_take_the_other_group_back(self):
        dup_stage = self.dup.gh_stack.stages[0]
        engine_lifecycle._process_object(self.obj)
        engine_lifecycle._process_object(self.dup)

        self.assertEqual(self.stage.key, self.original_key, "the original was renamed")
        orig_group = self.nodes.modifier_of(self.obj, self.stage).node_group
        dup_group = self.nodes.modifier_of(self.dup, dup_stage).node_group
        self.assertEqual(
            _group_objects(orig_group),
            {self.helpers.helper_name(self.obj, self.stage.key, kind) for kind in self.helpers.KINDS},
        )
        self.assertEqual(
            _group_objects(dup_group),
            {self.helpers.helper_name(self.dup, dup_stage.key, kind) for kind in self.helpers.KINDS},
        )

    def test_04_a_loaded_file_reports_a_stale_duplicate(self):
        # A save taken after duplication but before a pass carries the shared
        # key. A load cannot prove which claimant is the original, so both are
        # conflicted and neither is silently split or sent.
        copy = self.obj.copy()
        bpy.context.scene.collection.objects.link(copy)
        copy.name = "Original.002"
        engine_triggers._on_load()

        copy_stage = copy.gh_stack.stages[0]
        self.assertEqual(copy_stage.key, self.original_key, "the load split by name")
        self.assertEqual(self.stage.key, self.original_key)
        for stage in (self.stage, copy_stage):
            self.assertEqual(stage.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn(self.original_key, stage.error)
            self.assertIn("Original", stage.error)
            self.assertIn("Original.002", stage.error)
        self.assertIn(self.original_key, ENGINE.stage_conflicts)
        self.assertNotIn(self.original_key, ENGINE.stage_owners)
        self.assertEqual(list(engine_lifecycle._stage_views(self.original_key)), [])

        sends = ENGINE.stats()["sends"]
        applies = ENGINE.stats()["applies"]
        ENGINE.dirty.clear()
        engine_lifecycle._process_object(self.obj)
        engine_lifecycle._process_object(copy)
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

        bpy.data.objects.remove(copy, do_unlink=True)
        engine_lifecycle._rebuild_index()
        self.assertEqual(self.stage.state, "idle", "the survivor did not leave the conflict")
        self.assertNotIn(self.original_key, ENGINE.stage_conflicts)
        self.assertIs(ENGINE.stage_owners[self.original_key], self.obj)


class RuntimeDuplicateIdentityTests(unittest.TestCase):
    """Ownership comes from the previous index's object pointers, not names."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_a_renamed_copy_is_split_and_the_original_keeps_its_key(self):
        original, stage = make_stack("Chair", "Chair")
        key = stage.key
        copy = duplicate_object(original, "AChair")
        # Both names now sort on the wrong side for the old name rule.
        original.name = "ZOriginal"
        engine_lifecycle._process_object(copy)

        copy_stage = copy.gh_stack.stages[0]
        self.assertEqual(stage.key, key, "the original lost its key to the rename")
        self.assertNotEqual(copy_stage.key, key, "the copy kept the stage key")
        self.assertEqual(
            copy_stage.key,
            self.stack_mod.duplicate_stage_key(key, copy.name),
        )
        self.assertNotEqual(copy.gh_stack.stack_id, original.gh_stack.stack_id)
        self.assertIs(ENGINE.stage_owners[key], original)
        self.assertIs(ENGINE.stage_owners[copy_stage.key], copy)
        self.assertNotIn(key, ENGINE.stage_conflicts)

        group = self.nodes.modifier_of(original, stage).node_group
        self.assertEqual(
            _group_objects(group),
            {
                self.helpers.helper_name(original, key, kind)
                for kind in self.helpers.KINDS
            },
            "the original group points at the copy's helpers",
        )

    def test_02_a_gone_original_leaves_the_remaining_claimant_on_the_key(self):
        original, stage = make_stack("Solo", "Solo")
        key = stage.key
        copy = duplicate_object(original, "SoloCopy")
        bpy.data.objects.remove(original, do_unlink=True)

        engine_lifecycle._process_object(copy)
        copy_stage = copy.gh_stack.stages[0]
        self.assertEqual(copy_stage.key, key, "the only claimant was split")
        self.assertNotIn(
            copy_stage.state,
            (self.stack_mod.STATE_ERROR, self.stack_mod.STATE_CONFLICT),
        )
        self.assertIs(ENGINE.stage_owners[key], copy)
        self.assertNotIn(key, ENGINE.stage_conflicts)

    def test_03_a_script_copy_is_a_new_claimant(self):
        original, stage = make_stack("Scripted", "Scripted")
        key = stage.key
        copy = original.copy()
        bpy.context.scene.collection.objects.link(copy)
        copy.name = "Scripted Copy"

        engine_lifecycle._process_object(copy)
        self.assertEqual(stage.key, key)
        self.assertNotEqual(copy.gh_stack.stages[0].key, key)
        self.assertNotIn(key, ENGINE.stage_conflicts)

    def test_04_undo_restoring_a_shared_key_is_a_conflict(self):
        original, stage = make_stack("Undone", "Undone")
        key = stage.key
        copy = duplicate_object(original, "UndoneCopy")
        engine_lifecycle._process_object(copy)
        copy_stage = copy.gh_stack.stages[0]
        self.assertNotEqual(copy_stage.key, key)

        # Undo restores the pre-split record: the shared key is ambiguous, so
        # the history hook must conflict instead of splitting by name again.
        copy_stage.key = key
        engine_triggers._after_history_step()

        self.assertEqual(stage.key, key)
        self.assertEqual(copy_stage.key, key, "undo silently split the key")
        for item in (stage, copy_stage):
            self.assertEqual(item.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn(key, item.error)
        self.assertIn(key, ENGINE.stage_conflicts)
        self.assertNotIn(key, ENGINE.stage_owners)


class StrictConflictTests(unittest.TestCase):
    """A load cannot prove an owner: a shared key is a conflict, not a split."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)
        self.chair, self.chair_stage = make_stack("Chair", "Chair")
        self.scale = self.stack_mod.param_prop_name(
            self.chair_stage.key, PARAMS[0]["id"]
        )
        self.chair[self.scale] = 2.5
        self.copy = duplicate_object(self.chair, "AChair")
        engine_triggers._on_load()
        self.copy_stage = self.copy.gh_stack.stages[0]
        self.key = self.chair_stage.key

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_a_legacy_duplicate_errors_both_stages_and_never_splits(self):
        self.assertEqual(self.copy_stage.key, self.key, "the load split by name")
        self.assertEqual(self.chair_stage.key, self.key)
        self.assertEqual(self.chair.gh_stack.stack_id, self.copy.gh_stack.stack_id)
        for stage in (self.chair_stage, self.copy_stage):
            self.assertEqual(stage.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn(self.key, stage.error)
            self.assertIn("Chair", stage.error)
            self.assertIn("AChair", stage.error)
        self.assertEqual(ENGINE.stage_claims[self.key], 2)
        self.assertIn(self.key, ENGINE.stage_conflicts)
        self.assertNotIn(self.key, ENGINE.stage_owners)
        self.assertEqual(list(engine_lifecycle._stage_views(self.key)), [])

        sends = ENGINE.stats()["sends"]
        applies = ENGINE.stats()["applies"]
        before = (self.chair_stage.applied_out_hash, self.copy_stage.applied_out_hash)
        ENGINE.dirty.clear()
        engine_lifecycle._process_object(self.chair)
        engine_lifecycle._process_object(self.copy)
        engine_messages._handle_response(
            {
                "type": "response",
                "stage": self.key,
                "rid": "sha256:" + "0" * 64,
                "status": "ok",
                "out_hash": "sha256:" + "1" * 64,
            },
            {},
        )
        self.assertEqual(ENGINE.stats()["sends"], sends)
        self.assertEqual(ENGINE.stats()["applies"], applies)
        self.assertEqual(
            (self.chair_stage.applied_out_hash, self.copy_stage.applied_out_hash),
            before,
        )
        for obj in (self.chair, self.copy):
            stack_id = obj.gh_stack.stack_id
            self.assertFalse(ENGINE.is_pending(stack_id, self.key))
            self.assertIsNone(
                getattr(ENGINE.peek_runtime(stack_id, self.key), "sent", None)
            )

    def test_02_a_saved_conflict_error_clears_when_the_key_becomes_unique(self):
        # A file saved while conflicted can carry the derived error after the
        # duplicate was deleted. Loading it again must not leave a unique stage
        # looking broken.
        bpy.data.objects.remove(self.copy, do_unlink=True)
        engine_triggers._on_load()
        self.assertEqual(self.chair_stage.key, self.key)
        self.assertEqual(self.chair_stage.error, "")
        self.assertNotIn(
            self.chair_stage.state,
            (self.stack_mod.STATE_ERROR, self.stack_mod.STATE_CONFLICT),
        )
        self.assertNotIn(self.key, ENGINE.stage_conflicts)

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
                    "stage": self.key,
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

    def test_04_the_panel_operator_resolves_one_stage_per_key(self):
        old_key = self.key
        # Shared plumbing exists under the old key; resolution must leave it
        # with the survivor rather than deleting the namespace.
        self.helpers.ensure_helpers(self.copy, old_key)
        self.nodes.ensure_group(self.copy, old_key)

        bpy.context.view_layer.objects.active = self.copy
        self.copy.select_set(True)
        result = bpy.ops.stageloom.resolve_duplicate_key(index=0)
        self.assertEqual(result, {"FINISHED"})

        new_key = self.copy_stage.key
        self.assertNotEqual(new_key, old_key)
        self.assertNotEqual(
            new_key,
            self.stack_mod.duplicate_stage_key(old_key, self.copy.name),
            "the resolution reused the name-based split key",
        )
        self.assertEqual(self.chair_stage.key, old_key)
        self.assertIs(ENGINE.stage_owners[old_key], self.chair)
        self.assertIs(ENGINE.stage_owners[new_key], self.copy)
        self.assertNotIn(old_key, ENGINE.stage_conflicts)
        self.assertNotIn(new_key, ENGINE.stage_conflicts)
        self.assertEqual(self.chair_stage.error, "")
        self.assertEqual(self.copy_stage.error, "")
        self.assertEqual(ENGINE.stage_claims[old_key], 1)

        new_scale = self.stack_mod.param_prop_name(new_key, PARAMS[0]["id"])
        self.assertNotIn(self.scale, self.copy)
        self.assertIn(new_scale, self.copy)
        self.assertAlmostEqual(float(self.copy[new_scale]), 2.5, places=5)
        self.assertEqual(self.copy_stage.params[0].stage_key, new_key)

        # The old key is shared by both loaded-duplicate claimants: the chair
        # keeps its helpers and only the fresh new-key namespace is empty.
        survivor_helpers = {}
        for kind in self.helpers.KINDS:
            helper = self.helpers.helper_for(self.chair, old_key, kind)
            self.assertIsNotNone(helper)
            self.assertIs(
                self.helpers.helper_for(self.copy, old_key, kind),
                helper,
                "resolution removed the survivor's shared %s helper" % kind,
            )
            survivor_helpers[kind] = helper
            self.assertIsNone(self.helpers.helper_for(self.copy, new_key, kind))
        self.assertEqual(self.helpers.definition_collections(self.chair, old_key), {})
        self.assertEqual(self.helpers.definition_collections(self.copy, new_key), {})
        self.assertEqual(
            self.nodes.modifier_of(self.chair, self.chair_stage).node_group.name,
            self.nodes.group_name(old_key),
        )

        # The next pass repairs the group under the new key without touching the
        # survivor's plumbing.
        ENGINE.dirty.clear()
        engine_lifecycle._process_object(self.copy)
        modifier = self.nodes.modifier_of(self.copy, self.copy_stage)
        self.assertIsNotNone(modifier.node_group)
        self.assertEqual(modifier.node_group.name, self.nodes.group_name(new_key))
        self.assertNotIn(
            self.copy_stage.state,
            (self.stack_mod.STATE_ERROR, self.stack_mod.STATE_CONFLICT),
        )
        self.assertIs(
            self.helpers.helper_for(self.chair, old_key, "mesh"),
            survivor_helpers["mesh"],
        )
        self.assertIs(
            self.nodes.modifier_of(self.chair, self.chair_stage).node_group,
            bpy.data.node_groups.get(self.nodes.group_name(old_key)),
        )

    def test_05_removing_one_claimants_modifier_keeps_the_shared_namespace(self):
        mesh_helper = self.helpers.helper_for(self.chair, self.key, "mesh")
        _add_triangle(mesh_helper.data)
        _collection, parts = self.helpers.ensure_definition_parts(
            self.chair, self.key, 0, 1
        )
        _add_triangle(parts[0]["mesh"].data)
        instance = self.helpers.ensure_instance_cloud(self.chair, self.key, 0)
        instance.data.resize(1)
        nested = self.helpers.ensure_nested_cloud(self.chair, self.key, 0)
        nested.data.resize(1)
        group = self.nodes.ensure_group(self.chair, self.key)
        modifier = self.nodes.modifier_of(self.copy, self.copy_stage)
        self.assertIsNotNone(modifier)
        self.copy.modifiers.remove(modifier)

        removed = engine_lifecycle._drop_removed_stages(
            self.copy, self.copy.gh_stack
        )

        self.assertTrue(removed)
        self.assertEqual(len(self.copy.gh_stack.stages), 0)
        self.assertEqual(self.chair_stage.key, self.key)
        self.assertNotIn(self.key, ENGINE.stage_conflicts)
        self.assertIs(ENGINE.stage_owners[self.key], self.chair)
        self.assertIs(self.helpers.helper_for(self.chair, self.key, "mesh"), mesh_helper)
        self.assertEqual(len(mesh_helper.data.vertices), 3)
        self.assertIn(0, self.helpers.definition_collections(self.chair, self.key))
        self.assertEqual(len(parts[0]["mesh"].data.vertices), 3)
        self.assertIs(self.helpers.instance_clouds(self.chair, self.key)[0], instance)
        self.assertEqual(len(instance.data.points), 1)
        self.assertIs(self.helpers.nested_clouds(self.chair, self.key)[0], nested)
        self.assertEqual(len(nested.data.points), 1)
        self.assertIs(bpy.data.node_groups.get(self.nodes.group_name(self.key)), group)
        self.assertIn(mesh_helper.name, _group_objects(group))


class LoadedDuplicateResolutionTests(unittest.TestCase):
    """Resolving a loaded duplicate must not destroy the survivor's plumbing."""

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
        _add_triangle(base["mesh"].data)
        spline = base["curves"].data.splines.new("POLY")
        spline.points.add(1)
        base["points"].data.resize(2)
        base["points"].data.points.update()
        _coll0, parts0 = h.ensure_definition_parts(obj, key, 0, 2)
        _coll1, parts1 = h.ensure_definition_parts(obj, key, 1, 1)
        for part in parts0 + parts1:
            _add_triangle(part["mesh"].data)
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


class SameObjectConflictTests(unittest.TestCase):
    """Two stage records on one object sharing a key are ambiguous too."""

    def setUp(self):
        self.engine, self.helpers, self.nodes, self.props, self.stack_mod, self.bridge = enable(self)
        self.obj, self.stage_a = make_stack("Stacked", "A")
        bpy.context.view_layer.objects.active = self.obj
        self.obj.select_set(True)
        bpy.ops.stageloom.add_stage(label="B")
        self.stage_b = self.obj.gh_stack.stages[-1]
        self.key = self.stage_a.key
        self.stage_b.key = self.key
        engine_lifecycle._reindex_object(self.obj)

    def tearDown(self):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_same_object_claims_are_a_conflict(self):
        self.assertEqual(ENGINE.stage_claims[self.key], 2)
        self.assertIn(self.key, ENGINE.stage_conflicts)
        self.assertNotIn(self.key, ENGINE.stage_owners)
        for stage in (self.stage_a, self.stage_b):
            self.assertEqual(stage.state, self.stack_mod.STATE_CONFLICT)
            self.assertIn(self.key, stage.error)
            self.assertIn("2 stages", stage.error)
        self.assertEqual(list(engine_lifecycle._stage_views(self.key)), [])

        sends = ENGINE.stats()["sends"]
        ENGINE.dirty.clear()
        engine_lifecycle._process_object(self.obj)
        self.assertEqual(ENGINE.stats()["sends"], sends)

    def test_02_resolving_one_stage_leaves_the_other_on_the_old_key(self):
        bpy.context.view_layer.objects.active = self.obj
        self.obj.select_set(True)
        self.assertEqual(
            bpy.ops.stageloom.resolve_duplicate_key(index=0), {"FINISHED"}
        )
        new_key = self.stage_a.key
        self.assertNotEqual(new_key, self.key)
        self.assertEqual(self.stage_b.key, self.key)
        self.assertIs(ENGINE.stage_owners[self.key], self.obj)
        self.assertIs(ENGINE.stage_owners[new_key], self.obj)
        self.assertNotIn(self.key, ENGINE.stage_conflicts)
        self.assertNotIn(new_key, ENGINE.stage_conflicts)
        self.assertEqual(ENGINE.stage_claims[self.key], 1)
        self.assertEqual(ENGINE.stage_claims[new_key], 1)
        self.assertEqual(self.stage_a.error, "")
        self.assertEqual(self.stage_b.error, "")

    def test_03_same_object_resolution_keeps_the_survivors_plumbing_and_params(self):
        mesh_helper = self.helpers.helper_for(self.obj, self.key, "mesh")
        _add_triangle(mesh_helper.data)
        _collection, parts = self.helpers.ensure_definition_parts(
            self.obj, self.key, 0, 2
        )
        for part in parts:
            _add_triangle(part["mesh"].data)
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
        # stage copied its value to the fresh key instead of moving it away.
        self.assertIn(old_scale, self.obj)
        self.assertAlmostEqual(float(self.obj[old_scale]), 3.0, places=5)
        self.assertIn(new_scale, self.obj)
        self.assertAlmostEqual(float(self.obj[new_scale]), 3.0, places=5)
        self.assertEqual(self.stage_a.params[0].stage_key, new_key)
        self.assertIsNone(self.helpers.helper_for(self.obj, new_key, "mesh"))

    def test_04_removing_one_same_object_claimant_keeps_the_shared_namespace(self):
        mesh_helper = self.helpers.helper_for(self.obj, self.key, "mesh")
        _add_triangle(mesh_helper.data)
        _collection, parts = self.helpers.ensure_definition_parts(
            self.obj, self.key, 0, 1
        )
        _add_triangle(parts[0]["mesh"].data)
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
        self.assertEqual(self.obj.gh_stack.stages[0].label, "B")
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


class NormalReloadTests(unittest.TestCase):
    """Distinct keys keep their owner across a real save and reopen."""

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

    def test_01_distinct_keys_survive_the_reload(self):
        obj_a = bpy.data.objects["NormalA"]
        obj_b = bpy.data.objects["NormalB"]
        stage_a = obj_a.gh_stack.stages[0]
        stage_b = obj_b.gh_stack.stages[0]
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
    """A runtime duplicate owns a separate helper identity, so renaming one or
    deleting it never reaches the other's plumbing."""

    @classmethod
    def setUpClass(cls):
        cls.engine, cls.helpers, cls.nodes, cls.props, cls.stack_mod, cls.bridge = enable(cls)
        cls.obj, cls.stage = make_stack("DupLifeRoot", "DupLifeRoot", params=None)
        cls.dup = duplicate_object(cls.obj, "DupLifeCopy")
        engine_lifecycle._process_object(cls.dup)
        while cls.dup.gh_stack.stages[0].key == cls.stage.key:
            # The split is deterministic for a given name; a rerun of the same
            # name can collide with a previous class state. Nudge the name.
            cls.dup.name += "x"
            engine_lifecycle._process_object(cls.dup)
        cls.dup_stage = cls.dup.gh_stack.stages[0]
        # A definition and a row cloud on each side: delete/rename must address
        # every namespace, not only the three base helpers.
        for obj, stage in ((cls.obj, cls.stage), (cls.dup, cls.dup_stage)):
            cls.helpers.ensure_definition_parts(obj, stage.key, 0, 2)
            cls.helpers.ensure_instance_cloud(obj, stage.key, 0)

    @classmethod
    def tearDownClass(cls):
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
            {self.helpers.helper_name(self.obj, self.stage.key, kind) for kind in self.helpers.KINDS},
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
