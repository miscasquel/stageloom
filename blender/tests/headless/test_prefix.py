"""Layer B: prefix evaluation — a stage sees everything before its modifier."""

import os
import tempfile
import time
import unittest

import bpy
import numpy as np

from harness import (
    SCALE,
    free_port,
    isolate_data_root,
    pump,
    report_of,
    start_fake,
    stop_fake,
)
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import lifecycle as engine_lifecycle
from stageloom.blender.engine import request as engine_request
from stageloom.blender.engine import triggers as engine_triggers


class PrefixChainTests(unittest.TestCase):
    """PreBevel -> A -> MidBevel -> B on one cube."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-test-"))
        import stageloom.blender.engine as engine

        cls.engine = engine

        bpy.ops.mesh.primitive_cube_add(size=2.0)
        cls.obj = bpy.context.object
        cls.obj.name = "Chain"

        cls.port = free_port()
        engine.start_server(cls.port)
        time.sleep(0.5)

        pre = cls.obj.modifiers.new("PreBevel", "BEVEL")
        pre.width = 0.2
        cls.obj.modifiers.active = pre
        bpy.ops.stageloom.add_stage(label="A")
        cls.stage_a = cls.obj.gh_stack.stages[0]

        mid = cls.obj.modifiers.new("MidBevel", "BEVEL")
        mid.width = 0.1
        cls.obj.modifiers.active = mid
        bpy.ops.stageloom.add_stage(label="B")
        cls.stage_b = cls.obj.gh_stack.stages[1]

        cls.report_a = os.path.join(tempfile.gettempdir(), "fake_gh_prefix_a.json")
        cls.report_b = os.path.join(tempfile.gettempdir(), "fake_gh_prefix_b.json")
        for path in (cls.report_a, cls.report_b):
            if os.path.exists(path):
                os.remove(path)

        cls.fake_a = start_fake(cls.stage_a.key, cls.report_a, port=cls.port)
        cls.fake_b = start_fake(cls.stage_b.key, cls.report_b, port=cls.port)

        def ready():
            return cls.stage_a.state in ("ok", "error") and cls.stage_b.state in ("ok", "error")

        pump(until=ready)

    @classmethod
    def tearDownClass(cls):
        stop_fake(cls.fake_a)
        stop_fake(cls.fake_b)
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_native_modifier_before_the_first_stage(self):
        self.assertEqual(self.stage_a.state, "ok", self.stage_a.error)
        report = report_of(self.report_a)
        # The cube has 8 vertices; the pre-bevel adds more, and nothing scales yet.
        self.assertGreater(report.get("received_verts", 0), 8, report)
        self.assertAlmostEqual(report.get("received_max", 0.0), 1.0, places=2)

    def test_02_second_stage_sees_the_first_stages_output(self):
        # Scale A by 2: B's prefix must show the doubled extent, not the base.
        self.obj["gh/%s/%s" % (self.stage_a.key, SCALE)] = 2.0
        self.engine.push(self.obj)

        def b_updated():
            return abs(report_of(self.report_b).get("received_max", 0.0) - 2.0) < 0.05

        self.assertTrue(pump(until=b_updated), "stage B never saw the scaled prefix")
        report = report_of(self.report_b)
        self.assertGreater(report.get("received_verts", 0), 8, report)
        self.assertGreaterEqual(report.get("full", 0), 1)

    def test_03_base_edit_propagates_through_the_chain(self):
        rid_a = self.stage_a.rid
        rid_b = self.stage_b.rid
        mesh = self.obj.data
        mesh.vertices[0].co.x += 1.0
        mesh.update()
        bpy.context.view_layer.update()

        def updated():
            return (
                self.stage_a.rid != rid_a
                and self.stage_b.rid != rid_b
                and self.stage_a.state == "ok"
                and self.stage_b.state == "ok"
            )

        self.assertTrue(pump(until=updated), "the chain did not settle after a base edit")
        self.assertEqual(self.stage_a.state, "ok", self.stage_a.error)
        self.assertEqual(self.stage_b.state, "ok", self.stage_b.error)

    def test_04_steady_state_is_quiet(self):
        pump(seconds=0.5)
        engine_triggers._timer()
        self.assertFalse(ENGINE.dirty, "prefix clones keep the engine dirty")
        responses_b = report_of(self.report_b).get("responses", 0)
        for _ in range(5):
            engine_triggers._timer()
        self.assertEqual(report_of(self.report_b).get("responses", 0), responses_b)
        self.assertFalse(ENGINE.dirty)

    def test_05_one_depsgraph_update_serves_every_stage_prefix(self):
        # Link every stage's clone first, then evaluate them in one update.
        # One update per stage cost ~17 ms each on FiraTower.
        calls = []
        original = engine_request._clone_prefixes

        def counting(obj, stages, subd):
            calls.append(len(stages))
            return original(obj, stages, subd)

        engine_request._clone_prefixes = counting
        try:
            engine_request._bump_epochs(None)
            ENGINE.prefix_memo.clear()
            ENGINE.prefix_batch.clear()
            ENGINE.prefix_batch_built = False
            ENGINE.clear_runtimes()
            ENGINE.clear_runtimes()
            ENGINE.dirty.add(self.obj.name)
            engine_lifecycle._process_object(self.obj)
        finally:
            engine_request._clone_prefixes = original

        self.assertEqual(calls, [2])
        self.assertFalse(ENGINE.prefix_batching)
        self.assertEqual(ENGINE.prefix_batch, {})


class WaitingPrefixTests(unittest.TestCase):
    """A slow stage A stops stage B until A has answered.

    The chain settles first; then a push with a changed A output creates the
    condition deterministically (no dependence on which fake connected first).
    """

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-test-"))
        import stageloom.blender.engine as engine

        cls.engine = engine

        bpy.ops.mesh.primitive_cube_add(size=2.0)
        cls.obj = bpy.context.object
        cls.obj.name = "Waits"

        cls.port = free_port()
        engine.start_server(cls.port)
        time.sleep(0.5)

        bpy.ops.stageloom.add_stage(label="Slow")
        cls.stage_a = cls.obj.gh_stack.stages[0]
        bpy.ops.stageloom.add_stage(label="Fast")
        cls.stage_b = cls.obj.gh_stack.stages[1]

        cls.report_a = os.path.join(tempfile.gettempdir(), "fake_gh_wait_a.json")
        cls.report_b = os.path.join(tempfile.gettempdir(), "fake_gh_wait_b.json")
        for path in (cls.report_a, cls.report_b):
            if os.path.exists(path):
                os.remove(path)

        cls.fake_a = start_fake(cls.stage_a.key, cls.report_a, "--delay-ms", "1000", port=cls.port)
        cls.fake_b = start_fake(cls.stage_b.key, cls.report_b, port=cls.port)

        def settled():
            return cls.stage_a.state == "ok" and cls.stage_b.state == "ok"

        pump(seconds=15.0, until=settled)
        cls.responses_b_before = report_of(cls.report_b).get("responses", 0)

    @classmethod
    def tearDownClass(cls):
        stop_fake(cls.fake_a)
        stop_fake(cls.fake_b)
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_downstream_does_not_start_while_upstream_waits(self):
        self.assertEqual(self.stage_a.state, "ok", self.stage_a.error)
        self.assertEqual(self.stage_b.state, "ok", self.stage_b.error)

        # Change A's output and push: A goes waiting, B must not run yet.
        self.obj["gh/%s/%s" % (self.stage_a.key, SCALE)] = 2.0
        self.engine.push(self.obj)
        self.assertTrue(
            pump(seconds=5.0, until=lambda: self.stage_a.state == "waiting"),
            "stage A never went waiting",
        )
        self.assertNotEqual(self.stage_b.state, "waiting")
        self.assertEqual(
            report_of(self.report_b).get("responses", 0),
            self.responses_b_before,
            "stage B ran on a stale prefix",
        )

    def test_02_downstream_runs_after_upstream_answers(self):
        def both_ok():
            return self.stage_a.state == "ok" and self.stage_b.state == "ok"

        self.assertTrue(pump(seconds=15.0, until=both_ok), "the chain never settled")
        report_b = report_of(self.report_b)
        self.assertGreater(report_b.get("responses", 0), self.responses_b_before)
        self.assertAlmostEqual(report_b.get("received_max", 0.0), 2.0, places=2)


class ComponentPrefixTests(unittest.TestCase):
    """Prefixes of a curve stack and a point-cloud stack: the evaluated
    component (not the base datablock) is what the second stage receives."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-test-"))
        import stageloom.blender.engine as engine

        cls.engine = engine
        cls.port = free_port()
        engine.start_server(cls.port)
        time.sleep(0.5)

        cls.curve = cls._build_curve_chain()
        cls.points = cls._build_point_chain()

        def ready():
            for chain in (cls.curve, cls.points):
                if chain["a"].state not in ("ok", "error") or chain["b"].state not in ("ok", "error"):
                    return False
            return True

        pump(seconds=10.0, until=ready)

    @classmethod
    def tearDownClass(cls):
        for chain in (cls.curve, cls.points):
            stop_fake(chain["fake_a"])
            stop_fake(chain["fake_b"])
        bpy.ops.preferences.addon_disable(module="stageloom")

    @classmethod
    def _offset_group(cls, name):
        """A GN modifier that translates geometry by +5 in X: the stage after it
        must see the translated component."""
        ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
        ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        group_in = ng.nodes.new("NodeGroupInput")
        group_out = ng.nodes.new("NodeGroupOutput")
        transform = ng.nodes.new("GeometryNodeTransform")
        transform.inputs["Translation"].default_value = (5.0, 0.0, 0.0)
        ng.links.new(group_in.outputs["Geometry"], transform.inputs["Geometry"])
        ng.links.new(transform.outputs["Geometry"], group_out.inputs["Geometry"])
        return ng

    @classmethod
    def _chain(cls, obj, name):
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.stageloom.add_stage(label=name + "A")
        stage_a = obj.gh_stack.stages[0]

        offset = obj.modifiers.new("Offset", "NODES")
        offset.node_group = cls._offset_group(name + "Offset")
        obj.modifiers.active = offset
        bpy.ops.stageloom.add_stage(label=name + "B")
        stage_b = obj.gh_stack.stages[1]

        report_a = os.path.join(tempfile.gettempdir(), "fake_gh_%s_a.json" % name)
        report_b = os.path.join(tempfile.gettempdir(), "fake_gh_%s_b.json" % name)
        for path in (report_a, report_b):
            if os.path.exists(path):
                os.remove(path)
        return {
            "obj": obj,
            "a": stage_a,
            "b": stage_b,
            "report_a": report_a,
            "report_b": report_b,
            "fake_a": start_fake(stage_a.key, report_a, port=cls.port),
            "fake_b": start_fake(stage_b.key, report_b, port=cls.port),
        }

    @classmethod
    def _build_curve_chain(cls):
        curve = bpy.data.curves.new("prefix-curve", "CURVE")
        curve.dimensions = "3D"
        spline = curve.splines.new("NURBS")
        spline.points.add(4)
        for i, point in enumerate(spline.points):
            point.co = (float(i), 0.0, 0.0, 1.0)
        spline.order_u = 3
        spline.use_endpoint_u = True
        obj = bpy.data.objects.new("PrefixCurve", curve)
        bpy.context.scene.collection.objects.link(obj)
        return cls._chain(obj, "curve")

    @classmethod
    def _build_point_chain(cls):
        cloud = bpy.data.pointclouds.new("prefix-points")
        cloud.resize(3)
        positions = np.array([(0, 0, 0), (1, 0, 0), (2, 0, 0)], dtype=np.float32)
        cloud.points.foreach_set("co", positions.reshape(-1))
        cloud.points.update()
        obj = bpy.data.objects.new("PrefixPoints", cloud)
        bpy.context.scene.collection.objects.link(obj)
        return cls._chain(obj, "points")

    def test_01_curve_prefix_is_the_evaluated_component(self):
        def seen():
            report = report_of(self.curve["report_b"])
            first = report.get("received_first") or [None]
            return (
                report.get("received_curve_points") == 5
                and first[0] is not None
                and abs(first[0] - 5.0) < 1e-3
            )

        self.assertTrue(pump(seconds=10.0, until=seen), "stage B never saw the offset curve prefix")
        report_a = report_of(self.curve["report_a"])
        report_b = report_of(self.curve["report_b"])
        self.assertIn("crv.points", report_b.get("sections", []))
        self.assertEqual(report_b.get("received_curve_points", 0), 5)
        # The base spline starts at x=0; the offset modifier moves the prefix to x=5.
        self.assertAlmostEqual(report_a.get("received_first", [None])[0], 0.0, places=4)
        self.assertAlmostEqual(report_b.get("received_first", [None])[0], 5.0, places=4)

    def test_02_point_prefix_is_the_evaluated_component(self):
        def seen():
            report = report_of(self.points["report_b"])
            first = report.get("received_first") or [None]
            return (
                "pts.positions" in report.get("sections", [])
                and first[0] is not None
                and abs(first[0] - 5.0) < 1e-3
            )

        self.assertTrue(pump(seconds=10.0, until=seen), "stage B never saw the offset point prefix")
        report_a = report_of(self.points["report_a"])
        report_b = report_of(self.points["report_b"])
        self.assertIn("pts.positions", report_b.get("sections", []))
        self.assertAlmostEqual(report_a.get("received_first", [None])[0], 0.0, places=4)
        self.assertAlmostEqual(report_b.get("received_first", [None])[0], 5.0, places=4)


class NestedGroupPrefixTests(unittest.TestCase):
    """An edit inside a *nested* node group must invalidate the prefix
    memo, not replay the geometry from before the edit.

    The prefix modifier is a group (`Outer`) that contains another group
    (`Inner`), the normal way to organise a real graph. The stage after it must
    follow an edit to a node *inside* `Inner`.

    In Blender 5.2, `node_tree` exists on group-type nodes only (NodeGroup,
    GeometryNodeGroup, the custom variants, and the shader/compositor/texture
    equivalents); a simulation zone keeps its body in the same tree.
    """

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-test-"))
        import stageloom.blender.engine as engine

        cls.engine = engine

        bpy.ops.mesh.primitive_cube_add(size=2.0)
        cls.obj = bpy.context.object
        cls.obj.name = "Nested"

        cls.port = free_port()
        engine.start_server(cls.port)
        time.sleep(0.5)

        cls.inner = cls._transform_group("Inner", 5.0)
        cls.outer = cls._nested_group("Outer", cls.inner)

        modifier = cls.obj.modifiers.new("NestedOffset", "NODES")
        modifier.node_group = cls.outer
        cls.obj.modifiers.active = modifier
        bpy.ops.stageloom.add_stage(label="AfterNested")
        cls.stage = cls.obj.gh_stack.stages[0]

        cls.report = os.path.join(tempfile.gettempdir(), "fake_gh_nested.json")
        if os.path.exists(cls.report):
            os.remove(cls.report)
        cls.fake = start_fake(cls.stage.key, cls.report, port=cls.port)

        def ready():
            return cls.stage.state == "ok" and report_of(cls.report).get("responses", 0) >= 1

        pump(seconds=10.0, until=ready)

    @classmethod
    def tearDownClass(cls):
        stop_fake(cls.fake)
        bpy.ops.preferences.addon_disable(module="stageloom")

    @staticmethod
    def _transform_group(name, offset):
        """A group whose body translates geometry by `offset` in X."""
        ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
        ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        group_in = ng.nodes.new("NodeGroupInput")
        group_out = ng.nodes.new("NodeGroupOutput")
        transform = ng.nodes.new("GeometryNodeTransform")
        transform.name = "Offset"
        transform.inputs["Translation"].default_value = (offset, 0.0, 0.0)
        ng.links.new(group_in.outputs["Geometry"], transform.inputs["Geometry"])
        ng.links.new(transform.outputs["Geometry"], group_out.inputs["Geometry"])
        return ng

    @staticmethod
    def _nested_group(name, inner):
        """A group whose body is a single node referencing `inner`."""
        ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
        ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        group_in = ng.nodes.new("NodeGroupInput")
        group_out = ng.nodes.new("NodeGroupOutput")
        nested = ng.nodes.new("GeometryNodeGroup")
        nested.node_tree = inner
        ng.links.new(group_in.outputs["Geometry"], nested.inputs["Geometry"])
        ng.links.new(nested.outputs["Geometry"], group_out.inputs["Geometry"])
        return ng

    def test_01_prefix_is_evaluated_through_the_nested_group(self):
        self.assertEqual(self.stage.state, "ok", self.stage.error)
        report = report_of(self.report)
        # The cube spans x in [-1, 1]; +5 puts its first vertex at x = 4.
        self.assertAlmostEqual(report.get("received_first", [None])[0], 4.0, places=3)
        self.assertGreaterEqual(report.get("full", 0), 1)

    def test_02_edit_inside_the_nested_group_invalidates_the_memo(self):
        rid_before = self.stage.rid
        self.inner.nodes["Offset"].inputs["Translation"].default_value = (10.0, 0.0, 0.0)
        bpy.context.view_layer.update()

        def followed():
            report = report_of(self.report)
            first = report.get("received_first") or [None]
            # The report is written when the fake receives the request; `ok`
            # means the answer came back and applied. Waiting for both removes
            # the 'waiting' != 'ok' race that flaked this test once during the
            # 0.2.0 release run.
            return (
                self.stage.rid != rid_before
                and self.stage.state == "ok"
                and first[0] is not None
                and abs(first[0] - 9.0) < 1e-3
            )

        # Capture enough state in the message that a rare failure is diagnosable
        # instead of re-derived.
        followed_ok = pump(seconds=10.0, until=followed)
        self.assertTrue(
            followed_ok,
            "the nested-group edit never reached Grasshopper: stale prefix memo? "
            "report=%r state=%s rid %s -> %s" % (
                report_of(self.report),
                self.stage.state,
                rid_before[-12:],
                self.stage.rid[-12:],
            ),
        )
        self.assertEqual(self.stage.state, "ok", self.stage.error)
        # +10 puts the cube's first vertex at x = 9: the new evaluation, sent.
        self.assertAlmostEqual(report_of(self.report).get("received_first", [None])[0], 9.0, places=3)


class LateClientTests(unittest.TestCase):
    """A stage's request goes only to its owning session, and its hello starts
    the exchange when the client connects late (protocol §8.8). Without an
    owner the stage stays unbound instead of broadcasting to another client.
    The late client answers the ref with `unknown_ref`, so the engine must also
    resend the geometry in full (protocol §4.3).
    """

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-test-"))
        import stageloom.blender.engine as engine

        cls.engine = engine

        bpy.ops.mesh.primitive_cube_add(size=2.0)
        cls.obj = bpy.context.object
        cls.obj.name = "Late"

        cls.port = free_port()
        engine.start_server(cls.port)
        time.sleep(0.5)

        bpy.ops.stageloom.add_stage(label="Late")
        cls.stage_a = cls.obj.gh_stack.stages[0]
        bpy.ops.stageloom.add_stage(label="Early")
        cls.stage_b = cls.obj.gh_stack.stages[1]

        cls.report_a = os.path.join(tempfile.gettempdir(), "fake_gh_late_a.json")
        cls.report_b = os.path.join(tempfile.gettempdir(), "fake_gh_late_b.json")
        for path in (cls.report_a, cls.report_b):
            if os.path.exists(path):
                os.remove(path)

        # Only the second stage's client exists; the first stage's request has
        # nobody to receive it.
        cls.fake_b = start_fake(cls.stage_b.key, cls.report_b, port=cls.port)
        pump(seconds=5.0, until=lambda: cls.stage_b.state == "ok")
        cls.fake_a = None

    @classmethod
    def tearDownClass(cls):
        if cls.fake_a is not None:
            stop_fake(cls.fake_a)
        stop_fake(cls.fake_b)
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_request_waits_without_its_client(self):
        self.assertEqual(
            self.stage_a.state,
            "unbound",
            "a stage with no owning session must not be sent to another client",
        )
        self.assertEqual(report_of(self.report_a).get("responses", 0), 0)

    def test_02_late_client_is_answered_without_a_timeout(self):
        self.fake_a = start_fake(self.stage_a.key, self.report_a, port=self.port)
        type(self).fake_a = self.fake_a

        def answered():
            return self.stage_a.state == "ok" and report_of(self.report_a).get("full", 0) >= 1

        self.assertTrue(pump(seconds=10.0, until=answered), "the late client never got the request")
        self.assertEqual(self.stage_a.state, "ok", self.stage_a.error)


class PrefixCostTests(unittest.TestCase):
    """A9 numbers: what one prefix clone evaluation costs per pass."""

    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        self.enterContext(isolate_data_root("stageloom-test-"))

    def _grid(self, nx, ny):
        mesh = bpy.data.meshes.new("grid")
        xs = np.linspace(0.0, 10.0, nx, dtype=np.float32)
        ys = np.linspace(0.0, 10.0, ny, dtype=np.float32)
        gx, gy = np.meshgrid(xs, ys, indexing="ij")
        verts = np.stack(
            [gx.reshape(-1), gy.reshape(-1), np.zeros(nx * ny, dtype=np.float32)], axis=1
        )
        faces = []
        for i in range(nx - 1):
            for j in range(ny - 1):
                a = i * ny + j
                b = a + 1
                c = a + ny
                d = c + 1
                faces.append((a, c, d, b))
        mesh.from_pydata(verts.tolist(), [], faces)
        mesh.update()
        return mesh

    def _measure(self, nx, ny, budget_ms):
        import stageloom.blender.stack as stack_mod

        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete()
        obj = bpy.data.objects.new("perf", self._grid(nx, ny))
        bpy.context.scene.collection.objects.link(obj)
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)

        # A cheap native modifier before the stage forces the clone path.
        mod = obj.modifiers.new("Triangulate", "TRIANGULATE")
        obj.modifiers.active = mod
        bpy.ops.stageloom.add_stage(label="Perf")
        stage = obj.gh_stack.stages[0]
        record = stack_mod.stack_of(obj)

        t0 = time.perf_counter()
        sections, _geom_hash, _attributes, _definitions = engine_request._prefix_sections(obj, record, stage)
        took_ms = (time.perf_counter() - t0) * 1000.0
        tris = (nx - 1) * (ny - 1) * 2
        print(
            "[prefix] %6d tris: prefix eval %.1f ms, %d sections"
            % (tris, took_ms, len(sections))
        )
        self.assertLess(took_ms, budget_ms)
        self.assertTrue(any(name.startswith("mesh.") for name, _, _ in sections))

    def test_10k_triangles(self):
        self._measure(72, 72, 1000)

    def test_100k_triangles(self):
        self._measure(225, 225, 4000)


if __name__ == "__main__":
    unittest.main()
