"""Prefix evaluation, request IDs, sends and the per-stage pass."""

import contextlib
import sys
import time

import bpy

from ...core import CAP_BLOCKS_2, CAP_OBJECTS_1
from ...core import codec, hashing, objects as core_objects
from .. import (
    bridge,
    geometry_io,
    helpers,
    nodes,
    object_meta,
    prefs,
    props,
    server,
    stack as stack_mod,
)
from .runtime import ENGINE, SOFT_RETRY_SECONDS, RequestWait


@contextlib.contextmanager
def _owned_scene(obj):
    """Make the object's own scene the evaluation scene for this read.

    ``bpy.context.evaluated_depsgraph_get()`` and the frame-dependent part of a
    prefix belong to the *active* scene. A stage on an object in a non-active
    scene therefore needs its scene activated for the clone evaluation, then
    restored. A normal single-scene session never pays for the switch (the
    context scene already is the object's scene).
    """
    scene = helpers.scene_of(obj)
    window = getattr(bpy.context, "window", None)
    current = getattr(window, "scene", None) if window is not None else None
    if scene is None or window is None or current == scene:
        yield scene
        return
    previous_layer = getattr(window, "view_layer", None)
    ENGINE.switching_scene = True
    try:
        window.scene = scene
        try:
            yield scene
        finally:
            window.scene = current
            if previous_layer is not None:
                try:
                    window.view_layer = previous_layer
                except (AttributeError, TypeError, ValueError):
                    pass
    finally:
        ENGINE.switching_scene = False


def _set(stage, field, value):
    """Assign a stage field only when it changes. An unchanged write would tag
    the depsgraph and restart Cycles accumulation for nothing."""
    if getattr(stage, field) != value:
        setattr(stage, field, value)
        return True
    return False


def _set_input_warnings(stage, notes):
    """Publish this prefix read's conversion notes when they changed.

    ``input_warnings`` is runtime display state, never part of the request or
    the hash. An unchanged string is not rewritten, so a quiet pass does not
    tag the UI.
    """
    text = "\n".join(note for note in (notes or []) if note)
    _set(stage, "input_warnings", text)


def _peer_blocks_2(stage_key=None):
    """Whether the stage's owning peer advertised ``blocks/2`` (protocol §8).

    An absent list means no capabilities. The sender must not emit a multi-part
    definition to a peer that cannot read one: it splits it into single-part
    definitions and leaves a visible note instead. With no real sessions (direct
    tests that set ``bridge.state``) this falls back to the legacy global caps.
    """
    if stage_key is None:
        caps = bridge.state.get("caps") or ()
    else:
        caps = bridge.stage_caps(stage_key) or ()
    if not isinstance(caps, (list, tuple, set, frozenset)):
        return False
    return CAP_BLOCKS_2 in caps


def _peer_objects_1(stage_key=None):
    """Whether the stage's owning peer advertised ``objects/1`` (protocol §5.3).

    Without it the legacy geometry-only extraction runs unchanged and a visible
    note explains the metadata loss.
    """
    if stage_key is None:
        caps = bridge.state.get("caps") or ()
    else:
        caps = bridge.stage_caps(stage_key) or ()
    if not isinstance(caps, (list, tuple, set, frozenset)):
        return False
    return CAP_OBJECTS_1 in caps


def _stage_connected(stage_key):
    """Whether the stage's owning session can receive a request.

    Falls back to the legacy global flag when no session registry exists.
    """
    return bridge.stage_connected(stage_key)


def _prefix_result(result):
    """``(sections, attributes, definitions, notes, metadata)`` from a prefix read.

    Batch/memo entries written before the notes/metadata channels may be short
    tuples; treating missing fields as absent keeps old session state and test
    fixtures valid.
    """
    if len(result) >= 5:
        return result[0], result[1], result[2], result[3] or [], result[4]
    if len(result) >= 4:
        return result[0], result[1], result[2], result[3] or [], None
    if len(result) >= 3:
        return result[0], result[1], result[2], [], None
    return {}, [], [], [], None


_EMPTY_GEOMETRY_HASH = None

# The collections an Edit Mode clone's private copy can belong to. Named by the
# ID type's RNA identifier, which is what the copy reports.
_OWNED_COLLECTIONS = {
    "Mesh": "meshes",
    "Curve": "curves",
    "PointCloud": "pointclouds",
}


def _empty_geometry_hash():
    """The geometry hash of a generator stage: the hash of no sections.

    Computed once because every generator request names it, and it can never
    change: a generator has no Stage In, so the object's geometry must not move
    its request id.
    """
    global _EMPTY_GEOMETRY_HASH
    if _EMPTY_GEOMETRY_HASH is None:
        _EMPTY_GEOMETRY_HASH = hashing.geometry_hash({})
    return _EMPTY_GEOMETRY_HASH


def _arm_pull(key):
    """Allow one request while frozen, with a deadline.

    A Pull is a request like any other: if its answer never lands, waiting
    forever would leave the stall nudge dirtying the object once a second. The
    permit carries the same bound as a request timeout, so the stage settles
    back to frozen and keeps its last output.
    """
    ENGINE.arm_pull(key[0], key[1], time.monotonic() + _timeout())


def _clear_pull(key):
    """Drop one Pull permit and its deadline together."""
    ENGINE.clear_pull(key[0], key[1])


def _pull_expired(key, now=None):
    """Whether a Pull permit has outlived its bounded wait.

    A permit planted directly (a test, or state from before deadlines existed)
    gets the same bound from the first pass that sees it.
    """
    now = time.monotonic() if now is None else now
    record = ENGINE.runtime(key[0], key[1])
    deadline = record.pull_deadline
    if deadline is None:
        deadline = now + _timeout()
        record.pull_deadline = deadline
    return now >= deadline


def _expire_pull(record, stage):
    """Settle a Pull whose answer never came: frozen, with a visible error."""
    key = (record.stack_id, stage.key)
    timeout = _timeout()
    ENGINE.clear_pull(key[0], key[1])
    ENGINE.forget(record.stack_id, stage.key)
    _set(stage, "rid", "")
    message = "Pull timed out after %.0f s; keeping the last output" % timeout
    # A frozen stage stays frozen and keeps the reason; the guard also clamps a
    # disabled stage to disabled and a conflicted key to conflict.
    ENGINE.set_state(stage, stack_mod.STATE_ERROR, error=message)
    line = "%s: Pull timed out after %.0f s; keeping the last output" % (
        stage.key,
        timeout,
    )
    ENGINE.trace(line)
    prefs.log("[stageloom] " + line, flush=True)


def _no_send(record, stage, reason, rid=None):
    """Explain why a pass that saw the scene move sent nothing.

    One line per decision: repeating the same reason for the same state does
    not append again; a new reason or a moved request id rewrites it. `rid`
    equal to `stage.rid` means nothing moved, which is a no-op, not silence.
    """
    if rid is not None and rid == stage.rid:
        return
    key = (record.stack_id, stage.key)
    token = (reason, rid)
    record = ENGINE.runtime(*key)
    if record.last_no_send == token:
        return
    record.last_no_send = token
    ENGINE.trace("%s: no send (%s)" % (stage.key, reason))


def _request_inputs(obj, record, stage):
    """Read the current prefix and params and compute this pass's request id.

    Shared by the normal pass and the playback gate's same-frame check, so an
    already-delivered request is compared against exactly the identity a new
    pass would ask for.
    """
    started = time.monotonic()
    result = _prefix_sections(obj, record, stage)
    sections, geom_hash, attributes, definitions = result[:4]
    metadata = result[4] if len(result) >= 5 else None
    ENGINE.record_timing(record, stage, "prefix_ms", ENGINE.timed_since(started))
    params_json = props.canonical_json(obj, stage)
    rid = hashing.request_id(
        stage.key, params_json, geom_hash, "m", "stack-local", stage.nonce
    )
    return rid, sections, geom_hash, attributes, definitions, metadata


def _outstanding_frame_wait(obj, record, stage, token):
    """The explicit wait for an in-flight request that matches this frame.

    Returns a :class:`RequestWait` only when the runtime's pending request is
    still the one this session/frame/inputs would ask for. A previous frame,
    another session, changed inputs or an armed verify request returns None so
    the gate supersedes the pending entry instead of waiting on stale work.
    """
    key = (record.stack_id, stage.key)
    row = ENGINE.peek_runtime(*key)
    if row is None:
        return None
    pending = row.pending
    if len(pending) != 1:
        return None
    rid = next(iter(pending))
    if not rid or rid != stage.rid or stage.state != stack_mod.STATE_WAITING:
        return None
    if not bridge.stage_has_socket(stage.key) or key in ENGINE.verify:
        return None
    frame = helpers.frame_of(obj)
    wait = row.request_wait
    if wait is not None and wait.rid == rid:
        # A real send recorded its exact identity. It is only still this
        # frame's request if the frame, session and current inputs agree; a
        # low-level edit during the same frame must not reuse the old answer.
        if wait.frame != frame or wait.token != token:
            return None
        if _request_inputs(obj, record, stage)[0] != rid:
            return None
        return wait
    # Pending state planted without a send (older tests or legacy recovery
    # paths): infer the wait from the recorded frame when one exists.
    last_frame = row.last_frame
    if last_frame is not None and last_frame != frame:
        return None
    return RequestWait(rid, frame, token)


def _pending_frame_wait(obj, record, stage, token):
    """The explicit wait for a request the normal pass just sent."""
    key = (record.stack_id, stage.key)
    row = ENGINE.peek_runtime(*key)
    if row is None:
        return None
    pending = row.pending
    if len(pending) != 1:
        return None
    rid = next(iter(pending))
    if not rid or rid != stage.rid or stage.state != stack_mod.STATE_WAITING:
        return None
    frame = helpers.frame_of(obj)
    wait = row.request_wait
    if (
        wait is not None
        and wait.rid == rid
        and wait.frame == frame
        and wait.token == token
    ):
        return wait
    return RequestWait(rid, frame, token)


def _discard_frame_pending(record, stage):
    """Supersede a pending request the playback gate must not wait for.

    Removing the pending entry alone would leave the saved rid current, so a
    late answer could still apply and a later same-input request could reuse
    the same rid. Clear the matching rid and move the nonce so the abandoned
    request is fenced from the next one.
    """
    key = (record.stack_id, stage.key)
    row = ENGINE.peek_runtime(*key)
    pending = row.pending if row is not None else {}
    if not pending:
        return False
    old_rids = list(pending)
    pending.clear()
    if row is not None:
        row.request_wait = None
    if stage.rid in old_rids:
        _set(stage, "rid", "")
        _set(stage, "nonce", int(stage.nonce) + 1)
    if stage.state == stack_mod.STATE_WAITING:
        ENGINE.set_state(stage, stack_mod.rest_state(stage))
    return True


def _abandon_frame_wait(record, stage, wait):
    """Drop one await and fence its late answer from later passes.

    Only this wait's pending entry is removed; a newer request that already
    replaced it is left untouched. When this wait still owns the stage request,
    clearing its rid and moving the nonce makes any late answer fail the
    current-rid check even if the next frame would ask for the same inputs.
    """
    key = (record.stack_id, stage.key)
    row = ENGINE.peek_runtime(*key)
    pending = row.pending if row is not None else {}
    replaced = bool(stage.rid and stage.rid != wait.rid) or bool(
        pending and wait.rid not in pending
    )
    if replaced:
        return False
    pending.pop(wait.rid, None)
    if row is not None and (
        row.request_wait is None or row.request_wait.rid == wait.rid
    ):
        row.request_wait = None
    if stage.rid == wait.rid:
        _set(stage, "rid", "")
    _set(stage, "nonce", int(stage.nonce) + 1)
    if stage.state == stack_mod.STATE_WAITING:
        ENGINE.set_state(stage, stack_mod.rest_state(stage))
    return True


def _process_stage(obj, record, stage):
    """One stage's pass. Returns "waiting" (request in flight; stop the stack),
    "busy" (work happened; keep the fast timer), or "idle".

    Every delivered request is a solver step. A pass asks when the stage's own
    request id or the scene frame moved, or when a reconnect, load, resend or
    timeout armed a new ask. Another stage merely dirtying the shared object is
    not one of those: it must not advance this stage.
    """
    if ENGINE.stage_key_conflicted(stage.key):
        # A shared key has no proven owner: sending would make one claimant
        # speak for both. The pass leaves it visibly errored until resolved.
        _no_send(record, stage, "duplicate stage name")
        return "idle"
    owner = ENGINE.stage_owners.get(stage.key)
    if owner is not None and owner is not obj:
        # A conflicting duplicate must not send under an unowned key.
        _no_send(record, stage, "stage name owned by %s" % owner.name)
        return "idle"
    modifier = nodes.modifier_of(obj, stage)
    if modifier is None and not stage.modifier_uid:
        # A record saved before the uid existed, whose group is gone: the name
        # fallback still finds it, and the repair below re-links it.
        modifier = nodes.modifier_by_name(obj, stage)
    if modifier is None:
        # `_drop_removed_stages` runs first; this is a defensive skip only.
        _no_send(record, stage, "no stage")
        return "idle"
    active = nodes.modifier_active(modifier)
    # The modifier's own toggles are the control: a stage is active
    # while visible in any context, and the record mirrors that for the state
    # row. Nothing here ever writes a modifier flag back — that was the bug
    # where a toggle in the modifiers panel was undone by the next pass.
    _set(stage, "enabled", active)
    if not active:
        # A request already in flight is no longer awaited: leaving it pending
        # keeps the stall nudge dirtying the object forever for an answer the
        # disabled stage will ignore. Drop the sent bookkeeping too, so
        # re-enabling starts from the scene rather than assuming the client
        # still holds geometry for a request the stage never saw answered.
        ENGINE.forget(record.stack_id, stage.key)
        ENGINE.runtime(record.stack_id, stage.key).sent = None
        ENGINE.runtime(record.stack_id, stage.key).last_frame = None
        _set(stage, "rid", "")
        ENGINE.set_state(stage, stack_mod.STATE_DISABLED)
        _no_send(record, stage, "disabled")
        return "idle"
    ENGINE.repair_plumbing(obj, record, stage, modifier)
    key = (record.stack_id, stage.key)
    if stage.frozen:
        if ENGINE.runtime(*key).pull_permit and _pull_expired(key):
            _expire_pull(record, stage)
            _no_send(record, stage, "Pull timed out")
            return "idle"
        if not ENGINE.runtime(*key).pull_permit:
            # Freeze: no requests; the helpers keep their last output. Pull
            # (engine.request_again) plants a one-shot permit above and works
            # while frozen; it is consumed here, or when its answer lands.
            if ENGINE.is_pending(*key):
                # A Pull whose permit was cleared (freeze, load, conflict) has
                # no answer to wait for. Leaving it pending is what made the
                # stall nudge dirty the object once a second forever.
                ENGINE.forget(record.stack_id, stage.key)
                _set(stage, "rid", "")
            ENGINE.set_state(stage, stack_mod.STATE_FROZEN)
            _no_send(record, stage, "frozen")
            return "idle"

    connected = _stage_connected(stage.key)
    if not connected:
        # No client can answer a new request. Drop any wait: it belonged to a
        # client that is gone, and a reconnect's hello resets the rest. The
        # stage keeps its last output, so there is no prefix read to pay for.
        ENGINE.forget(record.stack_id, stage.key)
        ENGINE.set_state(
            stage,
            stack_mod.STATE_UNBOUND
            if not stage.applied_out_hash
            else stack_mod.STATE_DISCONNECTED,
        )
        _no_send(record, stage, "disconnected")
        return "idle"

    # While a request is young, a pass costs nothing: the prefix does not have
    # to be read to know nothing can go out before the soft retry. Without this
    # every edit during a slow solve re-evaluated the whole prefix and threw it
    # away (measured: 62 clones for 13 sends on a 51k-vertex drag).
    pending = ENGINE.pending_of(record.stack_id, stage.key)
    if pending:
        sent_rid = next(iter(pending))
        if time.monotonic() - pending[sent_rid] < SOFT_RETRY_SECONDS:
            _no_send(record, stage, "waiting on rid %s" % sent_rid[-8:])
            return "waiting"

    rid, sections, geom_hash, attributes, definitions, metadata = _request_inputs(
        obj, record, stage
    )
    # A client may have connected or disconnected while the prefix evaluated.
    # The decision below must use the stage's owner at decision time, as
    # before; only the fast path above uses the state at entry.
    connected = _stage_connected(stage.key)

    # `stage.rid` is deliberately NOT set here. It names the request the stage is
    # waiting on — the answer it must recognise as its own — so it is written only
    # when a request actually goes out. While a reply is in flight the playhead
    # may have moved on, and updating `stage.rid` up front would make
    # `_handle_response` discard that reply as stale: during playback nothing
    # would ever be applied and the output would freeze for as long as the round
    # trip takes. The wanted frame is requested on the next pass after this
    # answer lands.

    verify_key = (record.stack_id, stage.key)
    one_way = not stage.has_stage_out
    if one_way:
        # No Stage Out answers this key. Drop any wait from when it was
        # two-way and deliver the prefix to its Stage In without arming one.
        ENGINE.forget(record.stack_id, stage.key)

    if not connected:
        # With Grasshopper away the stage keeps its last output. A stage no
        # document has ever answered reads unbound instead of disconnected:
        # disconnected means a client was there and left.
        _no_send(record, stage, "disconnected", rid)
        ENGINE.set_state(
            stage,
            stack_mod.STATE_UNBOUND
            if not stage.applied_out_hash
            else stack_mod.STATE_DISCONNECTED,
        )
        return "idle"

    pending = ENGINE.pending_of(record.stack_id, stage.key)
    retry_note = ""
    if pending:
        # One evaluation at a time. While an answer is outstanding the stage asks
        # for nothing else — not even the frame the playhead has moved to.
        # Grasshopper solves on one thread in the order it receives, so asking for
        # frames while it works only builds a backlog it grinds through after the
        # user has moved on: the client stops responding and every queued frame is
        # one nobody is looking at by the time it arrives. The frame the scene is
        # on is requested on the first pass after this answer lands.
        sent_rid = next(iter(pending))
        sent_at = pending[sent_rid]
        age = time.monotonic() - sent_at
        if age <= _timeout():
            # The state may move on while an answer is in flight. After
            # SOFT_RETRY_SECONDS a newer request supersedes the stale one: GH
            # coalesces solves, so the ask is not a backlog, and the answer is
            # for what the user is looking at. The same state waits: the hard
            # timeout below is its resend.
            if rid == sent_rid or age < SOFT_RETRY_SECONDS:
                _no_send(record, stage, "waiting on rid %s" % sent_rid[-8:], rid)
                return "waiting"
            ENGINE.forget(record.stack_id, stage.key)
            ENGINE.trace("%s: superseded %s" % (stage.key, sent_rid[-8:]))
        else:
            # The answer never came. We cannot know whether Grasshopper received
            # the geometry, so the retry goes out in full — the same reasoning as
            # the unknown_ref handler. And the failure stays visible: retrying
            # silently is what made a stage stuck in this loop look healthy.
            ENGINE.forget(record.stack_id, stage.key)
            ENGINE.runtime(*verify_key).sent = None
            _set(stage, "geom_hash", "")
            ENGINE.stats()["timeouts"] += 1
            retry_note = "timed out after %.0f s; requesting the geometry again" % _timeout()

    # Every delivered request is a solver step. A pass that was only dirtied by
    # another stage's apply sees the same request id and the same frame, and must
    # stay idle: sending there would step the solver twice per frame. A
    # verification (reconnect/load/unknown_ref) and the timeout retry are the
    # explicit permits that bypass this gate.
    last_frame = ENGINE.runtime(*verify_key).last_frame
    if (
        rid == stage.rid
        and last_frame is not None
        and last_frame == helpers.frame_of(obj)
        and verify_key not in ENGINE.verify
        and not retry_note
    ):
        # Nothing moved, so the displayed output is still current. Settle any
        # transient state (an unfreeze or a repair leaves `idle`/`unbound`).
        ENGINE.set_state(stage, stack_mod.STATE_OK)
        _no_send(record, stage, "unchanged")
        return "idle"

    # Use the session truth, not the saved stage record: undo/redo restores
    # `stage.geom_hash` from its step, while the client keeps the geometry it
    # was last sent. No session entry means no client has been told anything
    # this session, so the first request must carry the geometry in full (§8.8).
    held_record = ENGINE.peek_runtime(*verify_key)
    held_geom = held_record.sent[1] if held_record is not None and held_record.sent else ""
    mode = "full" if geom_hash != held_geom else "ref"
    header = {
        "type": "request",
        "stage": stage.key,
        "rid": rid,
        "nonce": stage.nonce,
        "params": props.cast_values(obj, stage),
        "geom": {"mode": mode, "hash": geom_hash, "subd": bool(stage.subd)},
        "units": "m",
        "space": "stack-local",
        # This client reads multi-part definition entries and object metadata.
        # An old GH ignores unknown fields; senders fall back with a warning
        # when the peer does not advertise the matching capability.
        "caps": [CAP_BLOCKS_2, CAP_OBJECTS_1],
    }
    # Descriptors describe the attribute sections, so they travel only with the
    # sections they describe (a `ref` request carries none of either). The
    # definition table is identity-relevant (it is hashed into the request), so
    # it follows the same rule.
    if mode == "full" and attributes:
        header["attributes"] = attributes
    if mode == "full" and definitions:
        header["definitions"] = definitions
    if mode == "full" and metadata is not None:
        header.update(object_meta.metadata_header(metadata))
    started = time.monotonic()
    frame = codec.encode_frame(header, sections if mode == "full" else [])
    ENGINE.record_timing(record, stage, "encode_ms", ENGINE.timed_since(started))
    request_token = bridge.stage_session_token(stage.key)
    if not server.SERVER.send(frame):
        # No client socket to carry it. Recording a pending request here would
        # make the stage wait out a whole timeout for an answer nobody was asked
        # for — and the retry would be gated on that same pending entry.
        ENGINE.stats()["undelivered"] += 1
        ENGINE.set_state(stage, stack_mod.STATE_DISCONNECTED)
        _no_send(record, stage, "undelivered", rid)
        return "idle"
    ENGINE.verify.discard(verify_key)
    # The client has now been told this request; `_sent` is the session truth for
    # the next full/ref decision (until undo or a reconnect says otherwise).
    sent_record = ENGINE.runtime(*verify_key)
    sent_record.sent = (rid, geom_hash)
    sent_frame = helpers.frame_of(obj)
    sent_record.last_frame = sent_frame
    sent_record.request_wait = RequestWait(rid, sent_frame, request_token)
    # A Pull permit is held until the request it caused settles: a send that
    # never left (disconnected, undelivered) leaves the Pull armed for the next
    # pass, and an answer or the permit deadline releases it. A one-way stage
    # never answers, so its delivery is the end of the Pull.
    if one_way or not stage.frozen:
        ENGINE.clear_pull(record.stack_id, stage.key)
    ENGINE.trace(
        "%s: sent %s %s" % (stage.key, mode, rid[-8:] if rid else "")
    )
    if retry_note:
        prefs.log("[stageloom] %s: %s" % (stage.key, retry_note), flush=True)
    ENGINE.stats()["sends"] += 1
    # A send re-arms the "why no send" reason: the next silence is a new
    # decision, not a repeat of the pass before this one.
    ENGINE.runtime(record.stack_id, stage.key).last_no_send = None

    now = time.monotonic()
    ENGINE.heartbeat["sent_at"] = now
    if one_way:
        # The request delivered the prefix to the stage's Stage In. Nothing will
        # answer it, so do not arm a pending wait: the stack continues to later
        # stages and the playback gate never blocks on this one.
        _set(stage, "rid", rid)
        _set(stage, "geom_hash", geom_hash)
        ENGINE.set_state(stage, stack_mod.STATE_OK)
        _set(stage, "error", retry_note)
        return "idle"
    ENGINE.pending_of(record.stack_id, stage.key)[rid] = now
    ENGINE.runtime(record.stack_id, stage.key).state_since = now
    _set(stage, "rid", rid)
    _set(stage, "geom_hash", geom_hash)
    # A delivered request is the solver step: the same state and frame do not ask
    # again until the playhead or the stage's own inputs move on. An undelivered
    # send returns above and leaves the frame for the retry.
    ENGINE.set_state(stage, stack_mod.STATE_WAITING)
    _set(stage, "error", retry_note)
    return "waiting"


def _prefix_sections(obj, record, stage):
    """The geometry a stage sees: everything before its own modifier.

    Read from the evaluated clone in :func:`_clone_prefix`, never from the base
    datablocks: shape keys, Edit Mode data and instances are all part of the
    prefix the depsgraph evaluates. Surfaces stay on the meshing path (no
    geometry set). The memo is keyed by the depsgraph generation, so a hit is
    only possible while nothing has been tagged since the read.

    A generator stage has no Stage In: it consumes only Params, so the read is
    skipped entirely and the request names the empty geometry hash. Base
    geometry edits therefore cannot move its request id.
    """
    if stack_mod.is_generator(stage):
        _set_input_warnings(stage, [])
        return [], _empty_geometry_hash(), [], []

    emit_metadata = _peer_objects_1(stage.key)
    if obj.type == "SURFACE":
        subd = bool(stage.subd)
        notes = []
        sections, attributes = geometry_io.object_to_sections(
            obj, as_subd=subd, notes=notes
        )
        metadata = None
        if emit_metadata:
            context = object_meta.ExtractionContext(obj, stage.key, notes=notes)
            metadata = context.finalize()
        _set_input_warnings(stage, notes)
        geom_hash = _sections_hash(sections, attributes, metadata=metadata)
        if metadata is not None:
            return sections, geom_hash, attributes, [], metadata
        return sections, geom_hash, attributes, []

    modifier = nodes.modifier_of(obj, stage)
    index = _modifier_index(obj, modifier)
    revision = _prefix_revision(obj, stage)
    # Keyed by identity, not by name: as_pointer() is stable for the session and
    # keeps no reference, so a deleted object does not live on through this dict.
    memo_key = (obj.as_pointer(), stage.key)
    blocks_2 = _peer_blocks_2(stage.key)
    memo = ENGINE.prefix_memo.get(memo_key)
    if memo is not None and (
        memo.get("blocks_2") != blocks_2
        or bool(memo.get("objects_1")) != bool(emit_metadata)
    ):
        # A different peer capability changes the namespaces or metadata this
        # read must produce; the memoized frame belongs to the other peer.
        memo = None
    if memo is not None and memo["revision"] == revision:
        ENGINE.stats()["prefix_memo_hits"] += 1
        _set_input_warnings(stage, memo.get("notes"))
        if memo.get("metadata") is not None:
            return (
                memo["sections"], memo["geom_hash"], memo["attributes"],
                memo["definitions"], memo["metadata"],
            )
        return memo["sections"], memo["geom_hash"], memo["attributes"], memo["definitions"]

    subd = bool(stage.subd)
    batched = None
    if ENGINE.prefix_batching:
        pointer = obj.as_pointer()
        batched = ENGINE.prefix_batch.get((pointer, stage.key))
        if batched is None:
            _build_prefix_batch(obj, record, stage)
            batched = ENGINE.prefix_batch.get((pointer, stage.key))
    if batched is not None:
        sections, attributes, definitions, notes, metadata = _prefix_result(batched)
    else:
        notes = []
        result = _clone_prefix(
            obj, index, subd, stage.key, notes=notes, metadata=emit_metadata
        )
        sections, attributes, definitions = result[:3]
        metadata = result[4] if len(result) >= 5 else None
        ENGINE.stats()["prefix_clones"] += 1

    # Generic f32 attribute payloads are canonicalised at the read boundary
    # (geometry_io.attributes), so Blender's last-bit evaluation noise produces
    # identical bytes before hashing and sending. Compare the canonical hash and
    # descriptors exactly: no tolerance, no substitution of old memo bytes. A
    # real change that survives canonicalisation moves the hash and sends.
    geom_hash = _sections_hash(sections, attributes, definitions, metadata=metadata)
    if (
        memo is not None
        and geom_hash == memo["geom_hash"]
        and attributes == memo["attributes"]
        and definitions == memo["definitions"]
        and memo.get("metadata") == metadata
    ):
        ENGINE.stats()["prefix_memo_hits"] += 1
    ENGINE.prefix_memo[memo_key] = {
        "revision": revision,
        "blocks_2": blocks_2,
        "objects_1": emit_metadata,
        "sections": sections,
        "geom_hash": geom_hash,
        "attributes": attributes,
        "definitions": definitions,
        "metadata": metadata,
        "notes": notes,
    }
    _set_input_warnings(stage, notes)
    if metadata is not None:
        return sections, geom_hash, attributes, definitions, metadata
    return sections, geom_hash, attributes, definitions


def _build_prefix_batch(obj, record, stage=None):
    """Evaluate stage prefixes in a single depsgraph update.

    Linking a clone and asking for `evaluated_depsgraph_get()` costs a full
    depsgraph update, ~17 ms on the FiraTower scene, and doing that once per
    stage made a three-stage object cost ~50 ms before any geometry was read.
    The clones are independent objects with different modifier subsets, so they
    can coexist for one update; their evaluated sections are identical to the
    per-stage reads (checked against the old hashes).

    The first build of a pass evaluates every stage. After an apply, only the
    prefix the pass is about to read can still be valid: `_invalidate_prefix_batch`
    removed every downstream entry, and pre-evaluating the rest would only be
    thrown away by the next apply. `stage` names the stage asking now, so those
    rebuilds evaluate one prefix instead of the whole stack.
    """
    if obj.type == "SURFACE" or len(record.stages) < 2:
        ENGINE.prefix_batch_built = True
        return
    rebuild_one = stage is not None and ENGINE.prefix_batch_built
    stages = []
    for candidate in record.stages:
        # A generator has no Stage In: there is no prefix to evaluate, and its
        # request never reads one. Cloning it would only cost a depsgraph update.
        if stack_mod.is_generator(candidate):
            continue
        if rebuild_one and candidate.key != stage.key:
            continue
        modifier = nodes.modifier_of(obj, candidate)
        if modifier is None and not candidate.modifier_uid:
            modifier = nodes.modifier_by_name(obj, candidate)
        stages.append((candidate, _modifier_index(obj, modifier)))
    if not stages:
        # Every stage in this rebuild is a generator: the pass has nothing to
        # evaluate, and the empty batch stays empty.
        ENGINE.prefix_batch_built = True
        return
    results = _clone_prefixes(obj, stages)
    pointer = obj.as_pointer()
    ENGINE.prefix_batch.update(
        {(pointer, key): value for key, value in results.items()}
    )
    ENGINE.prefix_batch_built = True
    ENGINE.stats()["prefix_clones"] += len(results)


def _clone_prefixes(obj, stages):
    """One guarded depsgraph update for several prefix clones.

    Cleanup deliberately skips the per-clone `view_layer.update()`: each one
    forces another full evaluation, and the objects are removed from the data
    before the next pass reads anything. The next `evaluated_depsgraph_get()`
    sees the removals.
    """
    clones = []
    results = {}
    cleanup_failure = None
    primary_failed = False
    ENGINE.guard_owner = (obj.name, "prefix batch")
    ENGINE.evaluating_since = time.monotonic()
    ENGINE.evaluating = True
    try:
        # The clones live in, and are evaluated by, the object's own scene.
        # Evaluating them in the active scene read its frame for a stage that
        # belongs to another one.
        with _owned_scene(obj) as scene:
            target = scene.collection if scene is not None else bpy.context.scene.collection
            try:
                for stage, index in stages:
                    clone = obj.copy()
                    owned_data = obj.data.copy() if obj.mode == "EDIT" else None
                    if owned_data is not None:
                        clone.data = owned_data
                    # Register before linking: a link or modifier-removal failure must
                    # still remove the clone in the finally block.
                    clones.append((stage, clone, owned_data))
                    target.objects.link(clone)
                    for later in list(clone.modifiers)[index:]:
                        clone.modifiers.remove(later)
                depsgraph = bpy.context.evaluated_depsgraph_get()
                for stage, clone, _owned_data in clones:
                    geometry = clone.evaluated_get(depsgraph).evaluated_geometry()
                    notes = []
                    emit_metadata = _peer_objects_1(stage.key)
                    context = None
                    if emit_metadata:
                        context = object_meta.ExtractionContext(
                            obj, stage.key, notes=notes
                        )
                    if context is not None:
                        sections, attributes, definitions = (
                            geometry_io.geometry_set_to_sections(
                                geometry, as_subd=bool(stage.subd), notes=notes,
                                blocks_2=_peer_blocks_2(stage.key),
                                metadata=context,
                            )
                        )
                        results[stage.key] = (
                            sections, attributes, definitions, notes,
                            context.finalize(),
                        )
                    else:
                        sections, attributes, definitions = (
                            geometry_io.geometry_set_to_sections(
                                geometry, as_subd=bool(stage.subd), notes=notes,
                                blocks_2=_peer_blocks_2(stage.key),
                            )
                        )
                        results[stage.key] = (
                            sections, attributes, definitions, notes,
                        )
            finally:
                primary_failed = sys.exc_info()[0] is not None
                try:
                    for stage, clone, owned_data in clones:
                        failure = _cleanup_prefix_clone(
                            clone, owned_data, stage.key, update_view_layer=False
                        )
                        if cleanup_failure is None:
                            cleanup_failure = failure
                    try:
                        # Flush the removals while the guard is still up. Without this
                        # the depsgraph delivers the clone link/remove tags after the
                        # guard drops, marks every stack dirty, and the next pass builds
                        # another batch: a live-session feedback loop.
                        bpy.context.view_layer.update()
                    except Exception as exc:
                        if cleanup_failure is None:
                            cleanup_failure = exc
                        message = "prefix cleanup failed (update view layer): %r" % (exc,)
                        bridge.state["error"] = message
                        if not ENGINE.trace_lines or ENGINE.trace_lines[-1] != message:
                            ENGINE.trace(message)
                        import traceback

                        prefs.log(
                            "[stageloom] %s\n%s" % (message, traceback.format_exc()),
                            flush=True,
                        )
                finally:
                    ENGINE.evaluating = False
    finally:
        ENGINE.evaluating = False
    if cleanup_failure is not None and not primary_failed:
        raise cleanup_failure
    return results


def _clone_prefix(obj, index, subd, stage_key=None, notes=None, metadata=False):
    """The evaluated prefix of one stage: the object just before its modifier.

    The copy is linked, evaluated and removed inside the ``_evaluating`` guard:
    link/unlink tags the stack object like a real edit, and left unmuted it
    would retire the memo the engine is about to write, every pass. Because the
    guard drops everything, the timer drains the depsgraph first. In Edit Mode
    the clone gets a private copy of the flushed datablock — a shared copy
    evaluates empty. The cleanup resets the guard even if a step fails; the
    owner is recorded for the watchdog. ``notes`` collects outbound conversion
    losses without changing the returned section tuple.
    """
    clone = obj.copy()
    # A copy that shares an Edit Mode mesh evaluates empty: the depsgraph hands
    # the edit data to the object in Edit Mode and to nothing else. A private
    # copy of the (already flushed) datablock evaluates like any other object,
    # which is what keeps the prefix readable while the mode is open. The copy
    # is owned here and removed with the clone.
    owned_data = None
    if obj.mode == "EDIT":
        owned_data = obj.data.copy()
        clone.data = owned_data
    ENGINE.guard_owner = (obj.name, stage_key)
    ENGINE.evaluating_since = time.monotonic()
    ENGINE.evaluating = True
    sections = attributes = definitions = None
    try:
        # Link and evaluate in the object's own scene, not whichever scene is
        # active. The latter is the multi-scene frame bug: the clone was read
        # with another scene's playhead.
        with _owned_scene(obj) as scene:
            target = scene.collection if scene is not None else bpy.context.scene.collection
            try:
                target.objects.link(clone)
                for later in list(clone.modifiers)[index:]:
                    clone.modifiers.remove(later)
                depsgraph = bpy.context.evaluated_depsgraph_get()
                geometry = clone.evaluated_get(depsgraph).evaluated_geometry()
                context = None
                if metadata:
                    context = object_meta.ExtractionContext(
                        obj, stage_key or "", notes=notes
                    )
                if context is not None:
                    sections, attributes, definitions = (
                        geometry_io.geometry_set_to_sections(
                            geometry, as_subd=subd, notes=notes,
                            blocks_2=_peer_blocks_2(stage_key),
                            metadata=context,
                        )
                    )
                else:
                    sections, attributes, definitions = (
                        geometry_io.geometry_set_to_sections(
                            geometry, as_subd=subd, notes=notes,
                            blocks_2=_peer_blocks_2(stage_key),
                        )
                    )
            finally:
                # The primary failure, if any, is captured before cleanup runs: a
                # cleanup failure must not mask it, and the guard reset must happen
                # either way. The reset is the inner `finally` of the two, so it runs
                # even if `_cleanup_prefix_clone` itself surprises us.
                primary_failed = sys.exc_info()[0] is not None
                try:
                    cleanup_failure = _cleanup_prefix_clone(clone, owned_data, stage_key)
                finally:
                    ENGINE.evaluating = False
                if cleanup_failure is not None and not primary_failed:
                    raise cleanup_failure
    finally:
        ENGINE.evaluating = False
    if context is not None:
        return sections, attributes, definitions, notes or [], context.finalize()
    return sections, attributes, definitions


def _cleanup_prefix_clone(clone, owned_data, stage_key, update_view_layer=True):
    """Undo one prefix clone, one guarded step at a time.

    Removing the clone, dropping its private datablock and updating the view
    layer can each raise. One failing step must not skip the others, and must
    not skip the guard reset — which is why the caller owns that reset. The
    first failure is returned so the pass can report it. A batch skips the
    per-clone view-layer update; it runs one depsgraph evaluation for the whole
    batch and removes every clone in the same guarded region.
    """
    steps = (
        ("remove clone", lambda: bpy.data.objects.remove(clone, do_unlink=True)),
        (
            "drop private data",
            (lambda: _drop_owned_data(owned_data)) if owned_data is not None else None,
        ),
        (
            "update view layer",
            (lambda: bpy.context.view_layer.update())
            if update_view_layer
            else None,
        ),
    )
    failure = None
    for name, step in steps:
        if step is None:
            continue
        try:
            step()
        except Exception as exc:
            if failure is None:
                failure = exc
            message = "prefix cleanup failed (%s): %r" % (name, exc)
            bridge.state["error"] = message
            if not ENGINE.trace_lines or ENGINE.trace_lines[-1] != message:
                ENGINE.trace(message)
            import traceback

            prefs.log("[stageloom] %s\n%s" % (message, traceback.format_exc()), flush=True)
    return failure


def _drop_owned_data(id_block):
    """Remove the private datablock `_clone_prefix` made for an Edit Mode read.

    The `bl_rna` read is inside the guard on purpose: Blender frees the copy
    along with some object removals, and reading `bl_rna` on a freed ID raises
    `ReferenceError`. Outside the try that raise escaped into the clone's
    cleanup, which is how a best-effort delete could leave the prefix guard up.
    """
    try:
        collection = getattr(
            bpy.data, _OWNED_COLLECTIONS.get(id_block.bl_rna.identifier, ""), None
        )
        if collection is not None:
            collection.remove(id_block)
    except (ReferenceError, RuntimeError):
        pass


def _sections_hash(sections, attributes=None, definitions=None, metadata=None):
    """The request's geometry hash. Attribute *descriptors* are hashed as one
    extra entry, the instance *definitions* table as another and the objects/1
    metadata tables/descriptors as canonical entries (protocol §6.1): section
    names are index-based, so without them a rename or style edit would produce
    the same hash and the same request id."""
    raw = {name: codec.section_bytes(name, dtype, values) for name, dtype, values in sections}
    if attributes:
        raw["attr.descriptors"] = codec.canonical_json(attributes).encode("utf-8")
    if definitions:
        raw["definitions"] = codec.canonical_json(definitions).encode("utf-8")
    if metadata:
        for name, encoded in core_objects.metadata_hash_entries(
            object_meta.metadata_header(metadata)
        ):
            raw[name] = encoded
    return hashing.geometry_hash(raw)


def _prefix_revision(obj, stage):
    """What the memo compares: the depsgraph generation, the stage's SubD cage
    flag and the frame.

    The generation moves on every update Blender reports and on every engine
    write a later stage must see; a memo is valid only while nothing has been
    tagged since it was read. One counter for the whole graph, deliberately:
    Python cannot ask a node tree what it depends on, and a hand-maintained
    list of references is silent stale geometry when it misses one. The frame
    (a frame change tags nothing) and this stage's SubD cage flag are read
    directly, so two stages on one object can differ.
    """
    return (ENGINE.prefix_epoch, bool(stage.subd), helpers.frame_of(obj))


def _bump_epochs(depsgraph=None):
    """Move the generation for everything Blender tagged in this evaluation.

    Called with the depsgraph from `_on_depsgraph`, and with None from
    `_bump_id` for engine writes a later stage in the same pass must see. Every
    entry counts, including all-false ones (node tree edits, driver-driven ID
    properties): the flags say what kind of update it was, not whether an input
    moved. The engine's own clone events are excluded by the guard alone.
    Returns the update count for the heartbeat.
    """
    ENGINE.prefix_epoch += 1
    if depsgraph is None:
        return 0
    try:
        updates = list(depsgraph.updates)
    except (AttributeError, RuntimeError, TypeError):
        return 0
    if not updates:
        return 0
    names = []
    for update in updates[:3]:
        ident = getattr(update.id.bl_rna, "identifier", None) or "?"
        names.append("%s:%s" % (ident, update.id.name))
    line = "depsgraph %d update(s): %s" % (len(updates), ", ".join(names))
    # One rolling line, not one per event: a drag would flush everything else
    # out of the ring.
    if ENGINE.trace_lines and ENGINE.trace_lines[-1].startswith("depsgraph"):
        ENGINE.trace_lines[-1] = line
    else:
        ENGINE.trace(line)
    return len(updates)


def _bump_id(id_block):
    """Move the generation for the engine's own writes.

    The depsgraph has not seen a write the engine just made when the next stage
    in the same pass looks at its prefix, so the write is stamped here rather
    than waited for. The generation is global, so one bump covers every stage
    downstream of the written datablock.
    """
    _bump_epochs(None)


def _modifier_index(obj, modifier):
    if modifier is None:
        return 0
    for i, candidate in enumerate(obj.modifiers):
        if candidate == modifier:
            return i
    return 0


def _timeout():
    return float(prefs._pref("timeout", 30.0))

