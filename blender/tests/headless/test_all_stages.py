"""Layer B: the file-wide Play/Pause all stages control.

The button freezes every unfrozen stage in the open file, across objects and
scenes. Play releases only the stages that pause froze; manual freezes, bake
holds and disabled stages keep their own state.
"""

import unittest

import bpy

from harness import isolate_data_root
from stageloom.blender.engine import ENGINE


class AllStagesPauseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-all-stages-"))
        from stageloom.blender.engine import bake as bake_mod
        from stageloom.blender.engine import lifecycle

        cls.bake_mod = bake_mod
        cls.lifecycle = lifecycle
        cls.window = bpy.context.window
        cls.scene_a = bpy.context.scene
        cls.scene_b = bpy.data.scenes.new("Pause All Other Scene")

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def setUp(self):
        ENGINE.deactivate()
        self.window.scene = self.scene_a
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        ENGINE.clear_runtimes()
        ENGINE.verify.clear()
        ENGINE.dirty.clear()
        self.lifecycle._rebuild_index()

    def tearDown(self):
        ENGINE.deactivate()
        ENGINE.clear_runtimes()
        ENGINE.verify.clear()
        ENGINE.dirty.clear()
        self.window.scene = self.scene_a

    def _add(self, scene, name, label):
        self.window.scene = scene
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        obj = bpy.context.object
        obj.name = name
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.stageloom.add_stage(label=label)
        stage = obj.gh_stack.stages[0]
        self.window.scene = self.scene_a
        ENGINE.deactivate()
        ENGINE.dirty.clear()
        return obj, stage

    def test_01_pause_and_play_cover_every_object_and_scene(self):
        _obj_a, stage_a = self._add(self.scene_a, "Pause A", "Pause A")
        _obj_b, stage_b = self._add(self.scene_b, "Pause B", "Pause B")

        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        for stage in (stage_a, stage_b):
            self.assertTrue(stage.frozen)
            self.assertTrue(stage.paused_by_all)
            self.assertEqual(stage.state, "frozen")

        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        for stage in (stage_a, stage_b):
            self.assertFalse(stage.frozen)
            self.assertFalse(stage.paused_by_all)
            self.assertEqual(stage.state, "idle")

    def test_02_play_preserves_manual_bake_and_disabled_states(self):
        _obj, live = self._add(self.scene_a, "Pause Mix Live", "Pause Mix Live")
        _obj, manual = self._add(
            self.scene_a, "Pause Mix Manual", "Pause Mix Manual"
        )
        _obj, baked = self._add(self.scene_a, "Pause Mix Baked", "Pause Mix Baked")
        _obj, disabled = self._add(
            self.scene_a, "Pause Mix Disabled", "Pause Mix Disabled"
        )

        manual.frozen = True
        baked.baked = True
        baked.frozen = True
        baked.bake_token = "bake-token"
        disabled.enabled = False
        disabled.frozen = False

        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        self.assertTrue(live.frozen and live.paused_by_all)
        self.assertTrue(manual.frozen)
        self.assertFalse(manual.paused_by_all)
        self.assertTrue(baked.frozen)
        self.assertFalse(baked.paused_by_all)
        self.assertTrue(disabled.frozen and disabled.paused_by_all)
        self.assertEqual(disabled.state, "disabled")

        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        self.assertFalse(live.frozen)
        self.assertFalse(live.paused_by_all)
        self.assertTrue(manual.frozen, "Play released a manual freeze")
        self.assertFalse(manual.paused_by_all)
        self.assertTrue(baked.frozen, "Play released a baked stage")
        self.assertEqual(baked.bake_token, "bake-token")
        self.assertFalse(disabled.paused_by_all)
        self.assertFalse(disabled.frozen)
        self.assertEqual(disabled.state, "disabled")

    def test_03_a_stage_taken_by_a_bake_stays_frozen_on_play(self):
        _obj, stage = self._add(self.scene_a, "Pause Baked", "Pause Baked")
        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        stage.baked = True
        stage.frozen = True
        stage.frozen_by_bake = "bake-token"

        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        self.assertFalse(stage.paused_by_all)
        self.assertTrue(stage.frozen, "Play thawed a stage owned by a bake")
        self.assertEqual(stage.frozen_by_bake, "bake-token")

    def test_04_manual_freeze_toggle_releases_the_pause_marker(self):
        obj, stage = self._add(self.scene_a, "Pause Manual", "Pause Manual")
        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        self.assertTrue(stage.paused_by_all)

        self.window.scene = self.scene_a
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        self.assertEqual(bpy.ops.stageloom.freeze(index=0), {"FINISHED"})
        self.assertFalse(stage.frozen)
        self.assertFalse(
            stage.paused_by_all,
            "the per-stage Freeze toggle kept the file-wide pause marker",
        )
        ENGINE.deactivate()

    def test_05_clearing_a_bake_keeps_a_paused_stage_held(self):
        _obj, stage = self._add(self.scene_a, "Pause Clear", "Pause Clear")
        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"FINISHED"})
        stage.frozen_by_bake = "bake-token"

        released = self.bake_mod.release_token("bake-token")
        self.assertEqual(released, 0)
        self.assertTrue(
            stage.frozen,
            "releasing the bake thawed a stage still held by the global pause",
        )
        self.assertTrue(stage.paused_by_all)
        self.assertEqual(stage.frozen_by_bake, "")

    def test_06_no_stages_is_a_clean_refusal(self):
        self.assertEqual(bpy.ops.stageloom.toggle_all_stages(), {"CANCELLED"})


if __name__ == "__main__":
    unittest.main()
