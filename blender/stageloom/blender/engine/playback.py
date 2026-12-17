"""Playback gate: Play Every Frame waits for each stage.

While playback is armed, ``frame_change_post`` runs the normal stage pass
synchronously, so the playhead cannot advance before the frame is applied.
Frame Drop keeps the asynchronous latest-wins path. The engine timer is
suppressed while the gate owns the frame.
"""

import queue
import time

import bpy

from .. import bridge, helpers, prefs
from .. import stack as stack_mod
from .lifecycle import (
    _all_stack_objects,
    _drop_removed_stages,
    _ordered_stages,
    _split_duplicate_stages,
)
from .messages import _handle_incoming, _handle_message, _report_message_failure
from . import request as request_mod
from .dependencies import topological_stage_order
from .request import _clear_pull
from .runtime import ENGINE, RequestWait
from .state import _set_state
from .triggers import _edit_mode_objects, _flush_object

# A finite backstop for the default "no timeout" preference. Ten minutes is
# far longer than any interactive solve, and short enough that a wedged client
# cannot pin the playhead forever. Tests and embedded callers assign it; a
# `playback_hard_cap` preference may override it when one exists.
PLAYBACK_HARD_CAP_SECONDS = 600.0


def _report(stage, text, error=False):
    """Record one playback failure once per stage, not once per frame."""
    ENGINE.stats()["playback_failures"] += 1
    if error:
        # A frozen or disabled stage keeps its flag state; the failure stays
        # visible in the error detail and the playback report.
        _set_state(stage, stack_mod.STATE_ERROR, error=text)
    if ENGINE.playback_reports.get(stage.key) == text:
        return
    ENGINE.playback_reports[stage.key] = text
    mode = "bake" if ENGINE.bake_sync else "playback"
    line = "%s: %s: %s" % (mode, stage.key, text)
    if not ENGINE.trace_lines or ENGINE.trace_lines[-1] != line:
        ENGINE.trace(line)
    prefs.log("[stageloom] " + line, flush=True)


def _clear_report(stage):
    ENGINE.playback_reports.pop(stage.key, None)


def _reset_reports():
    """Forget the per-stage dedup lines of a session that just ended."""
    ENGINE.playback_reports.clear()


def _playback_hard_cap():
    """The finite cap that applies even when the preference says "no timeout"."""
    try:
        cap = float(prefs._pref("playback_hard_cap", PLAYBACK_HARD_CAP_SECONDS))
    except (TypeError, ValueError):
        cap = PLAYBACK_HARD_CAP_SECONDS
    return cap if cap > 0.0 else PLAYBACK_HARD_CAP_SECONDS


def _playback_deadline():
    """When the current stage wait must give up.

    The preference default is 0: Play Every Frame and a stage bake wait for the
    answer or a disconnect, which is what "play every frame" means for an
    external solver. A positive value caps a single stage's wait and lets the
    frame continue with the last output. Either way a finite hard cap applies,
    so a superseding hello that is never delivered and a client that never
    answers both end in a reported timeout rather than a pinned main thread.
    """
    try:
        timeout = float(prefs._pref("playback_timeout", 0.0))
    except (TypeError, ValueError):
        timeout = 0.0
    cap = _playback_hard_cap()
    if timeout <= 0.0 or timeout > cap:
        timeout = cap
    return time.monotonic() + timeout


def _client_token(stage_key=None):
    """What identifies the client session a stage's wait belongs to."""
    return bridge.stage_session_token(stage_key)


def _superseded(record, stage, wait):
    """Why the wait for ``wait`` no longer describes the current work, or None.

    The explicit wait record names the exact request this caller adopted or
    sent. The pending map is still the engine's source of truth for whether
    that request is in flight; an unsolicited answer for another frame can
    empty it, while the awaited rid, session and stage state make the wait
    obsolete. A reconnect/hello changes the session and clears the wait; the
    playhead must move on with the last output instead of reading an answer
    the new client was never asked for.
    """
    if not bridge.stage_has_socket(stage.key):
        return "Grasshopper disconnected; keeping the last output"
    if _client_token(stage.key) != wait.token:
        return "the Grasshopper session changed; keeping the last output"
    row = ENGINE.peek_runtime(record.stack_id, stage.key)
    pending = row.pending if row is not None else {}
    if not wait.rid:
        return "the request has no id"
    if stage.rid != wait.rid or wait.rid not in pending:
        return "the request was superseded; keeping the last output"
    if stage.state != stack_mod.STATE_WAITING:
        return "the stage left waiting; keeping the last output"
    return None


def _scene_stacks(scene):
    """The stack objects the playback gate is responsible for in this scene."""
    return [obj for obj in _all_stack_objects() if obj.name in scene.objects]


def _dispatch(item):
    """Apply one queued message with the same isolation as the timer drain.

    Returns the failure, if any, so a playback wait can stop on the failure of
    its own answer instead of trying the same broken answer again.
    """
    try:
        _handle_message(*item)
    except Exception as exc:
        try:
            _report_message_failure(item[0], exc)
        except Exception:
            ENGINE.trace("incoming message failed and could not be reported")
        return exc
    return None


def _is_answer(item, stage, rid):
    """Whether one incoming message is this stage's answer for this frame."""
    if not item:
        return False
    header = item[0]
    if not isinstance(header, dict) or not rid:
        return False
    session_id = item[2] if len(item) > 2 else None
    if session_id is not None and not bridge.session_frame_allowed(
        session_id, header
    ):
        return False
    if header.get("stage") != stage.key or header.get("rid") != rid:
        return False
    return header.get("type") in ("response", "error")


def _pump_until_settled(record, stage, wait, deadline):
    """Wait for the stage's answer to the explicit request *wait*.

    ``wait`` is a :class:`RequestWait` record naming the rid, object frame and
    client session this call is waiting on. A bare rid is still accepted for
    callers from the old direct API; it is wrapped with the stage's current
    client-session token before polling.

    Returns True when an answer for ``wait.rid`` has been handled, False when
    the frame cannot be made ready: timeout, protocol error, a disconnected
    client, or a wait the scene has superseded. It deliberately does not use
    the pending map as the completion signal: an unsolicited answer for another
    frame clears it, and returning then made the gate ask a second time for the
    same frame.

    The explicit wait's rid and client session are re-checked after every
    dispatch. A hello, reconnect, document replacement, a newer request or a
    stage that left `waiting` makes this wait obsolete; abandoning it fences
    the late answer and keeps the last output while the playhead moves on.
    """
    started = time.monotonic()
    if not isinstance(wait, RequestWait):
        row = ENGINE.peek_runtime(record.stack_id, stage.key)
        frame = row.last_frame if row is not None else None
        wait = RequestWait(wait, frame, _client_token(stage.key))
    while True:
        reason = _superseded(record, stage, wait)
        if reason:
            request_mod._abandon_frame_wait(record, stage, wait)
            if not bridge.stage_has_socket(stage.key):
                ENGINE.set_state(
                    stage,
                    stack_mod.STATE_DISCONNECTED
                    if stage.applied_out_hash
                    else stack_mod.STATE_UNBOUND,
                )
            _report(stage, reason)
            return False
        if deadline is None:
            wait_seconds = 0.05
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                request_mod._abandon_frame_wait(record, stage, wait)
                _report(
                    stage,
                    "no answer within %.1f s; keeping the last output"
                    % (time.monotonic() - started),
                    error=True,
                )
                return False
            wait_seconds = min(0.05, remaining)
        try:
            item = bridge.INCOMING.get(timeout=wait_seconds)
        except queue.Empty:
            continue
        answered = _is_answer(item, stage, wait.rid)
        failed = _dispatch(item)
        if answered:
            if failed is not None:
                request_mod._abandon_frame_wait(record, stage, wait)
                _report(
                    stage,
                    "the answer failed: %r; keeping the last output" % (failed,),
                    error=True,
                )
                return False
            return True


def _sync_stage(obj, record, stage, deadline):
    """Make one stage ready for the current playback frame."""
    while True:
        token = _client_token(stage.key)
        # Adopt an outstanding request only when it is the same session, frame
        # and inputs request for this stage. Anything else is stale work: fence
        # it before the normal pass asks for what the scene shows now.
        wait = request_mod._outstanding_frame_wait(obj, record, stage, token)
        if wait is None:
            request_mod._discard_frame_pending(record, stage)
            outcome = request_mod._process_stage(obj, record, stage)
            if outcome == "idle":
                if not stage.has_stage_out:
                    # One-way stage: the pass delivered its prefix to Stage In and
                    # there is nothing to wait for. Never let it block playback.
                    _clear_report(stage)
                    return True
                if stage.state == stack_mod.STATE_DISCONNECTED:
                    _report(stage, "Grasshopper disconnected; keeping the last output")
                    return False
                if stage.state == stack_mod.STATE_UNBOUND:
                    _report(stage, "no Grasshopper document answered this stage")
                    return False
                # Disabled, frozen or already on screen: nothing to wait for.
                _clear_report(stage)
                return True
            if outcome == "busy":
                _clear_report(stage)
                return True
            # "waiting": a request went out. Wait for that explicit request,
            # not the pending map: a stale answer for another frame clears it too.
            wait = request_mod._pending_frame_wait(obj, record, stage, token)
            if wait is None:
                rid = stage.rid
                if not rid:
                    _report(stage, "the request has no id", error=True)
                    return False
                wait = request_mod.RequestWait(rid, helpers.frame_of(obj), token)
        if not _pump_until_settled(record, stage, wait, deadline):
            # The wait can end because the stage left `waiting` with a visible
            # error (a protocol error for this request); report that too, so a
            # failed frame is not only a silent counter.
            if stage.state == stack_mod.STATE_ERROR and stage.error:
                _report(stage, stage.error)
            return False
        if stage.state == stack_mod.STATE_ERROR:
            _report(stage, stage.error or "Grasshopper error")
            return False
        if stage.state in (stack_mod.STATE_WAITING, stack_mod.STATE_IDLE):
            # A stale answer won the pending race (waiting), or Grasshopper
            # asked for the geometry again (unknown_ref): ask for this frame
            # once more, still inside the same deadline.
            continue
        _clear_report(stage)
        return True


def _flush_playback_edits(scene):
    """Flush Edit Mode data before the gate reads any prefix.

    The timer path flushes its dirty objects; a playback/bake frame does not
    pass through that path, and the prefix clone would otherwise read the
    pre-edit cage. Only objects actually in Edit Mode pay for this.
    """
    for obj in _edit_mode_objects():
        if obj.name not in scene.objects:
            continue
        if stack_mod.stack_of(obj) is None:
            continue
        _flush_object(obj)


def _report_stage_failure(stage, exc):
    """Turn one stage's exception into its error row, never the frame's death."""
    message = "stage pass failed: %r" % (exc,)
    try:
        bridge.state["error"] = message
        import traceback

        prefs.log("[stageloom] " + message + "\n" + traceback.format_exc(), flush=True)
        _report(stage, message, error=True)
    except Exception:
        # Reporting is the last line of defence: a stage whose record cannot be
        # written must not cost the next stage its pass.
        ENGINE.trace(message)


def _sync_playback_frame(scene, scope=None):
    """Run one synchronous pass for the current playback frame.

    Every scene stack is visited, across objects in stage dependency order
    (upstream before downstream) while each stack keeps its modifier order.
    ``scope`` optionally names the ``(object pointer, stage key)`` nodes a bake
    owns: a failing stage inside that set is counted in
    ``ENGINE.bake_scope_failures``, while an unrelated scene stage still runs
    and reports diagnostics without deciding the bake. Returns True when every
    visited scene stage was ready.
    """
    stacks = _scene_stacks(scene)
    if not stacks:
        return True
    if scope is None and ENGINE.bake_sync:
        scope = ENGINE.bake_scope
    _handle_incoming()
    _flush_playback_edits(scene)
    ENGINE.stats()["playback_frames"] += 1

    # Prepare every object first so stack ids are assigned, removed stages are
    # dropped and runtime duplicates are split before the graph is ordered.
    prepared = []
    for obj in stacks:
        record = stack_mod.stack_of(obj)
        if record is None or not record.stages:
            continue
        if not record.stack_id:
            record.stack_id = stack_mod.ensure_stack(obj).stack_id
        _drop_removed_stages(obj, record)
        _split_duplicate_stages(obj, record)
        if not record.stages:
            continue
        prepared.append((obj, record))
    order = topological_stage_order(
        (obj, stage)
        for obj, record in prepared
        for stage in _ordered_stages(obj, record)
    )
    ready = True
    current = None
    try:
        for obj, stage in order:
            record = stack_mod.stack_of(obj)
            if record is None:
                continue
            if obj is not current:
                current = obj
                # One depsgraph evaluation serves every stage prefix on this
                # object, the same batching the timer pass uses. A topological
                # order can return to an object after another object; rebuild
                # that object's batch instead of reusing a stale one.
                ENGINE.prefix_batch.clear()
                ENGINE.prefix_batch_built = False
                ENGINE.prefix_batching = True
            try:
                stage_ready = _sync_stage(obj, record, stage, _playback_deadline())
            except Exception as exc:
                # A raise in one stage's pass is that stage's error. It must
                # not escape a frame handler while `_playback_sync` is armed
                # and leave the rest of the chain unprocessed. The failed
                # pass will not wait for anything it asked for.
                ENGINE.forget(record.stack_id, stage.key)
                _clear_pull((record.stack_id, stage.key))
                _report_stage_failure(stage, exc)
                stage_ready = False
            if not stage_ready:
                ready = False
                if ENGINE.bake_sync and (
                    scope is None or (obj.as_pointer(), stage.key) in scope
                ):
                    ENGINE.bake_scope_failures += 1
    finally:
        ENGINE.prefix_batching = False
        ENGINE.prefix_batch.clear()
        ENGINE.prefix_batch_built = False
    if ready:
        ENGINE.stats()["playback_synced"] += 1
    return ready


@bpy.app.handlers.persistent
def _on_playback_pre(scene, depsgraph=None):
    """Arm the gate when Blender starts playback in Play Every Frame."""
    ENGINE.playback_reports.clear()
    for counter in ("playback_frames", "playback_synced", "playback_failures"):
        ENGINE.stats()[counter] = 0
    ENGINE.playback_sync = bool(_scene_stacks(scene)) and scene.sync_mode == "NONE"
    ENGINE.playback_scene = scene.as_pointer() if ENGINE.playback_sync else None
    if ENGINE.playback_sync:
        ENGINE.trace("playback sync: Play Every Frame waits for Grasshopper")
        prefs.log(
            "[stageloom] playback sync: Play Every Frame waits for Grasshopper",
            flush=True,
        )


@bpy.app.handlers.persistent
def _on_playback_post(scene, depsgraph=None):
    """Disarm the gate when playback stops."""
    if ENGINE.playback_scene is not None and scene is not None:
        if scene.as_pointer() != ENGINE.playback_scene:
            # A post event from another scene must not disarm this one's gate.
            return
    was_synced = ENGINE.playback_sync
    ENGINE.playback_sync = False
    ENGINE.playback_scene = None
    ENGINE.playback_reports.clear()
    if was_synced:
        stats = ENGINE.stats()
        line = "playback sync: %d frame(s), %d ready, %d failure(s)" % (
            stats["playback_frames"],
            stats["playback_synced"],
            stats["playback_failures"],
        )
        ENGINE.trace(line)
        prefs.log("[stageloom] " + line, flush=True)


def _update_bake_progress(scene):
    """Move Blender's cursor progress number with the baked frame."""
    progress = ENGINE.bake_progress
    if progress is None:
        return
    wm, start, total = progress
    wm.progress_update(max(0, min(total, scene.frame_current - start + 1)))


def _run_gate(scene, scope=None):
    """Call the gate without letting a structural failure escape the handler."""
    try:
        _sync_playback_frame(scene, scope=scope)
    except Exception as exc:
        try:
            message = "playback gate failed: %r" % (exc,)
            bridge.state["error"] = message
            import traceback

            prefs.log("[stageloom] " + message + "\n" + traceback.format_exc(), flush=True)
            if not ENGINE.trace_lines or ENGINE.trace_lines[-1] != message:
                ENGINE.trace(message)
        except Exception:
            pass


@bpy.app.handlers.persistent
def _on_frame_change_sync(scene, depsgraph=None):
    """One gated frame: block until the current frame's stages are ready."""
    if ENGINE.switching_scene:
        # The prefix read activated another scene for its depsgraph; this is
        # not a playback or bake frame.
        return
    pointer = scene.as_pointer() if scene is not None else None
    if ENGINE.bake_sync:
        # A native Bake job steps frames and fires this handler. The stage
        # outputs it stores must be the ones for *this* frame. A bake belongs
        # to one scene; a frame event from another must not enter it.
        if pointer is not None and ENGINE.bake_scene is not None and pointer != ENGINE.bake_scene:
            return
        _update_bake_progress(scene)
        _run_gate(scene, ENGINE.bake_scope)
        return
    if not ENGINE.playback_sync:
        return
    if pointer is not None and ENGINE.playback_scene is not None and pointer != ENGINE.playback_scene:
        return
    if scene.sync_mode != "NONE":
        # The mode changed while playing; hand the frame back to the timer.
        ENGINE.playback_sync = False
        ENGINE.playback_scene = None
        return
    _run_gate(scene)
