"""WebSocket server on a background thread.

The dependency is the official pure-Python `websockets` wheel the extension
declares (Blender installs it into the extension's `_libs` on `sys.path`; the
development install places the same package where Blender already looks). No
code here manipulates `sys.path` — the Add-on Guidelines forbid it. The server
runs its own asyncio loop on a plain thread; the main thread talks to it only
through the bridge queues. The socket thread never touches bpy: the one bpy
read, the online-access gate, happens in `start()` on the caller's thread.
"""

import asyncio
import concurrent.futures
import threading

import bpy

from ..core import codec, compat
from . import bridge, prefs

# How long the main thread waits for the loop to make the enqueue decision.
# It is a round trip to a thread that is already running, not a network wait;
# the cap only keeps a wedged loop from freezing the frame handler.
SEND_DECISION_TIMEOUT = 0.2
# How long stop() waits for the socket thread. The thread is daemon and gets a
# wake-up on its own loop, so a healthy stop finishes in milliseconds. The cap
# is only the fallback for a loop wedged in code the stop event cannot reach;
# the old unconditional 3 s join blocked the UI for the full cap in that case.
STOP_JOIN_TIMEOUT = 1.0
# How long start() waits for the loop to acknowledge bind/first-listen. Bind is
# loopback-local, so a healthy start settles in milliseconds; the cap keeps a
# wedged loop from freezing the Start operator or add-on registration.
STARTUP_TIMEOUT = 2.0
# A failed send closes only that connection. Bound its close handshake so one
# unresponsive peer cannot stall sends for the other sessions; on timeout the
# transport is aborted so the receive handler exits and runs its normal cleanup.
SEND_FAILURE_CLOSE_TIMEOUT = 2.0
# Outgoing queue admission budgets. A stalled socket can leave one frame in
# the sender's write and a bounded backlog behind it; once either budget is
# reached send() refuses the frame (returns False) instead of buffering without
# limit. Like the C# outbox, an empty queue still admits one frame up to the
# protocol message cap so a legal large response is not refused.
SEND_QUEUE_MAX_ITEMS = 32
SEND_QUEUE_MAX_BYTES = 64 * 1024 * 1024


class _SendQueue(object):
    """Loop-thread FIFO bounded by item count and encoded-frame bytes.

    ``try_put`` is the admission decision used inside the loop callback, so a
    full queue turns into the existing False send() result (the caller leaves
    the stage free to retry) rather than a blocking main thread or an
    exception. ``get`` releases the frame's bytes before the sender awaits the
    socket write.
    """

    def __init__(self, max_items=None, max_bytes=None):
        self._queue = asyncio.Queue()
        self._bytes = 0
        self._max_items = max_items
        self._max_bytes = max_bytes

    def _limits(self):
        max_items = (
            SEND_QUEUE_MAX_ITEMS if self._max_items is None else self._max_items
        )
        max_bytes = (
            SEND_QUEUE_MAX_BYTES if self._max_bytes is None else self._max_bytes
        )
        return max_items, max_bytes

    def qsize(self):
        return self._queue.qsize()

    @property
    def buffered_bytes(self):
        return self._bytes

    def usage(self):
        return self._queue.qsize(), self._bytes

    def try_put(self, sid, stage_key, frame):
        size = len(frame)
        max_items, max_bytes = self._limits()
        if self._queue.qsize() >= max_items:
            return False
        if self._bytes + size > max_bytes:
            single_legal = (
                self._queue.qsize() == 0
                and self._max_bytes is None
                and size <= codec.MAX_MESSAGE_BYTES
            )
            if not single_legal:
                return False
        self._queue.put_nowait((sid, stage_key, frame))
        self._bytes += size
        return True

    async def get(self):
        sid, stage_key, frame = await self._queue.get()
        self._bytes -= len(frame)
        return sid, stage_key, frame

    def get_nowait(self):
        sid, stage_key, frame = self._queue.get_nowait()
        self._bytes -= len(frame)
        return sid, stage_key, frame


def _load_websockets():
    """Import websockets, the one declared dependency."""
    try:
        import websockets as ws
        from websockets.asyncio.server import serve as ws_serve

        return ws, ws_serve, None
    except ImportError as exc:  # pragma: no cover - reported in the UI
        return None, None, exc


websockets, serve, IMPORT_ERROR = _load_websockets()


async def _refuse(ws, code, message, stage=None):
    """Answer an unusable frame with a protocol `error` frame (§4.6). Never
    raises into the read loop; returns False when the peer cannot be told and
    the caller should drop the connection."""
    header = {"type": "error", "code": code, "message": message}
    if stage is not None:
        header["stage"] = stage
    try:
        await ws.send(codec.encode_frame(header))
        return True
    except Exception:
        return False


_STATE_STOPPED = "stopped"
_STATE_STARTING = "starting"
_STATE_LISTENING = "listening"
_STATE_FAILED = "failed"


class GhServer(object):
    def __init__(self):
        self._thread = None
        self._loop = None
        self._stop = None  # threading.Event for the current start attempt
        self._stop_event = None  # asyncio.Event, woken from stop()
        self._port = None
        self._send_queue = None  # asyncio.Queue, created on the loop
        self._clients = []  # live sockets; only touched on the loop thread
        self._sockets = {}  # session id -> live socket; loop thread only
        self._next_session_id = 0
        # Serialises public start/stop transitions. Workers never acquire it,
        # so holding it across a bounded join cannot deadlock worker cleanup.
        self._control = threading.RLock()
        # Guards lifecycle state and every bridge publication tied to it. Each
        # start attempt carries a generation token; a stale worker whose stop
        # timed out can never publish into a newer server.
        self._lock = threading.RLock()
        self._generation = 0
        self._state = _STATE_STOPPED
        self._startup_event = None

    def _set_error(self, message, gen=None):
        """Record an error only while this generation still owns the server."""
        with self._lock:
            if gen is not None and (
                self._generation != gen or self._state != _STATE_LISTENING
            ):
                return False
            bridge.state["error"] = message
            return True

    def _fail(self, gen, message):
        """Record one startup/runtime failure; the first cause persists."""
        with self._lock:
            if self._generation != gen or self._state not in (
                _STATE_STARTING,
                _STATE_LISTENING,
            ):
                return False
            was_listening = self._state == _STATE_LISTENING
            self._state = _STATE_FAILED
            bridge.state["error"] = message
            if was_listening:
                # A failure after binding owns live sockets; drop them but keep
                # the cause by passing no reason to set_disconnected().
                bridge.close_all_sessions()
                bridge.set_listening(False)
                bridge.set_disconnected()
            return True

    # ------------------------------------------------------------------ start
    def start(self, port):
        if not websockets:
            bridge.state["error"] = "websockets missing: %s" % (IMPORT_ERROR,)
            return False
        if not bpy.app.online_access:
            # The `network` permission contract: the listening socket is the
            # add-on's only network use, and Blender's switch is the user's
            # consent. Checked on every start, so flipping the preference and
            # pressing Start works without a restart. A notice, not an error —
            # an offline session is a legitimate state.
            bridge.state["notice"] = (
                "Online access is disabled — enable it in Preferences > System"
                + (" (locked by the command line)" if bpy.app.online_access_override else "")
            )
            return False
        bridge.state["notice"] = ""
        with self._control:
            with self._lock:
                if self._state == _STATE_LISTENING and self._port == port:
                    return True
            self.stop()
            with self._lock:
                self._generation += 1
                gen = self._generation
                stop_flag = threading.Event()
                startup = threading.Event()
                self._port = port
                self._stop = stop_flag
                self._stop_event = None
                self._loop = None
                self._startup_event = startup
                self._state = _STATE_STARTING
                thread = threading.Thread(
                    target=self._run,
                    args=(gen, port, stop_flag, startup),
                    name="stageloom-server",
                    daemon=True,
                )
                self._thread = thread
                thread.start()
            # Bind is a local operation; wait for its acknowledgement so the
            # caller (and the Start operator) sees success or the real error.
            startup.wait(STARTUP_TIMEOUT)
            with self._lock:
                if self._generation != gen:
                    return False
                if self._state == _STATE_LISTENING:
                    return True
                if self._state == _STATE_FAILED:
                    return False
                # The worker did not acknowledge bind in time. Retire this
                # attempt under the lock so it cannot publish later; stop()
                # would add another bounded join to the already-spent wait.
                self._state = _STATE_FAILED
                bridge.state["error"] = "server start timed out on %s" % port
                self._generation += 1
                stop_flag.set()
                loop = self._loop
                stop_event = self._stop_event
                self._thread = None
                self._loop = None
                self._stop_event = None
                self._stop = None
                self._startup_event = None
                self._send_queue = None
                self._sockets.clear()
            if loop is not None and stop_event is not None:
                try:
                    loop.call_soon_threadsafe(stop_event.set)
                except RuntimeError:
                    pass
            return False

    def stop(self):
        with self._control:
            with self._lock:
                thread = self._thread
                loop = self._loop
                stop_event = self._stop_event
                stop_flag = self._stop
                startup = self._startup_event
                old_state = self._state
                # Revoke this worker's ownership before waiting, so a join
                # timeout cannot let it publish into a later start.
                self._generation += 1
            if stop_flag is not None:
                stop_flag.set()
            if startup is not None:
                startup.set()
            # Wake the serve loop instead of waiting out its poll interval. The
            # serve task still closes its connections on the live loop; stopping
            # the loop directly here would make websockets schedule its close on a
            # dead loop (noisy RuntimeError at interpreter shutdown).
            if loop is not None and stop_event is not None:
                try:
                    loop.call_soon_threadsafe(stop_event.set)
                except RuntimeError:
                    # The loop closed between the read and the scheduling.
                    pass
            if thread is not None:
                thread.join(timeout=STOP_JOIN_TIMEOUT)
            with self._lock:
                self._thread = None
                self._loop = None
                self._stop_event = None
                self._stop = None
                self._startup_event = None
                self._send_queue = None
                self._sockets.clear()
                self._clients.clear()
                bridge.close_all_sessions()
                bridge.set_listening(False)
                if old_state == _STATE_FAILED:
                    # The bind/start failure is still the current cause. Keep
                    # it instead of overwriting it with a normal stop message.
                    self._state = _STATE_FAILED
                    bridge.set_disconnected()
                else:
                    self._state = _STATE_STOPPED
                    bridge.set_disconnected("server stopped")

    @property
    def running(self):
        with self._lock:
            return self._state == _STATE_LISTENING

    @property
    def state(self):
        with self._lock:
            return self._state

    @property
    def port(self):
        """The port actually bound, or None when nothing is listening. The panel
        reports this rather than the preference: the two disagreed once."""
        with self._lock:
            return self._port if self._state == _STATE_LISTENING else None

    # ------------------------------------------------------------------- send
    def send(self, frame):
        """Queue a frame from the main thread, returning whether it was queued.

        The frame is routed only to the session that owns its header's stage
        key; an unowned stage has no live peer and returns False. The ownership
        observation and the enqueue happen in one callback on the loop thread,
        so a hello or disconnect cannot land between the check and the put. The
        caller records the request as sent only when this returns True; a False
        (including a full outgoing queue budget) leaves the stage free to ask
        again instead of waiting out a timeout for a frame nobody carried.
        """
        try:
            header = codec.decode_header(frame)
        except codec.CodecError:
            return False
        stage_key = header.get("stage")
        if not isinstance(stage_key, str) or not stage_key:
            return False
        if bridge.stage_owner(stage_key) is None:
            return False
        with self._lock:
            if self._state != _STATE_LISTENING:
                return False
            loop = self._loop
            gen = self._generation
        if loop is None:
            return False
        decision = concurrent.futures.Future()

        def enqueue_if_connected():
            # A timed-out caller cancelled the decision; do not enqueue after
            # saying the send failed.
            if not decision.set_running_or_notify_cancel():
                return
            with self._lock:
                if (
                    self._generation != gen
                    or self._state != _STATE_LISTENING
                    or self._send_queue is None
                ):
                    decision.set_result(False)
                    return
                sid = bridge.stage_owner(stage_key)
                ws = self._sockets.get(sid) if sid is not None else None
                if (
                    sid is None
                    or ws is None
                    or not bridge.session_is_open(sid)
                    or not bridge.session_owns(sid, stage_key)
                ):
                    decision.set_result(False)
                    return
                try:
                    queued = self._send_queue.try_put(sid, stage_key, frame)
                except Exception as exc:  # pragma: no cover - loop teardown
                    decision.set_exception(exc)
                else:
                    decision.set_result(bool(queued))

        try:
            loop.call_soon_threadsafe(enqueue_if_connected)
        except RuntimeError:
            # The loop closed between the read above and the scheduling.
            return False
        try:
            return bool(decision.result(timeout=SEND_DECISION_TIMEOUT))
        except concurrent.futures.TimeoutError:
            decision.cancel()
            return False
        except Exception:
            return False

    # ------------------------------------------------------------------ loop
    def _run(self, gen, port, stop_flag, startup_event):
        loop = None
        stop_event = None
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            stop_event = asyncio.Event()
            with self._lock:
                # A stop/restart that already retired this worker before it
                # began must not install its loop or touch shared state.
                if (
                    self._generation != gen
                    or self._state != _STATE_STARTING
                    or stop_flag.is_set()
                ):
                    return
                self._loop = loop
                self._stop_event = stop_event
            loop.run_until_complete(
                self._serve(gen, port, stop_flag, stop_event, startup_event)
            )
        except Exception as exc:  # pragma: no cover - surfaced in the UI
            self._fail(gen, "server error: %r" % (exc,))
        finally:
            try:
                with self._lock:
                    if self._generation == gen:
                        # Only this generation owns the state; a replaced or
                        # stopped worker must never overwrite the newer one or
                        # a preserved bind failure.
                        if self._state == _STATE_LISTENING:
                            bridge.close_all_sessions()
                            self._state = _STATE_STOPPED
                            bridge.set_listening(False)
                            bridge.set_disconnected("server stopped")
                        elif self._state == _STATE_STARTING:
                            self._state = _STATE_FAILED
                            bridge.state["error"] = "server stopped before listening"
                        # STATE_FAILED keeps the first failure message intact.
                        if self._loop is loop:
                            self._loop = None
                        if self._stop_event is stop_event:
                            self._stop_event = None
                        if self._thread is threading.current_thread():
                            self._thread = None
                        self._send_queue = None
                        self._sockets.clear()
                        self._clients.clear()
            finally:
                if loop is not None:
                    try:
                        loop.close()
                    except Exception:
                        pass
                startup_event.set()

    async def _serve(self, gen, port, stop_flag, stop_event, startup_event):
        with self._lock:
            if (
                self._generation != gen
                or self._state != _STATE_STARTING
                or stop_flag.is_set()
            ):
                return
            send_queue = _SendQueue()
            self._send_queue = send_queue
        try:
            # The keepalive closes a peer that stops answering: with the
            # library defaults (20 s ping, 20 s timeout) a half-open socket
            # costs a whole request timeout (30 s) to notice, which is exactly
            # the window protocol §2 meant to close. The Grasshopper client
            # answers pings from its socket thread; SendFrame holds a lock, so
            # a pong never interleaves with a frame being written.
            async with serve(
                lambda ws: self._on_connect(gen, ws),
                "127.0.0.1",
                port,
                # Protocol §2: the library enforces the 512 MiB message cap on
                # the frame length before reading the payload, so an oversized
                # message is never fully buffered. The codec retains the 1 MiB
                # header cap on the decoded header.
                max_size=codec.MAX_MESSAGE_BYTES,
                ping_interval=5.0,
                ping_timeout=20.0,
            ):
                with self._lock:
                    if (
                        self._generation != gen
                        or self._state != _STATE_STARTING
                        or stop_flag.is_set()
                    ):
                        return
                    self._state = _STATE_LISTENING
                    bridge.set_listening(True)
                    # Bind succeeded, so anything a previous bind or a previous
                    # shutdown wrote here is stale: leaving it up shows a
                    # running server as stopped, which is how a restart looks
                    # broken.
                    bridge.state["error"] = ""
                startup_event.set()
                sender = asyncio.create_task(self._sender(gen, send_queue))
                try:
                    # stop() wakes this immediately. A start/stop race before
                    # the loop was ready leaves the stop flag set; honour it.
                    if not stop_flag.is_set():
                        await stop_event.wait()
                finally:
                    sender.cancel()
        except OSError as exc:
            self._fail(gen, "cannot listen on %s: %s" % (port, exc))

    async def _sender(self, gen, send_queue):
        failed_sessions = set()
        while True:
            sid, stage_key, frame = await send_queue.get()
            if sid in failed_sessions:
                continue
            with self._lock:
                if self._generation != gen or self._state != _STATE_LISTENING:
                    return
                ws = self._sockets.get(sid)
            if ws is None:
                continue
            if not bridge.session_is_open(sid) or not bridge.session_owns(sid, stage_key):
                continue
            try:
                await ws.send(frame)
            except Exception as exc:
                # A failed write is terminal for this connection, not a frame
                # to drop. Close only this socket; its _on_connect handler owns
                # the normal session cleanup and disconnected-state publication.
                failed_sessions.add(sid)
                prefs.log(
                    "[stageloom] send failed for session %r: %r" % (sid, exc),
                    flush=True,
                )
                await self._close_failed_socket(gen, sid, ws)

    async def _close_failed_socket(self, gen, sid, ws):
        """Close one failed socket without touching a newer worker/session.

        The connection handler remains the single owner of teardown: closing
        the socket ends its receive loop and its ``finally`` removes the client,
        closes the bridge session and reports the disconnected state.
        """
        with self._lock:
            if self._generation != gen or self._sockets.get(sid) is not ws:
                return
        try:
            await asyncio.wait_for(
                ws.close(), timeout=SEND_FAILURE_CLOSE_TIMEOUT
            )
        except Exception:
            transport = getattr(ws, "transport", None)
            if transport is not None:
                try:
                    transport.abort()
                except Exception:
                    pass

    async def _on_connect(self, gen, ws):
        with self._lock:
            if self._generation != gen or self._state != _STATE_LISTENING:
                return
            self._next_session_id += 1
            sid = self._next_session_id
            self._clients.append(ws)
            self._sockets[sid] = ws
            bridge.session_open(sid)
        try:
            async for message in ws:
                if isinstance(message, str):
                    message = message.encode("utf-8")
                try:
                    header, sections = codec.decode_frame(message)
                except codec.CodecError as exc:
                    if exc.code == "proto_mismatch":
                        message = "protocol version mismatch: %s" % (exc,)
                        self._set_error(message, gen)
                        bridge.set_version_error(message)
                    else:
                        self._set_error("bad frame: %s" % (exc,), gen)
                    # Answer with the protocol's own code (§4.6) instead of
                    # silence: a wrong version additionally ends the connection
                    # (returning from this handler closes it). The codec carries
                    # the code on the exception; never infer it from text.
                    answered = await _refuse(ws, exc.code, str(exc))
                    if exc.code == "proto_mismatch" or not answered:
                        break
                    continue
                if header.get("type") == "hello":
                    check = bridge.hello_compat(header)
                    if not check["accepted"]:
                        message = check["message"]
                        bridge.set_version_error(message)
                        prefs.log(
                            "[stageloom] version handshake refused: %s" % (message,),
                            flush=True,
                        )
                        await _refuse(ws, check["code"], message)
                        try:
                            await ws.close()
                        except Exception:
                            pass
                        break
                    accepted, conflict = bridge.session_hello(sid, header)
                    if not accepted:
                        if conflict is not None:
                            message = (
                                "stage key %r is already claimed by another live "
                                "connection" % (conflict,)
                            )
                            prefs.log(
                                "[stageloom] duplicate stage key %r refused from a "
                                "second connection" % (conflict,),
                                flush=True,
                            )
                            if not await _refuse(
                                ws, "duplicate_stage", message, stage=conflict
                            ):
                                # The peer cannot be told; returning drops the
                                # socket through the normal handler cleanup.
                                break
                        try:
                            await ws.close()
                        except Exception:
                            pass
                        break
                    if check["outcome"] != "legacy":
                        # Only a peer that advertised handshake/1 receives the
                        # welcome; legacy clients never see this new message
                        # type. Send before queueing hello so no request can
                        # race it on this connection.
                        welcome = {
                            "type": "welcome",
                            "app": compat.APP_VERSION,
                        }
                        try:
                            await ws.send(codec.encode_frame(welcome))
                        except Exception as exc:
                            prefs.log(
                                "[stageloom] welcome send failed for session %r: %r"
                                % (sid, exc),
                                flush=True,
                            )
                            break
                if not bridge.try_post_incoming(
                    header, sections, sid, size=len(message)
                ):
                    # The queue is bounded by item count and bytes. Refuse the
                    # offending connection deterministically instead of
                    # buffering without limit; its handler cleanup owns session
                    # teardown, while other sessions keep their state.
                    bridge_error = "incoming queue full for session %r" % (sid,)
                    self._set_error(bridge_error, gen)
                    prefs.log(
                        "[stageloom] %s; closing connection" % bridge_error,
                        flush=True,
                    )
                    stage = header.get("stage")
                    if not isinstance(stage, str) or not stage:
                        stage = None
                    answered = await _refuse(
                        ws, "too_large", "incoming queue full", stage=stage
                    )
                    if not answered:
                        break
                    try:
                        await asyncio.wait_for(
                            ws.close(), timeout=SEND_FAILURE_CLOSE_TIMEOUT
                        )
                    except Exception:
                        transport = getattr(ws, "transport", None)
                        if transport is not None:
                            try:
                                transport.abort()
                            except Exception:
                                pass
                    break
        except Exception as exc:
            # An abrupt disconnect is normal (GH closed, Blender quit); a handler
            # bug is not. Only the latter deserves a traceback in the log.
            closed = False
            try:
                import websockets.exceptions

                closed = isinstance(exc, websockets.exceptions.ConnectionClosed)
            except Exception:
                pass
            if closed:
                close = getattr(exc, "sent", None) or getattr(exc, "rcvd", None)
                if getattr(close, "code", None) == 1009:
                    # websockets raised the error while enforcing max_size; the
                    # transport has already sent its 1009 close frame, so there
                    # is no open socket on which to send an application error.
                    prefs.log(
                        "[stageloom] client message over transport cap: %r"
                        % (exc,),
                        flush=True,
                    )
                else:
                    prefs.log(
                        "[stageloom] client disconnected: %r" % (exc,),
                        flush=True,
                    )
            else:
                import traceback

                self._set_error("handler error: %r" % (exc,), gen)
                prefs.log("[stageloom] handler error: %r\n%s" % (exc, traceback.format_exc()), flush=True)
        finally:
            with self._lock:
                try:
                    self._clients.remove(ws)
                except ValueError:
                    pass
                self._sockets.pop(sid, None)
                bridge.session_close(sid)
                if (
                    self._generation == gen
                    and self._state == _STATE_LISTENING
                    and not self._clients
                    and not bridge.has_sessions()
                ):
                    bridge.set_disconnected("client disconnected")


SERVER = GhServer()


def unregister():
    SERVER.stop()
