"""Version handshake, compatibility policy and mismatch reporting (protocol §4.1, §4.7, §8)."""

import asyncio
import json
import struct
import threading
import time
import types
import unittest

import bpy
import websockets

from harness import free_port, isolate_data_root
from stageloom.blender import bridge, server
from stageloom.core import APP_VERSION, CAP_HANDSHAKE_1, compat


def wait_for(predicate, seconds=8.0, interval=0.01):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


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


class HandshakeClient(object):
    """One scripted WebSocket client that records headers and closes."""

    def __init__(self, port, hello=None, raw_version=None):
        self.port = port
        self.hello = hello
        self.raw_version = raw_version
        self.connected = threading.Event()
        self.closed = threading.Event()
        self.received = []
        self.exception = None
        self._lock = threading.Lock()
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
        from stageloom.core import codec

        try:
            self._ws = await websockets.connect(
                "ws://127.0.0.1:%d/" % self.port, max_size=None
            )
            if self.raw_version is not None:
                header = {
                    "type": "hello",
                    "v": self.raw_version,
                    "doc": "raw.gh",
                    "stages": [],
                }
                raw = json.dumps(header, separators=(",", ":")).encode("utf-8")
                await self._ws.send(struct.pack("<I", len(raw)) + raw)
            else:
                await self._ws.send(codec.encode_frame(self.hello))
            self.connected.set()
            async for message in self._ws:
                header, _sections = codec.decode_frame(message)
                with self._lock:
                    self.received.append(header)
        except websockets.exceptions.ConnectionClosed:
            pass
        except Exception as exc:  # pragma: no cover - surfaced by assertions
            self.exception = exc
        finally:
            self.closed.set()

    def snapshot(self):
        with self._lock:
            return list(self.received)

    def headers_of(self, mtype):
        return [h for h in self.snapshot() if h.get("type") == mtype]

    def stop(self):
        if (
            self._ws is not None
            and not self.closed.is_set()
            and not self._loop.is_closed()
        ):
            coro = self._ws.close()
            try:
                future = asyncio.run_coroutine_threadsafe(coro, self._loop)
                future.result(timeout=2.0)
            except Exception:
                coro.close()
        self._thread.join(timeout=3.0)


def hello(doc="handshake.gh", stages=(), caps=None, app=None, client=None):
    header = {
        "type": "hello",
        "doc": doc,
        "doc_units": "Meters",
        "stages": [{"key": key, "enabled": True} for key in stages],
    }
    if caps is not None:
        header["caps"] = list(caps)
    if app is not None:
        header["app"] = app
    if client is not None:
        header["client"] = client
    return header


class VersionHandshakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-handshake-"))
        cls.port = free_port()
        import stageloom.blender.engine as engine_mod

        cls.engine = engine_mod
        cls.engine.start_server(cls.port)
        wait_server(cls.port)
        cls.obj_a, cls.stage_a = new_stage("HandshakeA")
        cls.obj_b, cls.stage_b = new_stage("HandshakeB")

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def _new_client(self, **kwargs):
        client = HandshakeClient(self.port, **kwargs)
        self.addCleanup(client.stop)
        self.assertTrue(client.connected.wait(5.0), "client never connected")
        return client

    def test_01_same_version_connects_silently_and_gets_welcome(self):
        client = self._new_client(
            hello=hello(
                stages=[self.stage_a.key],
                caps=[CAP_HANDSHAKE_1],
                app=APP_VERSION,
                client="Stageloom " + APP_VERSION,
            )
        )
        self.assertTrue(
            wait_for(lambda: bool(client.headers_of("welcome"))),
            "compatible handshake received no welcome: %r" % (client.snapshot(),),
        )
        welcome = client.headers_of("welcome")[-1]
        self.assertEqual(welcome.get("app"), APP_VERSION)
        self.assertEqual(welcome.get("v"), 1)
        self.assertFalse(client.headers_of("error"))
        self.assertTrue(
            wait_for(
                lambda: bridge.stage_owner(self.stage_a.key) is not None
                and bridge.state["connected"]
            ),
            "compatible hello did not claim the stage",
        )
        self.assertEqual(bridge.state["version_warning"], "")
        self.assertEqual(bridge.state["version_error"], "")
        self.assertIsNone(client.exception)

    def test_02_newer_peer_connects_forward_compatibly_with_warning(self):
        peer = "9.9.9"
        self.assertEqual(compat.evaluate(APP_VERSION, peer).outcome, "forward")
        client = self._new_client(
            hello=hello(
                stages=[self.stage_b.key],
                caps=[CAP_HANDSHAKE_1],
                app=peer,
            )
        )
        self.assertTrue(wait_for(lambda: bool(client.headers_of("welcome"))))
        self.assertFalse(client.headers_of("error"))
        self.assertTrue(
            wait_for(lambda: bridge.stage_owner(self.stage_b.key) is not None)
        )
        warning = bridge.state["version_warning"]
        self.assertIn("newer than add-on", warning)
        self.assertIn("behavior may differ", warning)
        self.assertEqual(bridge.state["version_error"], "")
        self.assertTrue(
            wait_for(lambda: bridge.state["clients"] == 1),
            "forward peer's session was not the only live session",
        )

    def test_03_older_peer_window_and_refusal(self):
        floor = compat.floor_version(APP_VERSION)
        self.assertEqual(compat.evaluate(APP_VERSION, floor).outcome, "backward")
        client = self._new_client(
            hello=hello(
                stages=[self.stage_a.key],
                caps=[CAP_HANDSHAKE_1],
                app=floor,
            )
        )
        self.assertTrue(wait_for(lambda: bool(client.headers_of("welcome"))))
        self.assertTrue(
            wait_for(lambda: bridge.stage_owner(self.stage_a.key) is not None)
        )
        self.assertIn("older than add-on", bridge.state["version_warning"])
        self.assertIn("within 2 minor versions", bridge.state["version_warning"])
        # Release the stage so the refused session below is not a duplicate claim.
        client.stop()
        self.assertTrue(wait_for(lambda: bridge.stage_owner(self.stage_a.key) is None))

        refused = self._new_client(
            hello=hello(
                stages=[self.stage_a.key],
                caps=[CAP_HANDSHAKE_1],
                app="0.0.0",
            )
        )
        self.assertTrue(
            refused.closed.wait(5.0), "incompatible peer was not closed"
        )
        errors = refused.headers_of("error")
        self.assertTrue(errors, "incompatible hello was not refused")
        self.assertEqual(errors[-1].get("code"), "version_mismatch")
        self.assertIn("too old", errors[-1].get("message", ""))
        self.assertFalse(refused.headers_of("welcome"))
        self.assertIsNone(bridge.stage_owner(self.stage_a.key))
        self.assertIn("too old", bridge.state["version_error"])
        self.assertEqual(bridge.state["version_warning"], "")

    def test_04_malformed_or_missing_app_is_refused(self):
        for header in (
            hello(stages=[self.stage_a.key], caps=[CAP_HANDSHAKE_1]),
            hello(stages=[self.stage_a.key], caps=[CAP_HANDSHAKE_1], app="v0.8.2"),
        ):
            with self.subTest(app=header.get("app")):
                client = self._new_client(hello=header)
                self.assertTrue(client.closed.wait(5.0))
                errors = client.headers_of("error")
                self.assertEqual(errors[-1].get("code"), "version_mismatch")
                self.assertIn("invalid app version", errors[-1].get("message", ""))
                self.assertIn("expected MAJOR.MINOR.PATCH", bridge.state["version_error"])
                self.assertIsNone(bridge.stage_owner(self.stage_a.key))

    def test_05_legacy_peer_connects_with_warning_and_no_welcome(self):
        client = self._new_client(
            hello=hello(
                stages=[self.stage_a.key],
                client="Stageloom 0.1.0",
            )
        )
        self.assertTrue(
            wait_for(lambda: bridge.stage_owner(self.stage_a.key) is not None),
            "legacy hello did not claim the stage",
        )
        self.assertFalse(client.headers_of("error"))
        self.assertFalse(client.headers_of("welcome"))
        self.assertIn("did not advertise handshake/1", bridge.state["version_warning"])
        self.assertIn("legacy peer", bridge.state["version_warning"])
        self.assertIn("behavior may differ", bridge.state["version_warning"])
        client.stop()
        self.assertTrue(wait_for(lambda: bridge.stage_owner(self.stage_a.key) is None))

    def test_06_wire_version_mismatch_is_refused_and_reported(self):
        client = self._new_client(raw_version=2)
        self.assertTrue(client.closed.wait(5.0))
        errors = client.headers_of("error")
        self.assertTrue(errors, "wrong protocol version got no error")
        self.assertEqual(errors[-1].get("code"), "proto_mismatch")
        self.assertTrue(
            wait_for(
                lambda: "protocol version mismatch"
                in bridge.state.get("version_error", "")
            ),
            "panel lacks the protocol mismatch: %r"
            % (bridge.state.get("version_error"),),
        )

    def test_07_existing_owner_survives_an_incompatible_session(self):
        owner = self._new_client(
            hello=hello(
                stages=[self.stage_a.key],
                caps=[CAP_HANDSHAKE_1],
                app=APP_VERSION,
            )
        )
        self.assertTrue(
            wait_for(lambda: bridge.stage_owner(self.stage_a.key) is not None)
        )
        owner_sid = bridge.stage_owner(self.stage_a.key)
        before = (bridge.state["doc"], bridge.state["connected_at"])
        bad = self._new_client(
            hello=hello(
                doc="bad.gh",
                stages=[self.stage_a.key],
                caps=[CAP_HANDSHAKE_1],
                app="0.0.0",
            )
        )
        self.assertTrue(bad.closed.wait(5.0))
        self.assertEqual(bad.headers_of("error")[-1].get("code"), "version_mismatch")
        self.assertTrue(wait_for(lambda: bridge.state["clients"] == 1))
        self.assertEqual(bridge.stage_owner(self.stage_a.key), owner_sid)
        self.assertEqual((bridge.state["doc"], bridge.state["connected_at"]), before)
        self.assertIn("too old", bridge.state["version_error"])
        self.assertFalse(owner.closed.is_set(), "the owner's socket was closed")
        self.assertFalse(owner.headers_of("error"))


class VersionPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        from stageloom.blender import ui

        cls.ui = ui

    @classmethod
    def tearDownClass(cls):
        bpy.ops.preferences.addon_disable(module="stageloom")

    def test_warning_and_error_draw_in_the_connection_box(self):
        class Layout(object):
            def __init__(self):
                self.labels = []

            def box(self):
                return self

            def row(self):
                return self

            def label(self, text="", icon=None):
                self.labels.append(text)

            def operator(self, *args, **kwargs):
                return types.SimpleNamespace(index=-1)

        old_warning = bridge.state.get("version_warning", "")
        old_error = bridge.state.get("version_error", "")
        bridge.state["version_warning"] = "warning: plugin is older; behavior may differ"
        bridge.state["version_error"] = "mismatch: plugin 0.0.0 is too old"
        try:
            layout = Layout()
            holder = types.SimpleNamespace(layout=layout)
            self.ui.STAGELOOM_PT_panel.draw.__get__(holder)(
                types.SimpleNamespace(object=None)
            )
            self.assertIn(
                "warning: plugin is older; behavior may differ", layout.labels
            )
            self.assertIn("mismatch: plugin 0.0.0 is too old", layout.labels)
        finally:
            bridge.state["version_warning"] = old_warning
            bridge.state["version_error"] = old_error


if __name__ == "__main__":
    unittest.main()
