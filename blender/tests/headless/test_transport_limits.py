"""Layer B: transport and admission limits for memory safety (issue 12).

The server enforces the protocol message cap at the WebSocket transport,
keeps the codec's header cap, bounds both incoming and outgoing queues by
item count and bytes, and decodes sections into compact stdlib arrays.
"""

import array
import asyncio
import queue
import struct
import threading
import time
import unittest
from unittest import mock

import bpy
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from harness import free_port, isolate_data_root
from stageloom.blender import bridge, server
from stageloom.core import codec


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


def close_code(exc):
    for name in ("rcvd", "sent"):
        close = getattr(exc, name, None)
        if close is not None:
            return close.code
    return None


class IncomingQueueBudgetTests(unittest.TestCase):
    """The bridge queue admits by item count and byte budget, and releases both."""

    def setUp(self):
        bridge.clear_incoming()

    def tearDown(self):
        bridge.clear_incoming()

    def test_item_budget_refuses_then_recovers_after_drain(self):
        header = {"type": "schema", "stage": "s", "params": []}
        with mock.patch.object(bridge, "INCOMING_MAX_ITEMS", 2), mock.patch.object(
            bridge, "INCOMING_MAX_BYTES", 1 << 20
        ):
            self.assertTrue(bridge.try_post_incoming(header, {}))
            self.assertTrue(bridge.try_post_incoming(header, {}))
            self.assertFalse(bridge.try_post_incoming(header, {}))
            items, nbytes = bridge.incoming_usage()
            self.assertEqual(items, 2)
            self.assertGreater(nbytes, 0)
            self.assertEqual(len(bridge.drain_incoming()), 2)
            self.assertEqual(bridge.incoming_usage(), (0, 0))
            self.assertTrue(bridge.try_post_incoming(header, {}))

    def test_byte_budget_refuses_and_releases_on_get_and_clear(self):
        values = array.array("f", [float(i) for i in range(16)])
        sections = {"mesh.verts": values}
        header = {
            "type": "response",
            "stage": "s",
            "sections": [
                {"name": "mesh.verts", "dtype": "f32", "shape": [16], "bytes": 64}
            ],
        }
        size = bridge.incoming_size(header, sections)
        self.assertGreaterEqual(size, 64)
        with mock.patch.object(bridge, "INCOMING_MAX_ITEMS", 10), mock.patch.object(
            bridge, "INCOMING_MAX_BYTES", size * 2 - 1
        ):
            self.assertTrue(bridge.post_incoming(header, sections))
            self.assertFalse(bridge.post_incoming(header, sections))
            self.assertEqual(bridge.INCOMING.buffered_bytes, size)
            item = bridge.INCOMING.get(timeout=0.2)
            self.assertEqual(item[0], header)
            self.assertEqual(list(item[1]["mesh.verts"]), list(values))
            self.assertEqual(bridge.incoming_usage(), (0, 0))
            self.assertTrue(bridge.post_incoming(header, sections))
            self.assertEqual(bridge.clear_incoming(), 1)
            self.assertEqual(bridge.incoming_usage(), (0, 0))

    def test_empty_queue_admits_one_legal_frame_over_the_steady_budget(self):
        header = {"type": "response", "stage": "s", "sections": [
            {"name": "mesh.verts", "dtype": "f32", "shape": [24], "bytes": 96}
        ]}
        values = {"mesh.verts": array.array("f", [0.0] * 24)}
        with mock.patch.object(bridge, "INCOMING_MAX_BYTES", 64):
            self.assertTrue(bridge.try_post_incoming(header, values))
            self.assertFalse(bridge.try_post_incoming(header, values))
            bridge.clear_incoming()
            self.assertEqual(bridge.incoming_usage(), (0, 0))
            self.assertTrue(bridge.try_post_incoming(header, values))
            bridge.clear_incoming()

    def test_playback_get_and_drain_keep_accounting_balanced(self):
        header = {"type": "error", "code": "x", "message": "m"}
        self.assertTrue(bridge.post_incoming(header, {}))
        self.assertTrue(bridge.post_incoming(header, {}, "sid"))
        self.assertEqual(bridge.INCOMING.qsize(), 2)
        self.assertGreater(bridge.INCOMING.buffered_bytes, 0)
        bridge.INCOMING.get(timeout=0.2)
        bridge.INCOMING.get(timeout=0.2)
        self.assertEqual(bridge.incoming_usage(), (0, 0))
        with self.assertRaises(queue.Empty):
            bridge.INCOMING.get(timeout=0.01)


class OutgoingQueueBudgetTests(unittest.TestCase):
    """The loop-side send queue refuses at either cap and releases bytes on get."""

    def test_item_and_byte_caps_and_get_accounting(self):
        queue = server._SendQueue(max_items=2, max_bytes=10)
        self.assertTrue(queue.try_put(1, "s", b"1234"))
        self.assertTrue(queue.try_put(1, "s", b"5678"))
        self.assertFalse(queue.try_put(1, "s", b"9"))
        self.assertEqual(queue.usage(), (2, 8))
        sid, stage_key, frame = queue.get_nowait()
        self.assertEqual((sid, stage_key, frame), (1, "s", b"1234"))
        self.assertEqual(queue.usage(), (1, 4))
        self.assertTrue(queue.try_put(1, "s", b"abcdef"))
        self.assertEqual(queue.buffered_bytes, 10)
        self.assertFalse(queue.try_put(1, "s", b"x"))
        queue.get_nowait()
        queue.get_nowait()
        self.assertEqual(queue.usage(), (0, 0))

        byte_queue = server._SendQueue(max_items=10, max_bytes=8)
        self.assertTrue(byte_queue.try_put(1, "s", b"12345"))
        self.assertFalse(byte_queue.try_put(1, "s", b"6789"))
        self.assertEqual(byte_queue.usage(), (1, 5))
        byte_queue.get_nowait()
        self.assertEqual(byte_queue.usage(), (0, 0))

        # The default-budget queue still admits one frame larger than the
        # steady byte budget when it is the only queued frame (protocol cap).
        with mock.patch.object(server, "SEND_QUEUE_MAX_BYTES", 8):
            queue = server._SendQueue(max_items=10)
            frame = b"x" * 64
            self.assertTrue(queue.try_put(1, "s", frame))
            self.assertFalse(queue.try_put(1, "s", b"y"))
            queue.get_nowait()
            self.assertEqual(queue.usage(), (0, 0))


class TransportServerTests(unittest.TestCase):
    """End-to-end transport caps and queue admission on a live server."""

    MESSAGE_CAP = 2048

    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")
        cls.enterClassContext(isolate_data_root("stageloom-transport-limits-"))
        cls.port = free_port()
        import stageloom.blender.engine as engine_mod

        cls.engine = engine_mod
        # The server captures max_size when it enters serve(); start with a
        # small protocol cap so the test can send an oversized frame cheaply.
        original_cap = codec.MAX_MESSAGE_BYTES
        codec.MAX_MESSAGE_BYTES = cls.MESSAGE_CAP
        try:
            cls.engine.start_server(cls.port)
            wait_server(cls.port)
        finally:
            codec.MAX_MESSAGE_BYTES = original_cap

    @classmethod
    def tearDownClass(cls):
        server.SERVER.stop()
        bpy.ops.preferences.addon_disable(module="stageloom")

    def setUp(self):
        self.assertTrue(
            wait_for(lambda: bridge.state["clients"] == 0, seconds=3.0),
            "a previous test's session did not close",
        )
        bridge.clear_incoming()

    def tearDown(self):
        bridge.clear_incoming()

    def _connect(self):
        return connect(
            "ws://127.0.0.1:%d/" % self.port,
            max_size=None,
            open_timeout=3.0,
            close_timeout=1.0,
        )

    def _hello(self, client, doc, stages=()):
        client.send(
            codec.encode_frame(
                {
                    "type": "hello",
                    "doc": doc,
                    "stages": [{"key": key} for key in stages],
                }
            )
        )

    def test_oversized_message_is_closed_by_transport_without_buffering(self):
        client = self._connect()
        try:
            frame = codec.encode_frame(
                {"type": "schema", "stage": "s"},
                [("payload", "u8", array.array("B", b"x" * (self.MESSAGE_CAP * 2)))],
            )
            self.assertGreater(len(frame), self.MESSAGE_CAP)
            client.send(frame)
            with self.assertRaises(ConnectionClosed) as ctx:
                while True:
                    client.recv(timeout=3.0)
            self.assertEqual(
                close_code(ctx.exception),
                1009,
                "oversized message did not close with WebSocket 1009",
            )
        finally:
            try:
                client.close()
            except Exception:
                pass
        self.assertTrue(
            wait_for(lambda: bridge.state["clients"] == 0, seconds=3.0),
            "the oversized connection's session was not cleaned up",
        )
        self.assertEqual(bridge.INCOMING.qsize(), 0)
        self.assertTrue(server.SERVER.running, "the listener did not survive")

        # A normal client can still connect and have frames admitted.
        healthy = self._connect()
        try:
            self._hello(healthy, "healthy.gh")
            self.assertTrue(
                wait_for(lambda: bridge.INCOMING.qsize() >= 1, seconds=3.0),
                "the listener stopped admitting after an oversized message",
            )
        finally:
            healthy.close()
        self.assertTrue(wait_for(lambda: bridge.state["clients"] == 0, seconds=3.0))

    def test_header_cap_still_answers_too_large_and_drops_frame(self):
        client = self._connect()
        try:
            self._hello(client, "header.gh")
            self.assertTrue(
                wait_for(lambda: bridge.INCOMING.qsize() >= 1, seconds=3.0)
            )
            bridge.clear_incoming()

            head = b'{"pad":"' + b"x" * 600 + b'","stage":"s","type":"schema","v":2}'
            frame = struct.pack("<I", len(head)) + head
            self.assertLess(len(frame), self.MESSAGE_CAP)
            original = codec.MAX_HEADER_BYTES
            # Above the header cap under test, but large enough that the
            # protocol's own error header still encodes inside it.
            codec.MAX_HEADER_BYTES = 256
            try:
                client.send(frame)
                reply = client.recv(timeout=3.0)
            finally:
                codec.MAX_HEADER_BYTES = original
            header, _sections = codec.decode_frame(reply)
            self.assertEqual(header.get("type"), "error")
            self.assertEqual(header.get("code"), "too_large")
            self.assertEqual(
                bridge.INCOMING.qsize(),
                0,
                "a header-over-cap frame was queued instead of dropped",
            )

            # The connection still carries valid frames after the refusal.
            self._hello(client, "header-again.gh")
            self.assertTrue(
                wait_for(lambda: bridge.INCOMING.qsize() >= 1, seconds=3.0)
            )
        finally:
            client.close()
        self.assertTrue(wait_for(lambda: bridge.state["clients"] == 0, seconds=3.0))

    def test_incoming_queue_overflow_closes_only_offending_session(self):
        peer = self._connect()
        flooder = self._connect()
        try:
            self._hello(peer, "peer.gh", ["peer-key"])
            self.assertTrue(
                wait_for(
                    lambda: bridge.stage_owner("peer-key") is not None
                    and bridge.INCOMING.qsize() >= 1,
                    seconds=3.0,
                )
            )
            peer_sid = bridge.stage_owner("peer-key")
            bridge.clear_incoming()

            frame = codec.encode_frame(
                {"type": "error", "code": "x", "stage": "peer-key", "message": "m"}
            )
            with mock.patch.object(bridge, "INCOMING_MAX_ITEMS", 2), mock.patch.object(
                bridge, "INCOMING_MAX_BYTES", 1 << 20
            ):
                flooder.send(frame)
                flooder.send(frame)
                self.assertTrue(
                    wait_for(lambda: bridge.INCOMING.qsize() == 2, seconds=3.0),
                    "the first two frames were not admitted",
                )
                flooder.send(frame)
                reply = flooder.recv(timeout=3.0)
                header, _sections = codec.decode_frame(reply)
                self.assertEqual(header.get("type"), "error")
                self.assertEqual(header.get("code"), "too_large")
                with self.assertRaises(ConnectionClosed):
                    while True:
                        flooder.recv(timeout=3.0)
                self.assertEqual(bridge.INCOMING.qsize(), 2)
                self.assertLessEqual(
                    bridge.INCOMING.buffered_bytes, 1 << 20
                )

            self.assertTrue(
                wait_for(
                    lambda: bridge.state["clients"] == 1
                    and bridge.session_is_open(peer_sid)
                    and bridge.stage_owner("peer-key") == peer_sid,
                    seconds=3.0,
                ),
                "the overflow closed or changed the unrelated peer session",
            )
            bridge.clear_incoming()
            peer.send(
                codec.encode_frame(
                    {"type": "error", "code": "x", "stage": "peer-key", "message": "m"}
                )
            )
            self.assertTrue(
                wait_for(lambda: bridge.INCOMING.qsize() == 1, seconds=3.0),
                "the surviving peer could not submit after the overflow",
            )
        finally:
            try:
                flooder.close()
            except Exception:
                pass
            try:
                peer.close()
            except Exception:
                pass
        self.assertTrue(wait_for(lambda: bridge.state["clients"] == 0, seconds=3.0))

    def test_incoming_byte_budget_closes_connection_without_admitting(self):
        client = self._connect()
        try:
            # One queued frame makes the next frame subject to the steady byte
            # budget (an empty queue may admit one up-to-cap frame).
            client.send(
                codec.encode_frame(
                    {"type": "error", "code": "x", "message": "queued"}
                )
            )
            self.assertTrue(
                wait_for(lambda: bridge.INCOMING.qsize() == 1, seconds=3.0)
            )
            held = bridge.INCOMING.buffered_bytes
            payload = array.array("B", b"x" * 512)
            frame = codec.encode_frame(
                {"type": "response", "stage": "s"}, [("x", "u8", payload)]
            )
            with mock.patch.object(bridge, "INCOMING_MAX_ITEMS", 10), mock.patch.object(
                bridge, "INCOMING_MAX_BYTES", held + 128
            ):
                client.send(frame)
                reply = client.recv(timeout=3.0)
                header, _sections = codec.decode_frame(reply)
                self.assertEqual(header.get("code"), "too_large")
                self.assertEqual(bridge.INCOMING.qsize(), 1)
                self.assertEqual(bridge.INCOMING.buffered_bytes, held)
                bridge.clear_incoming()
        finally:
            try:
                client.close()
            except Exception:
                pass
        self.assertTrue(wait_for(lambda: bridge.state["clients"] == 0, seconds=3.0))

    def test_outgoing_queue_refusal_preserves_send_decision_semantics(self):
        client = self._connect()
        release = asyncio.Event()
        entered = threading.Event()
        try:
            self._hello(client, "stall.gh", ["stall-key"])
            self.assertTrue(
                wait_for(
                    lambda: bridge.stage_owner("stall-key") is not None, seconds=3.0
                )
            )
            sid = bridge.stage_owner("stall-key")
            with server.SERVER._lock:
                ws = server.SERVER._sockets[sid]
            original_send = ws.send

            async def stalled_send(frame):
                entered.set()
                await release.wait()

            ws.send = stalled_send
            frame = codec.encode_frame(
                {
                    "type": "request",
                    "stage": "stall-key",
                    "rid": "sha256:stall",
                    "nonce": 0,
                    "params": {},
                    "geom": {"mode": "ref", "hash": "sha256:g"},
                }
            )
            try:
                with mock.patch.object(server, "SEND_QUEUE_MAX_ITEMS", 2), mock.patch.object(
                    server, "SEND_QUEUE_MAX_BYTES", 1 << 20
                ):
                    self.assertTrue(server.SERVER.send(frame))
                    self.assertTrue(
                        entered.wait(3.0), "the sender never picked up the frame"
                    )
                    self.assertTrue(server.SERVER.send(frame))
                    self.assertTrue(server.SERVER.send(frame))
                    self.assertFalse(
                        server.SERVER.send(frame),
                        "a full outgoing queue accepted another frame",
                    )
                    items, nbytes = server.SERVER._send_queue.usage()
                    self.assertEqual(items, 2)
                    self.assertLessEqual(nbytes, 2 * len(frame))
            finally:
                loop = server.SERVER._loop
                if loop is not None:
                    try:
                        loop.call_soon_threadsafe(release.set)
                    except RuntimeError:
                        pass
                wait_for(
                    lambda: server.SERVER._send_queue is None
                    or server.SERVER._send_queue.qsize() == 0,
                    seconds=3.0,
                )
                ws.send = original_send
        finally:
            try:
                release.set()
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass
        self.assertTrue(wait_for(lambda: bridge.state["clients"] == 0, seconds=3.0))
        self.assertTrue(wait_for(lambda: bridge.stage_owner("stall-key") is None, seconds=3.0))


if __name__ == "__main__":
    unittest.main()
