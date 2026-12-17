"""Layer B: connection sessions, per-stage ownership and late error fencing."""

import asyncio
import threading
import time
import unittest

import bpy
import numpy as np
import websockets

from harness import free_port, isolate_data_root, pump
from stageloom.blender import bridge, server
from stageloom.blender.engine import ENGINE
from stageloom.blender.engine import messages as engine_messages
from stageloom.blender.engine import request as engine_request
from stageloom.core import codec, hashing

NP_DTYPES = {
    "f32": np.float32,
    "i32": np.int32,
    "u32": np.uint32,
    "u8": np.uint8,
}


def wait_for(predicate, seconds=8.0, interval=0.01):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class RawClient(object):
    """One scripted WebSocket client with a background asyncio loop."""

    def __init__(
        self,
        port,
        doc,
        stages,
        caps=None,
        auto_respond=True,
    ):
        self.port = port
        self.doc = doc
        self.hello = {"type": "hello", "doc": doc, "stages": stages}
        if caps is not None:
            self.hello["caps"] = caps
        self.auto_respond = auto_respond
        self.connected = threading.Event()
        self.closed = threading.Event()
        self.received = []
        self.requests = []
        self.errors = []
        self.exception = None
        self._lock = threading.Lock()
        self._held = {}
        self._loop = asyncio.new_event_loop()
        self._ws = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._chat())
        finally:
            self.closed.set()
            self._loop.close()

    async def _chat(self):
        try:
            self._ws = await websockets.connect(
                "ws://127.0.0.1:%d/" % self.port, max_size=None
            )
            await self._ws.send(codec.encode_frame(self.hello))
            self.connected.set()
            async for message in self._ws:
                header, sections = codec.decode_frame(message)
                with self._lock:
                    self.received.append(header)
                    if header.get("type") == "request":
                        self.requests.append((header, sections))
                    elif header.get("type") == "error":
                        self.errors.append(header)
                if header.get("type") == "request" and self.auto_respond:
                    await self._respond(header, sections)
        except websockets.exceptions.ConnectionClosed:
            pass
        except Exception as exc:  # pragma: no cover - surfaced by assertions
            self.exception = exc
        finally:
            self.closed.set()

    async def _respond(self, header, sections):
        stage_key = header.get("stage")
        mode = (header.get("geom") or {}).get("mode")
        if mode == "full":
            entries = []
            for item in header.get("sections") or []:
                name = item.get("name")
                dtype = item.get("dtype")
                values = np.asarray(sections[name], dtype=NP_DTYPES[dtype])
                entries.append((name, dtype, values))
            held = {
                "sections": entries,
                "attributes": header.get("attributes"),
                "definitions": header.get("definitions"),
            }
            if stage_key is not None:
                self._held[stage_key] = held
        held = self._held.get(stage_key) or {
            "sections": [],
            "attributes": None,
            "definitions": None,
        }
        out_sections = held["sections"]
        out_hash = hashing.output_hash(
            [
                (name, codec.section_bytes(name, dtype, values))
                for name, dtype, values in out_sections
            ]
        )
        reply = {
            "type": "response",
            "stage": stage_key,
            "rid": header.get("rid"),
            "out_hash": out_hash,
            "status": "ok",
            "error": None,
            "warnings": [],
        }
        if held["attributes"]:
            reply["attributes"] = held["attributes"]
        if held["definitions"]:
            reply["definitions"] = held["definitions"]
        await self._ws.send(codec.encode_frame(reply, out_sections))

    def send(self, header, sections=None, timeout=3.0):
        frame = codec.encode_frame(header, sections or [])
        future = asyncio.run_coroutine_threadsafe(
            self._ws.send(frame), self._loop
        )
        return future.result(timeout=timeout)

    def snapshot(self):
        with self._lock:
            return (
                list(self.received),
                list(self.requests),
                list(self.errors),
            )

    def stop(self):
        if self._ws is not None and not self._loop.is_closed():
            try:
                future = asyncio.run_coroutine_threadsafe(
                    self._ws.close(), self._loop
                )
                future.result(timeout=2.0)
            except Exception:
                pass
        self._thread.join(timeout=3.0)


def triangle_sections(scale=1.0):
    verts = (
        np.array(
            [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
            dtype=np.float32,
        )
        * scale
    )
    return [
        ("mesh.verts", "f32", verts),
        ("mesh.face_counts", "u32", np.array([3], dtype=np.uint32)),
        ("mesh.face_indices", "u32", np.array([0, 1, 2], dtype=np.uint32)),
    ]


def response_for(stage_key, rid, out_hash, sections):
    header = {
        "type": "response",
        "stage": stage_key,
        "rid": rid,
        "out_hash": out_hash,
        "status": "ok",
        "error": None,
        "warnings": [],
    }
    return header, sections


def decoded_triangle(scale=1.0):
    return {
        name: np.asarray(values)
        for name, _dtype, values in triangle_sections(scale)
    }


def wait_server(port, seconds=5.0):
    if not wait_for(
        lambda: server.SERVER.running and server.SERVER.port == port, seconds
    ):
        raise AssertionError("the server never bound its test port")


def new_stage(label):
    bpy.ops.mesh.primitive_cube_add(size=2.0)
    obj = bpy.context.object
    obj.name = label
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.stageloom.add_stage(label=label)
    return obj, obj.gh_stack.stages[-1]


class DistinctStageRoutingTests(unittest.TestCase):
    """Two live sessions claim distinct keys and stay isolated."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-sessions-routing-"))
        cls.port = free_port()
        import stageloom.blender.engine as engine_mod

        cls.engine = engine_mod
        cls.engine.start_server(cls.port)
        wait_server(cls.port)
        cls.obj_a, cls.stage_a = new_stage("SessionA")
        cls.obj_b, cls.stage_b = new_stage("SessionB")
        cls.client_a = RawClient(
            cls.port,
            "a.gh",
            [{"key": cls.stage_a.key, "enabled": True}],
            caps=[],
        )
        assert cls.client_a.connected.wait(5.0), "client A never connected"
        if not pump(
            seconds=15.0,
            until=lambda: cls.stage_a.state == "ok"
            and len(cls.client_a.snapshot()[1]) >= 1,
        ):
            raise AssertionError("stage A never settled")

    @classmethod
    def tearDownClass(cls):
        cls.client_a.stop()
        stop = getattr(cls, "client_b", None)
        if stop is not None:
            stop.stop()
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_distinct_sessions_route_and_isolate_foreign_frames(self):
        from stageloom.blender import stack as stack_mod
        from stageloom.blender.engine import state as state_mod

        record = stack_mod.stack_of(self.obj_a)
        key_a = (record.stack_id, self.stage_a.key)
        rid = "sha256:awaiting-session-a"
        geom_before = "sha256:geom-a-before"
        applied_before = "sha256:applied-a-before"
        ENGINE.clear_runtimes()
        ENGINE.runtime(*key_a).pending = {rid: time.monotonic() + 30.0}
        ENGINE.runtime(*key_a).sent = (rid, geom_before)
        self.stage_a.rid = rid
        self.stage_a.geom_hash = geom_before
        self.stage_a.applied_out_hash = applied_before
        self.stage_a.error = ""
        state_mod._set_state(self.stage_a, stack_mod.STATE_WAITING)
        ENGINE.verify.discard(key_a)
        ENGINE.dirty.clear()

        # B's accepted hello must not reset A's waiting stage or overwrite A's
        # capability decision. Each session advertises different caps.
        self.client_b = RawClient(
            self.port,
            "b.gh",
            [{"key": self.stage_b.key, "enabled": True}],
            caps=["blocks/2"],
        )
        self.assertTrue(self.client_b.connected.wait(5.0))
        self.assertTrue(
            pump(
                seconds=15.0,
                until=lambda: bridge.stage_owner(self.stage_b.key) is not None
                and self.stage_b.state == "ok",
            ),
            "stage B never settled",
        )
        self.assertEqual(self.stage_a.rid, rid, "B's hello reset A's request id")
        self.assertIn(
            rid,
            ENGINE.pending_of(*key_a),
            "B's hello cleared A's pending wait",
        )
        self.assertEqual(self.stage_a.state, stack_mod.STATE_WAITING)
        self.assertEqual(self.stage_a.geom_hash, geom_before)
        self.assertEqual(self.stage_a.applied_out_hash, applied_before)
        self.assertFalse(
            engine_request._peer_blocks_2(self.stage_a.key),
            "B's blocks/2 capability changed A's request behavior",
        )
        self.assertTrue(
            engine_request._peer_blocks_2(self.stage_b.key),
            "B's own capability decision was lost",
        )
        self.assertIn("a.gh", bridge.state["doc"])
        self.assertIn("b.gh", bridge.state["doc"])
        self.assertEqual(bridge.state["clients"], 2)

        # Foreign response/error/schema from B for A's stage, even carrying
        # A's live pending rid, must be ignored.
        before_params = [
            (param.param_id, param.label) for param in self.stage_a.params
        ]
        foreign_sections = triangle_sections(2.0)
        self.client_b.send(
            {
                "type": "response",
                "stage": self.stage_a.key,
                "rid": rid,
                "out_hash": "sha256:foreign-answer",
                "status": "ok",
                "warnings": [],
            },
            foreign_sections,
        )
        self.client_b.send(
            {
                "type": "error",
                "code": "unknown_stage",
                "stage": self.stage_a.key,
                "rid": rid,
                "message": "foreign error",
            }
        )
        self.client_b.send(
            {
                "type": "error",
                "code": "unknown_ref",
                "stage": self.stage_a.key,
                "rid": rid,
                "message": "foreign unknown_ref",
            }
        )
        self.client_b.send(
            {
                "type": "schema",
                "stage": self.stage_a.key,
                "params": [
                    {
                        "id": "00000000-0000-4000-8000-000000000099",
                        "label": "Foreign",
                        "type": "float",
                        "default": 1.0,
                    }
                ],
            }
        )
        self.assertTrue(
            wait_for(lambda: bridge.INCOMING.qsize() >= 4, seconds=3.0),
            "the foreign frames never reached the incoming queue",
        )
        engine_messages._handle_incoming()
        if not bridge.INCOMING.empty():
            engine_messages._handle_incoming()
        self.assertEqual(self.stage_a.state, stack_mod.STATE_WAITING)
        self.assertEqual(self.stage_a.rid, rid)
        self.assertIn(rid, ENGINE.pending_of(*key_a))
        self.assertEqual(self.stage_a.applied_out_hash, applied_before)
        self.assertEqual(self.stage_a.geom_hash, geom_before)
        self.assertEqual(
            [(param.param_id, param.label) for param in self.stage_a.params],
            before_params,
            "a foreign schema changed A's parameters",
        )
        self.assertNotIn(
            key_a,
            ENGINE.verify,
            "a foreign unknown_ref armed A's resend",
        )

        # A's own client can still answer its request and settle it.
        header, sections = response_for(
            self.stage_a.key, rid, "sha256:applied-a-after", triangle_sections(3.0)
        )
        self.client_a.send(header, sections)
        self.assertTrue(
            pump(
                seconds=10.0,
                until=lambda: self.stage_a.state == "ok"
                and self.stage_a.applied_out_hash != applied_before,
            ),
            "A did not accept its own answer (state=%s error=%r applied=%r pending=%r)"
            % (
                self.stage_a.state,
                self.stage_a.error,
                self.stage_a.applied_out_hash,
                ENGINE.pending_of(*key_a),
            ),
        )
        self.assertNotEqual(
            self.stage_a.applied_out_hash,
            "sha256:foreign-answer",
            "a foreign answer was applied",
        )

        # Every received request was routed only to its owning session.
        _, requests_a, _ = self.client_a.snapshot()
        _, requests_b, _ = self.client_b.snapshot()
        self.assertGreaterEqual(len(requests_a), 1)
        self.assertGreaterEqual(len(requests_b), 1)
        self.assertTrue(
            all(item[0].get("stage") == self.stage_a.key for item in requests_a),
            requests_a,
        )
        self.assertTrue(
            all(item[0].get("stage") == self.stage_b.key for item in requests_b),
            requests_b,
        )


class SendFailureSessionTests(unittest.TestCase):
    """A failed server-side write closes only that socket and its session."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-sessions-send-failure-"))
        cls.port = free_port()
        import stageloom.blender.engine as engine_mod

        cls.engine = engine_mod
        cls.engine.start_server(cls.port)
        wait_server(cls.port)
        cls.obj_a, cls.stage_a = new_stage("SendFailA")
        cls.obj_b, cls.stage_b = new_stage("SendFailB")
        cls.client_a = RawClient(
            cls.port,
            "a-send.gh",
            [{"key": cls.stage_a.key, "enabled": True}],
            caps=[],
        )
        assert cls.client_a.connected.wait(5.0), "client A never connected"
        cls.client_b = RawClient(
            cls.port,
            "b-send.gh",
            [{"key": cls.stage_b.key, "enabled": True}],
            caps=[],
        )
        assert cls.client_b.connected.wait(5.0), "client B never connected"
        if not pump(
            seconds=15.0,
            until=lambda: cls.stage_a.state == "ok"
            and cls.stage_b.state == "ok"
            and bool(cls.stage_a.applied_out_hash)
            and bool(cls.stage_b.applied_out_hash)
            and len(cls.client_a.snapshot()[1]) >= 1
            and len(cls.client_b.snapshot()[1]) >= 1,
        ):
            raise AssertionError("send-failure fixture stages never settled")
        cls.replacement = None

    @classmethod
    def tearDownClass(cls):
        cls.client_a.stop()
        cls.client_b.stop()
        if cls.replacement is not None:
            cls.replacement.stop()
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_failed_send_closes_socket_and_session_only(self):
        sid_a = bridge.stage_owner(self.stage_a.key)
        self.assertIsNotNone(sid_a)
        with server.SERVER._lock:
            ws_a = server.SERVER._sockets.get(sid_a)
        self.assertIsNotNone(ws_a)
        owner_b = bridge.stage_owner(self.stage_b.key)
        self.assertIsNotNone(owner_b)
        b_requests_before = len(self.client_b.snapshot()[1])

        attempts = []

        async def failing_send(frame):
            attempts.append(frame)
            raise OSError("simulated write failure")

        # Keep the real socket and its _on_connect reader healthy/blocked;
        # only the server's next write on this session fails.
        ws_a.send = failing_send
        self.engine.request_again(self.obj_a, self.stage_a)
        self.assertTrue(
            pump(seconds=10.0, until=lambda: bool(attempts)),
            "the failing write was never attempted",
        )
        self.assertTrue(
            self.client_a.closed.wait(5.0),
            "the failed session's socket was not closed",
        )
        self.assertTrue(
            wait_for(
                lambda: bridge.state["clients"] == 1
                and bridge.stage_owner(self.stage_a.key) is None
            ),
            "the failed session did not close cleanly (clients=%r owner=%r)"
            % (bridge.state["clients"], bridge.stage_owner(self.stage_a.key)),
        )
        self.assertFalse(bridge.session_is_open(sid_a))
        self.assertIsNone(bridge.stage_owner(self.stage_a.key))
        with server.SERVER._lock:
            self.assertNotIn(sid_a, server.SERVER._sockets)
            self.assertNotIn(ws_a, server.SERVER._clients)
            self.assertEqual(len(server.SERVER._clients), 1)
        self.assertTrue(server.SERVER.running)
        self.assertEqual(server.SERVER.port, self.port)
        self.assertTrue(
            pump(
                seconds=5.0,
                until=lambda: self.stage_a.state == "disconnected",
            ),
            "the failed session's stage did not become disconnected (state=%s)"
            % self.stage_a.state,
        )

        # The other live session is untouched and still gets answers.
        self.assertEqual(bridge.stage_owner(self.stage_b.key), owner_b)
        self.assertTrue(bridge.state["connected"])
        self.assertTrue(bridge.session_is_open(owner_b))
        self.assertEqual(bridge.state["doc"], "b-send.gh")
        self.engine.request_again(self.obj_b, self.stage_b)
        self.assertTrue(
            pump(
                seconds=10.0,
                until=lambda: len(self.client_b.snapshot()[1])
                > b_requests_before
                and self.stage_b.state == "ok",
            ),
            "the healthy session stopped receiving requests after the failure",
        )

    def test_02_reconnect_can_claim_after_send_failure(self):
        replacement = RawClient(
            self.port,
            "a-replacement.gh",
            [{"key": self.stage_a.key, "enabled": True}],
            caps=[],
        )
        type(self).replacement = replacement
        self.assertTrue(replacement.connected.wait(5.0))
        self.assertTrue(
            pump(
                seconds=15.0,
                until=lambda: self.stage_a.state == "ok"
                and len(replacement.snapshot()[1]) >= 1,
            ),
            "the replacement session could not claim the failed stage "
            "(state=%s owner=%r)"
            % (self.stage_a.state, bridge.stage_owner(self.stage_a.key)),
        )
        self.assertIn("a-replacement.gh", bridge.state["doc"])
        self.assertIn("b-send.gh", bridge.state["doc"])


class DuplicateStageRefusalTests(unittest.TestCase):
    """A second session claiming an owned key is refused; owner survives."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-sessions-duplicate-"))
        cls.port = free_port()
        import stageloom.blender.engine as engine_mod

        cls.engine = engine_mod
        cls.engine.start_server(cls.port)
        wait_server(cls.port)
        cls.obj, cls.stage = new_stage("Owned")
        cls.first = RawClient(
            cls.port,
            "first.gh",
            [{"key": cls.stage.key, "enabled": True}],
            caps=[],
        )
        assert cls.first.connected.wait(5.0), "first client never connected"
        if not pump(
            seconds=15.0,
            until=lambda: cls.stage.state == "ok"
            and len(cls.first.snapshot()[1]) >= 1,
        ):
            raise AssertionError("the owner stage never settled")

    @classmethod
    def tearDownClass(cls):
        cls.first.stop()
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_01_second_claim_is_refused_without_touching_the_owner(self):
        before_state = dict(bridge.state)
        owner_before = bridge.stage_owner(self.stage.key)
        applied_before = self.stage.applied_out_hash
        requests_before = len(self.first.snapshot()[1])

        second = RawClient(
            self.port,
            "second.gh",
            [{"key": self.stage.key, "enabled": True}],
            caps=["blocks/2"],
            auto_respond=False,
        )
        self.assertTrue(second.connected.wait(5.0))
        self.assertTrue(
            second.closed.wait(5.0),
            "the conflicting connection was not closed",
        )
        _, requests_second, errors_second = second.snapshot()
        self.assertTrue(errors_second, "the conflicting hello was not refused")
        refusal = errors_second[-1]
        self.assertEqual(refusal.get("code"), "duplicate_stage")
        self.assertEqual(refusal.get("stage"), self.stage.key)
        self.assertIn(self.stage.key, refusal.get("message", ""))
        self.assertEqual(requests_second, [], "the refused client received a request")

        # The owner's session state is unchanged by the refused hello/close.
        self.assertTrue(wait_for(lambda: bridge.state["clients"] == 1))
        self.assertEqual(bridge.stage_owner(self.stage.key), owner_before)
        self.assertEqual(bridge.state["doc"], "first.gh")
        self.assertEqual(bridge.state["caps"], [])
        self.assertEqual(
            bridge.state["connected_at"],
            before_state["connected_at"],
            "the refused hello changed the owner's connection timestamp",
        )
        self.assertEqual(bridge.state["error"], before_state["error"])
        self.assertEqual(self.stage.applied_out_hash, applied_before)

        # The first client still receives new requests and settles them.
        self.engine.request_again(self.obj, self.stage)
        self.assertTrue(
            pump(
                seconds=15.0,
                until=lambda: len(self.first.snapshot()[1]) > requests_before
                and self.stage.state == "ok",
            ),
            "the owner stopped receiving requests after the refusal",
        )
        second.stop()

    def test_02_reconnect_after_owner_leaves_claims_cleanly(self):
        self.first.stop()
        self.assertTrue(
            wait_for(lambda: bridge.state["clients"] == 0),
            "the owner socket never closed",
        )
        self.assertIsNone(bridge.stage_owner(self.stage.key))
        self.assertTrue(
            pump(
                seconds=5.0,
                until=lambda: self.stage.state == "disconnected",
            ),
            "the closed session's stage did not become disconnected (state=%s)"
            % self.stage.state,
        )
        replacement = RawClient(
            self.port,
            "third.gh",
            [{"key": self.stage.key, "enabled": True}],
            caps=["blocks/2"],
        )
        type(self).replacement = replacement
        try:
            self.assertTrue(replacement.connected.wait(5.0))
            self.assertTrue(
                pump(
                    seconds=15.0,
                    until=lambda: self.stage.state == "ok"
                    and len(replacement.snapshot()[1]) >= 1,
                ),
                "the replacement session could not claim the released stage",
            )
            self.assertIn("third.gh", bridge.state["doc"])
            self.assertEqual(bridge.state["caps"], ["blocks/2"])
            self.assertTrue(engine_request._peer_blocks_2(self.stage.key))
            _, requests, _ = replacement.snapshot()
            self.assertTrue(
                all(item[0].get("stage") == self.stage.key for item in requests)
            )
        finally:
            replacement.stop()
            type(self).replacement = None


class SessionFencingTests(unittest.TestCase):
    """Closed/old session frames cannot apply after a new session claims."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-sessions-fencing-"))
        cls.obj, cls.stage = new_stage("Fenced")
        from stageloom.blender import stack as stack_mod

        cls.stack_mod = stack_mod
        cls.record = stack_mod.stack_of(cls.obj)

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def setUp(self):
        ENGINE.clear_runtimes()
        ENGINE.verify.clear()
        ENGINE.dirty.clear()
        self.stage.state = self.stack_mod.STATE_OK
        self.stage.rid = ""
        self.stage.geom_hash = ""
        self.stage.applied_out_hash = "sha256:before"
        self.stage.error = ""
        bridge.clear_incoming()

    def test_closed_session_frames_are_dropped_and_new_owner_applies(self):
        sid_old = "sid-old-fencing"
        sid_new = "sid-new-fencing"
        self.assertTrue(bridge.session_open(sid_old))
        accepted, conflict = bridge.session_hello(
            sid_old,
            {
                "doc": "old.gh",
                "stages": [{"key": self.stage.key}],
            },
        )
        self.assertTrue(accepted)
        self.assertIsNone(conflict)
        old_rid = "sha256:old-rid"
        self.stage.rid = old_rid
        header, sections = response_for(
            self.stage.key, old_rid, "sha256:old-answer", decoded_triangle(2.0)
        )
        # Queued from the old session, then the session closes before drain.
        bridge.post_incoming(header, sections, sid_old)
        self.assertTrue(bridge.session_close(sid_old))
        bridge.post_incoming(header, sections, sid_old)

        self.assertTrue(bridge.session_open(sid_new))
        accepted, conflict = bridge.session_hello(
            sid_new,
            {
                "doc": "new.gh",
                "stages": [{"key": self.stage.key}],
            },
        )
        self.assertTrue(accepted)
        self.assertIsNone(conflict)
        # Server posts the accepted hello tagged with the new session.
        engine_messages._handle_message(
            {"type": "hello", "doc": "new.gh", "stages": [{"key": self.stage.key}]},
            {},
            sid_new,
        )
        engine_messages._handle_incoming()
        self.assertEqual(
            self.stage.applied_out_hash,
            "sha256:before",
            "a closed session's queued response applied",
        )
        self.assertEqual(self.stage.rid, "", "the new hello did not reset the old rid")
        key = (self.record.stack_id, self.stage.key)
        ENGINE.verify.discard(key)

        # A late response/error from the old session cannot touch the new wait
        # even when it guesses the new rid.
        new_rid = "sha256:new-rid"
        ENGINE.runtime(*key).pending = {new_rid: time.monotonic()}
        self.stage.rid = new_rid
        self.stage.state = self.stack_mod.STATE_WAITING
        late_header, late_sections = response_for(
            self.stage.key, new_rid, "sha256:late-answer", decoded_triangle(4.0)
        )
        bridge.post_incoming(late_header, late_sections, sid_old)
        bridge.post_incoming(
            {
                "type": "error",
                "code": "unknown_ref",
                "stage": self.stage.key,
                "rid": new_rid,
                "message": "late old refusal",
            },
            {},
            sid_old,
        )
        engine_messages._handle_incoming()
        self.assertIn(new_rid, ENGINE.pending_of(*key))
        self.assertEqual(self.stage.state, self.stack_mod.STATE_WAITING)
        self.assertEqual(self.stage.applied_out_hash, "sha256:before")
        self.assertNotIn(key, ENGINE.verify)

        # The current owner's answer applies normally.
        good_header, good_sections = response_for(
            self.stage.key,
            new_rid,
            "sha256:new-answer",
            decoded_triangle(1.5),
        )
        bridge.post_incoming(good_header, good_sections, sid_new)
        engine_messages._handle_incoming()
        self.assertEqual(self.stage.state, self.stack_mod.STATE_OK)
        self.assertEqual(self.stage.applied_out_hash, "sha256:new-answer")
        bridge.session_close(sid_new)


class LateStandaloneErrorTests(unittest.TestCase):
    """Standalone errors only act on an actually outstanding request."""

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-late-error-"))
        cls.obj, cls.stage = new_stage("LateError")
        from stageloom.blender import stack as stack_mod

        cls.stack_mod = stack_mod
        cls.record = stack_mod.stack_of(cls.obj)

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def setUp(self):
        ENGINE.clear_runtimes()
        ENGINE.verify.clear()
        ENGINE.dirty.clear()
        key = (self.record.stack_id, self.stage.key)
        ENGINE.runtime(*key).sent = ("sha256:old-rid", "sha256:geom")
        self.stage.state = self.stack_mod.STATE_OK
        self.stage.rid = "sha256:old-rid"
        self.stage.geom_hash = "sha256:geom"
        self.stage.applied_out_hash = "sha256:applied"
        self.stage.error = ""

    def _assert_untouched(self):
        key = (self.record.stack_id, self.stage.key)
        row = ENGINE.peek_runtime(*key)
        self.assertEqual(self.stage.state, self.stack_mod.STATE_OK)
        self.assertEqual(self.stage.rid, "sha256:old-rid")
        self.assertEqual(self.stage.geom_hash, "sha256:geom")
        self.assertEqual(self.stage.applied_out_hash, "sha256:applied")
        self.assertEqual(self.stage.error, "")
        self.assertEqual(ENGINE.pending_of(*key), {})
        self.assertEqual(row.sent, ("sha256:old-rid", "sha256:geom"))
        self.assertNotIn(key, ENGINE.verify)
        self.assertNotIn(self.obj.name, ENGINE.dirty)

    def test_late_standalone_errors_do_not_overwrite_an_applied_stage(self):
        cases = (
            {
                "type": "error",
                "code": "unknown_stage",
                "stage": self.stage.key,
                "rid": "sha256:old-rid",
                "message": "late matching error",
            },
            {
                "type": "error",
                "code": "unknown_stage",
                "stage": self.stage.key,
                "message": "late no-rid error",
            },
            {
                "type": "error",
                "code": "unknown_ref",
                "stage": self.stage.key,
                "rid": "sha256:old-rid",
                "message": "late matching unknown_ref",
            },
            {
                "type": "error",
                "code": "unknown_ref",
                "stage": self.stage.key,
                "message": "late no-rid unknown_ref",
            },
        )
        for header in cases:
            bridge.post_incoming(header, {})
            engine_messages._handle_incoming()
            self._assert_untouched()

    def test_a_matching_outstanding_standalone_error_still_acts(self):
        key = (self.record.stack_id, self.stage.key)
        rid = "sha256:live-error"
        ENGINE.runtime(*key).pending = {rid: time.monotonic()}
        self.stage.rid = rid
        self.stage.state = self.stack_mod.STATE_WAITING
        bridge.post_incoming(
            {
                "type": "error",
                "code": "unknown_stage",
                "stage": self.stage.key,
                "rid": rid,
                "message": "current failure",
            },
            {},
        )
        engine_messages._handle_incoming()
        self.assertEqual(self.stage.state, self.stack_mod.STATE_ERROR)
        self.assertIn("unknown_stage", self.stage.error)
        self.assertEqual(ENGINE.pending_of(*key), {})

    def test_a_matching_outstanding_unknown_ref_still_resends(self):
        key = (self.record.stack_id, self.stage.key)
        rid = "sha256:live-refusal"
        ENGINE.runtime(*key).pending = {rid: time.monotonic()}
        self.stage.rid = rid
        self.stage.state = self.stack_mod.STATE_WAITING
        bridge.post_incoming(
            {
                "type": "error",
                "code": "unknown_ref",
                "stage": self.stage.key,
                "rid": rid,
                "message": "current refusal",
            },
            {},
        )
        engine_messages._handle_incoming()
        self.assertIn(key, ENGINE.verify)
        self.assertEqual(self.stage.geom_hash, "")
        self.assertEqual(self.stage.state, self.stack_mod.STATE_IDLE)


if __name__ == "__main__":
    unittest.main()
