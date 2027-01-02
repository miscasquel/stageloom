"""Stage/stack lookup, lifecycle entry points and register hooks."""

import secrets
import time

import bpy

from .. import helpers, nodes, object_meta, prefs, props, server
from .. import stack as stack_mod
from . import request as request_mod
from .request import _no_send, _set, _timeout
from .runtime import ENGINE
from .state import _set_state


CONFLICT_PREFIX = "duplicate stage name"


def _claims_for_key(key):
    """Every live stage record claiming ``key``, same-object duplicates included.

    The index names an object once per key, so iterating the record's stages is
    what turns a shared object entry into a real claim count.
    """
    for obj in list(ENGINE.stage_index.get(key, ())):
        try:
            record = stack_mod.stack_of(obj)
        except ReferenceError:
            ENGINE.index_dirty = True
            continue
        if record is None:
            continue
        for stage in record.stages:
            if stage.key == key:
                yield obj, record, stage


def _conflict_message(label, claims):
    """One message naming the conflicting name/key and every claimant."""
    sources = []
    for obj, _record, _stage in claims:
        for source in sources:
            if source[0] is obj:
                source[1] += 1
                break
        else:
            sources.append([obj, 1])
    names = [
        "%s (%d stages)" % (obj.name, count) if count > 1 else obj.name
        for obj, count in sources
    ]
    return "%s %r: claimed by %s; rename a stage or resolve it from Diagnostics" % (
        CONFLICT_PREFIX,
        label,
        ", ".join(names),
    )


def _enter_conflict(claims, message):
    """Put every stage in one ambiguous group in the visible safe state.

    Nothing may be sent or applied while a name/key is shared, so transient
    state is cleared. The records and their local plumbing stay untouched:
    renaming one claimant is what proves the others again.
    """
    for obj, record, stage in claims:
        stack_id = record.stack_id
        ENGINE.discard_runtime(stack_id, stage.key)
        ENGINE.verify.discard((stack_id, stage.key))
        _forget_prefix(obj, stage.key)
        _set(stage, "rid", "")
        _set_state(stage, stack_mod.STATE_CONFLICT, error=message)


def _mark_key_conflict(key):
    """Put every stage claiming a conflicted key in the visible safe state."""
    claims = list(_claims_for_key(key))
    if claims:
        _enter_conflict(claims, _conflict_message(key, claims))


def _mark_name_conflict(name, claims):
    """Mark every stage whose desired public name is shared."""
    if claims:
        _enter_conflict(claims, _conflict_message(name, claims))


def _clear_conflict_error(stage):
    """Clear the derived error/state left by a conflict, if present."""
    if stage.state != stack_mod.STATE_CONFLICT and not stage.error.startswith(
        CONFLICT_PREFIX
    ):
        return False
    _set(stage, "error", "")
    # The key is no longer conflicted when this runs; the flags decide whether
    # the stage returns to idle, frozen or disabled.
    _set_state(stage, stack_mod.rest_state(stage))
    return True


def _clear_key_conflict(key):
    """Leave the safe conflict state once a key has a proven single owner."""
    for obj, record, stage in _claims_for_key(key):
        if not _clear_conflict_error(stage):
            continue
        if not record.stack_id:
            record.stack_id = stack_mod.ensure_stack(obj).stack_id
        # The stage was silent while ambiguous, and a load/undo may have changed
        # the session: ask once instead of trusting a frame or geometry hash.
        ENGINE.verify.add((record.stack_id, key))
        ENGINE.dirty.add(obj.name)


def _all_live_stages():
    """Yield ``(object, record, stage)`` for every saved stack record."""
    for obj in list(bpy.data.objects):
        record = stack_mod.stack_of(obj)
        if record is None:
            continue
        for stage in record.stages:
            yield obj, record, stage


def all_stages():
    """Every controllable ``(object, record, stage)`` in the file.

    Collected before mutation because unfreezing can rebuild the engine index.
    Linked-library objects are left out: their stage records are not this
    file's to write, the same reason the per-stage operators refuse them.
    """
    return [
        entry
        for entry in _all_live_stages()
        if getattr(entry[0], "library", None) is None
    ]


def _fresh_temporary_key(occupied):
    """A collision-free short key used only to break rename cycles.

    It must stay short: parameter property names are capped at 63 characters by
    Blender and already contain ``gh/``, the stage key and a UUID parameter id.
    """
    while True:
        candidate = "~%s" % secrets.token_hex(3)
        if candidate not in occupied:
            return candidate


def _rekey_stage_data(obj, record, stage, new_key, drop_bake_markers=False):
    """Move one stage's identity and local data from its old key to ``new_key``.

    A sole owner's helpers, definitions, clouds, node group and modifier are
    renamed in place, so geometry, references and native bake data survive.
    When a same-object record or a duplicated stack still owns the old
    namespace, parameter values are copied instead and the fresh namespace is
    rebuilt by the normal pass. Runtime state under the old key is discarded so
    a late Grasshopper answer can never land on the new identity.
    """
    old_key = stage.key
    if not old_key or old_key == new_key:
        return False
    record_id = record.stack_id
    shared_params = _key_shared_on_object(obj, old_key, exclude=stage)
    shared_namespace = shared_params or helpers.namespace_claimed_elsewhere(
        obj, old_key, exclude=stage
    )
    stack_id_shared = any(
        other is not obj
        and getattr(other, "gh_stack", None) is not None
        and other.gh_stack.stack_id == record_id
        for other in bpy.data.objects
    )
    if shared_namespace and stack_id_shared and not shared_params:
        # A duplicated stack carries the original's stack id. Once one object
        # resolves its conflicting stage it owns a fresh stack identity, so a
        # later delete can sweep its new-key plumbing without touching the
        # survivor's namespace.
        record.stack_id = stack_mod.new_stack_id()
        record_id = record.stack_id

    # The destination is free by construction; drop stale orphan plumbing and
    # an unused node group that may have survived an earlier deleted stage.
    _remove_stage_plumbing(obj, (new_key,), exclude=stage)
    nodes.remove_orphan_group(new_key)
    if shared_params:
        props.copy_stage_params(obj, old_key, new_key)
    else:
        props.detach_animation(obj)
        props.move_stage_params(obj, old_key, new_key)
    for entry in stage.params:
        entry.stage_key = new_key

    ENGINE.discard_runtime(record_id, old_key)
    ENGINE.discard_runtime(record_id, new_key)
    ENGINE.verify.discard((record_id, old_key))
    ENGINE.verify.discard((record_id, new_key))
    ENGINE.playback_reports.pop(old_key, None)
    _forget_prefix(obj, old_key)
    _forget_prefix(obj, new_key)

    if shared_namespace:
        # The old plumbing belongs to the other claimant. This stage starts a
        # fresh namespace on the next pass and must not inherit applied hashes.
        _set(stage, "applied_out_hash", "")
        _set(stage, "applied_topology", "")
        _set(stage, "geom_hash", "")
    else:
        helpers.rename_stage_namespace(obj, old_key, new_key)
        object_meta.rename_stage_objects(obj, old_key, new_key)
        nodes.rename_stage_key(obj, stage, old_key, new_key)

    stage.key = new_key
    _set(stage, "rid", "")
    _set(stage, "nonce", 0)
    _set(stage, "error", "")
    _set(stage, "warnings", "")
    _set(stage, "input_warnings", "")
    if drop_bake_markers or shared_namespace:
        _set(stage, "bake_token", "")
        _set(stage, "frozen_by_bake", "")
    _set_state(stage, stack_mod.rest_state(stage))
    obj.update_tag()
    return True


def _migrate_legacy_subd_flags():
    """Carry an old stack-level SubD cage flag onto every stage of that stack."""
    for obj in bpy.data.objects:
        record = stack_mod.stack_of(obj)
        if record is None or not getattr(record, "subd", False):
            continue
        for stage in record.stages:
            if not stage.subd:
                stage.subd = True
        record.subd = False


def _reconcile_stage_names():
    """Make each uniquely named stage's committed key equal its name.

    Names are the Grasshopper keys. A renamed stage keeps its last unique key as
    its storage namespace while the new name is pending or shared; once the name
    is unique, its data and plumbing move to it. Chains and swaps are ordered so
    no migration overwrites a key another stage still occupies; a cycle breaks
    through a temporary key.
    """
    entries = list(_all_live_stages())
    by_name = {}
    for item in entries:
        obj, _record, stage = item
        current = (getattr(stage, "name", "") or "").strip()
        if not current:
            current = stage.key
            if current:
                stage.name = current
        elif current != stage.name:
            stage.name = current
        if not stage.key or not current:
            continue
        by_name.setdefault(current, []).append(item)

    pending = []
    for name, claims in by_name.items():
        if len(claims) != 1:
            continue
        obj, record, stage = claims[0]
        if stage.key != name:
            pending.append([obj, record, stage, name])

    while pending:
        all_entries = list(_all_live_stages())
        occupied = {stage.key for _obj, _record, stage in all_entries if stage.key}
        desired = set(by_name)
        ready = next(
            (item for item in pending if item[3] not in occupied),
            None,
        )
        if ready is not None:
            pending.remove(ready)
            obj, record, stage, target = ready
            _rekey_stage_data(obj, record, stage, target)
            continue

        # The target is held by a stage that is not itself waiting to move: a
        # conflicted record still named elsewhere. Move that storage aside so
        # this unique name can take its rightful key.
        target = pending[0][3]
        blocker = next(
            (
                (obj, record, stage)
                for obj, record, stage in all_entries
                if stage.key == target
            ),
            None,
        )
        blocker_pending = blocker is not None and any(
            blocker[2] is item[2] for item in pending
        )
        if (
            blocker is not None
            and not blocker_pending
            and blocker[2].key != stack_mod.stage_name(blocker[2])
        ):
            temp = _fresh_temporary_key(occupied | desired)
            _rekey_stage_data(blocker[0], blocker[1], blocker[2], temp)
            continue

        # A rename cycle (A->B, B->A): park one stage on a temporary key.
        obj, record, stage, _target = pending[0]
        temp = _fresh_temporary_key(occupied | desired)
        _rekey_stage_data(obj, record, stage, temp)


_rebuilding_index = False


def _rebuild_index():
    """Run one non-reentrant full index rebuild.

    Reconciliation calls state helpers which ask whether a key is conflicted;
    without this guard those lookups would recursively rebuild the index while
    the identity migration is still half-way through.
    """
    global _rebuilding_index
    if _rebuilding_index:
        return
    _rebuilding_index = True
    try:
        ENGINE.index_dirty = False
        ENGINE.index_object_count = len(bpy.data.objects)
        _rebuild_index_locked()
    finally:
        _rebuilding_index = False


def _rebuild_index_locked():
    """One full-scene scan: reconcile names, then index every stage key.

    Names are the public Grasshopper keys, so two live stages with one name are
    a strict conflict, as are two records sharing an internal key. Ownership is
    pointer identity, never an object name. A conflict stops sends and applies
    for every claimant until a rename gives each stage a unique name.
    """
    _migrate_legacy_subd_flags()
    _reconcile_stage_names()
    ENGINE.stage_index.clear()
    del ENGINE.stack_objects[:]
    ENGINE.index_object_count = len(bpy.data.objects)
    claims = {}
    name_claims = {}
    all_claims = []
    for obj in bpy.data.objects:
        record = stack_mod.stack_of(obj)
        if record is None or not len(record.stages):
            continue
        ENGINE.stack_objects.append(obj)
        for stage in record.stages:
            if not stage.key:
                continue
            objects = ENGINE.stage_index.setdefault(stage.key, [])
            if not any(other is obj for other in objects):
                objects.append(obj)
            claims[stage.key] = claims.get(stage.key, 0) + 1
            entry = (obj, record, stage)
            all_claims.append(entry)
            name_claims.setdefault(stack_mod.stage_name(stage), []).append(entry)

    old_conflicts = set(ENGINE.stage_conflicts)
    name_conflicts = {
        name: entries for name, entries in name_claims.items() if len(entries) > 1
    }
    conflict_keys = set()
    for entries in name_conflicts.values():
        conflict_keys.update(stage.key for _obj, _record, stage in entries)
    owners = {}
    for key, count in claims.items():
        if count == 1 and key not in conflict_keys:
            owners[key] = ENGINE.stage_index[key][0]
        elif count > 1:
            conflict_keys.add(key)

    ENGINE.stage_claims.clear()
    ENGINE.stage_claims.update(claims)
    ENGINE.stage_owners.clear()
    ENGINE.stage_owners.update(owners)
    ENGINE.stage_conflicts.clear()
    ENGINE.stage_conflicts.update(conflict_keys)
    ENGINE.index_dirty = False
    ENGINE.stats()["index_rebuilds"] += 1
    # A stack object cannot run the cleanup its stage records would: the
    # records and their modifier anchors leave the scene together. This full
    # scan is what notices the dead keys, so it retires their session state
    # with the same authority the helper sweep below uses for datablocks.
    ENGINE.prune_session_state(
        {
            (record.stack_id, stage.key)
            for _obj, record, stage in all_claims
            if record.stack_id and stage.key
        },
        {
            (obj.as_pointer(), stage.key)
            for obj, _record, stage in all_claims
            if stage.key
        },
    )
    for key in old_conflicts - conflict_keys:
        _clear_key_conflict(key)
    covered = set()
    for name, entries in name_conflicts.items():
        _mark_name_conflict(name, entries)
        covered.update(stage.key for _obj, _record, stage in entries)
    for key in conflict_keys - covered:
        _mark_key_conflict(key)
    # A file saved while conflicted can carry the derived error after the
    # duplicate was deleted. The conflict set is authoritative: clear stale
    # text on any key that now has a single owner.
    for obj, _record, stage in all_claims:
        if stage.key in conflict_keys:
            continue
        if _clear_conflict_error(stage):
            obj.update_tag()
    # A deleted stack object cannot run its own cleanup: its helpers,
    # definitions, clouds and objects/1 metadata outlive the record until this
    # sweep names the stack ids that still exist. Only owned plumbing is removed.
    helpers.sweep_orphans()
    live_stack_ids = {
        record.stack_id for _obj, record, _stage in all_claims if record.stack_id
    }
    live_stage_ids = {
        object_meta.stage_owner_id(obj, stage.key, stack_id=record.stack_id)
        for obj, record, stage in all_claims
        if stage.key
    }
    object_meta.sweep_stage_metadata(live_stack_ids, live_stage_ids)


def _index_has_stale_object():
    """Whether a removed datablock is still held by the index.

    The scene's object count is the cheap trigger, but a replace in one edit
    (remove one stack object, add another) can leave the count unchanged while
    every entry still names a dead pointer. Reading the name is what notices it.
    """
    for obj in ENGINE.stack_objects:
        try:
            obj.name
        except ReferenceError:
            return True
    return False


def _ensure_index():
    if _rebuilding_index:
        return
    if (
        ENGINE.index_dirty
        or len(bpy.data.objects) != ENGINE.index_object_count
        or _index_has_stale_object()
    ):
        _rebuild_index()


def _reindex_object(obj):
    """Recompute identities/conflicts after a stage list or key changed.

    Full rebuild is deliberate: a rename can change claim counts for two names
    at once (including a chain or a conflict group elsewhere), and the scene
    scan owns the one reconciliation and conflict policy.
    """
    ENGINE.index_dirty = True
    _rebuild_index()


def _stage_key_conflicted(key):
    """Whether no stage may send or apply for this key until the user resolves it."""
    _ensure_index()
    return bool(key) and key in ENGINE.stage_conflicts


def _stage_views(key):
    """Yield ``(object, record, stage)`` for every live stage that may act on a key.

    A conflicted key has no views at all. A key with a proven owner yields only
    that object's stages, so a runtime duplicate cannot receive a message before
    its next pass splits it.
    """
    _ensure_index()
    if not key or key in ENGINE.stage_conflicts:
        return
    owner = ENGINE.stage_owners.get(key)
    if owner is None:
        return
    for obj, record, stage in _claims_for_key(key):
        if obj is owner:
            yield obj, record, stage


def _all_stack_objects():
    """Every object with a stage, refreshing the index if a datablock vanished."""
    _ensure_index()
    for obj in list(ENGINE.stack_objects):
        try:
            record = stack_mod.stack_of(obj)
        except ReferenceError:
            ENGINE.index_dirty = True
            continue
        if record is not None and len(record.stages):
            yield obj


def _mark_dirty_all():
    """Queue every stack object for a pass."""
    for obj in _all_stack_objects():
        ENGINE.dirty.add(obj.name)


def _scene_stack_objects(scene):
    """Every stack object linked into one scene, for a scene-scoped trigger."""
    for obj in _all_stack_objects():
        if scene is None or obj.name in scene.objects:
            yield obj


def _mark_dirty_scene(scene):
    """Queue only the stacks the triggering scene owns.

    A depsgraph or frame event carries its scene. Marking every stack made an
    edit in the active scene wake a stage in an unrelated one, which then asked
    for the active scene's frame. ``None`` keeps the old all-stacks behaviour
    for callers that have no scene (tests, a load-driven full pass).
    """
    for obj in _scene_stack_objects(scene):
        ENGINE.dirty.add(obj.name)


def _forget_prefix(obj, stage_key):
    """Drop one stage's memoized prefix so the next pass re-evaluates it.

    The memo keeps the evaluated *sections* under a revision, so anything that
    makes a revision untrustworthy has to retire the entry. Push in particular is
    the way to get past a stale read: the re-request must carry the geometry the
    scene is showing.
    """
    if obj is not None:
        ENGINE.prefix_memo.pop((obj.as_pointer(), stage_key), None)


def _key_shared_on_object(obj, stage_key, exclude=None):
    """Whether another live stage record on ``obj`` still claims ``stage_key``.

    Parameter properties live on the object under ``gh/<stage_key>/...``, so a
    same-object duplicate shares values with its survivor even though other
    objects have their own copy. ``exclude`` is the stage being retired or
    resolved, whose own claim does not count.
    """
    if not stage_key:
        return False
    record = stack_mod.stack_of(obj)
    if record is None:
        return False
    excluded = exclude.as_pointer() if exclude is not None else None
    for other in record.stages:
        if other.key != stage_key:
            continue
        if excluded is not None and other.as_pointer() == excluded:
            continue
        return True
    return False


def _remove_stage_plumbing(obj, keys, exclude=None):
    """Remove this object's helpers and definitions under owned ``keys``.

    A namespace another live stage record still claims is left alone. The
    caller passes ``exclude`` (the stage being split or resolved) so that its
    own claim does not count as another claimant.
    """
    for key in keys:
        if helpers.namespace_claimed_elsewhere(obj, key, exclude=exclude):
            continue
        helpers.remove_helper(obj, key)
        for index in list(helpers.definition_collections(obj, key)):
            helpers.remove_definition(obj, key, index)
        object_meta.remove_stage_objects(obj, key)


def _split_stage(obj, stage, new_key=None):
    """Give one stage a fresh unique name/key and parameter namespace.

    Used by duplicate resolution and tests. A sole-owned namespace is renamed
    in place; a shared duplicate namespace is copied and rebuilt on the next
    pass. Bake ownership markers are dropped because the split stage is a new
    claimant. Returns the new key.
    """
    record = stack_mod.ensure_stack(obj)
    if record is None:
        return stage.key
    if not new_key:
        new_key = stack_mod.next_stage_name()
    _rekey_stage_data(obj, record, stage, new_key, drop_bake_markers=True)
    stage.name = new_key
    return stage.key


def resolve_duplicate_key(obj, record, stage):
    """Give one conflicted stage a fresh default name, at the user's request.

    The other claimant keeps the shared name. Parameter values and animation
    move or copy with the stage as ownership allows; a fresh namespace is built
    on the next pass and the stage asks again under its new name. Returns the
    new name, or None when ``stage`` is not conflicted.
    """
    _ensure_index()
    old_key = stage.key
    if not old_key or old_key not in ENGINE.stage_conflicts:
        return None
    new_key = stack_mod.next_stage_name()
    _rekey_stage_data(obj, record, stage, new_key, drop_bake_markers=True)
    stage.name = new_key
    _reindex_object(obj)
    ENGINE.trace(
        "%s: resolved duplicate stage name %s -> %s"
        % (obj.name, old_key, new_key)
    )
    obj.update_tag()
    request_again(obj, stage)
    return new_key


def _ordered_stages(obj, record):
    """Stages in modifier-stack order, with record order as the tie-breaker.

    Dragging a stage modifier is the authoritative reorder control, but the
    record keeps its creation order. Processing the record order made the
    downstream stage look upstream: its prefix was evaluated before the stage
    that actually sits above it in the stack. This is the one stage order: the
    N-panel, its operator indices and the diagnostics panel use it too, so the
    row the user clicks is the stage the modifier stack evaluates there.
    """
    positioned = []
    for record_index, stage in enumerate(record.stages):
        modifier = nodes.modifier_of(obj, stage)
        if modifier is None and not stage.modifier_uid:
            modifier = nodes.modifier_by_name(obj, stage)
        index = len(obj.modifiers)
        if modifier is not None:
            for i, candidate in enumerate(obj.modifiers):
                if candidate == modifier:
                    index = i
                    break
        positioned.append((index, record_index, stage))
    positioned.sort(key=lambda item: (item[0], item[1]))
    return [stage for _index, _record_index, stage in positioned]


def _process_object(obj):
    record = stack_mod.stack_of(obj)
    if record is None or not record.stages:
        return False
    if not record.stack_id:
        record.stack_id = stack_mod.ensure_stack(obj).stack_id
    busy = _drop_removed_stages(obj, record)
    ENGINE.prefix_batch.clear()
    ENGINE.prefix_batch_built = False
    ENGINE.prefix_batching = True
    try:
        for stage in _ordered_stages(obj, record):
            if stage.key in ENGINE.stage_conflicts:
                # The panel already shows the conflict; nothing may ask or
                # apply for this key until the user resolves one claimant.
                continue
            outcome = request_mod._process_stage(obj, record, stage)
            if outcome == "waiting":
                # Later stages would run on a prefix that is not final yet (§9.1.5).
                busy = True
                break
            if outcome == "busy":
                busy = True
    finally:
        ENGINE.prefix_batching = False
        ENGINE.prefix_batch.clear()
        ENGINE.prefix_batch_built = False
    return busy


def _drop_removed_stages(obj, record):
    """Removing a stage is deleting its modifier in the modifiers panel (§9.8):
    the modifier is the stage's anchor in the stack, so a stage whose modifier is
    gone is removed here — helpers, block definitions and parameter properties
    included. Returns True when something was removed.

    A missing *node group* is not removal: ``modifier_of`` finds the modifier by
    its persistent uid and the group is rebuilt by ``_repair_plumbing``."""
    removed = False
    for index in range(len(record.stages) - 1, -1, -1):
        stage = record.stages[index]
        if nodes.modifier_of(obj, stage) is not None:
            continue
        if (
            stage.modifier_uid
            and nodes.modifier_uid_count(obj, stage.modifier_uid) > 1
        ):
            # The uid is shared by more than one modifier, so modifier_of()
            # refuses to guess. Keep the stage: deleting it would turn an
            # ambiguity into data loss.
            _no_send(record, stage, "ambiguous modifier uid")
            continue
        if not stage.modifier_uid:
            candidates = nodes.modifier_name_candidates(obj, stage)
            if candidates:
                # A record from before the uid existed, whose node group is
                # gone too: the modifier is there but has nothing to match on.
                # Keep the stage — removal is data loss, and the pass repairs
                # it. With more than one same-name candidate there is no safe
                # binding, so report the ambiguity instead of guessing.
                if len(candidates) > 1:
                    _set_state(
                        stage,
                        stack_mod.STATE_ERROR,
                        error="ambiguous modifier name: %d unattached modifiers match %r"
                        % (len(candidates), stack_mod.stage_name(stage)),
                    )
                    _no_send(record, stage, "ambiguous modifier name")
                continue
        shared_namespace = helpers.namespace_claimed_elsewhere(
            obj, stage.key, exclude=stage
        )
        shared_params = _key_shared_on_object(obj, stage.key, exclude=stage)
        if not shared_namespace:
            key = (record.stack_id, stage.key)
            ENGINE.discard_runtime(*key)
            ENGINE.verify.discard(key)
            ENGINE.playback_reports.pop(stage.key, None)
        if not shared_params:
            _forget_prefix(obj, stage.key)
            stack_mod.clear_stage_params(obj, stage.key)
        if not shared_namespace:
            helpers.remove_helper(obj, stage.key)
            for definition in list(helpers.definition_collections(obj, stage.key)):
                helpers.remove_definition(obj, stage.key, definition)
            object_meta.remove_stage_objects(obj, stage.key)
            nodes.remove_orphan_group(stage.key)
        record.stages.remove(index)
        removed = True
    if removed:
        _reindex_object(obj)
        obj.update_tag()
    return removed


def _repair_plumbing(obj, record, stage, modifier):
    """Rebuild plumbing a saved file (or the outliner) lost: the node group and
    the helper objects. A rebuilt stage is marked unbound until an answer
    arrives, and its applied hash is cleared so an answer with the same out_hash
    is re-applied instead of skipped over empty helpers.
    Returns True when something was rebuilt."""
    rebuilt = False
    if helpers.missing_kinds(obj, stage.key):
        helpers.ensure_helpers(obj, stage.key)
        modifier.node_group = nodes.ensure_group(obj, stage.key)
        rebuilt = True
    elif nodes.bind_modifier(obj, stage, modifier):
        rebuilt = True
    if stage.modifier_uid != modifier.persistent_uid:
        # Adopt the uid of the modifier actually found: an old record has none,
        # and a stale one (a record restored by undo, a duplicate's copied uid)
        # follows the modifier that is really there.
        stage.modifier_uid = modifier.persistent_uid
    if rebuilt:
        ENGINE.forget(record.stack_id, stage.key)
        _set(stage, "applied_out_hash", "")
        _set(stage, "applied_topology", "")
        # The helpers are empty again: ask for the answer even if the request
        # id and frame have not moved, or the same-frame gate treats the empty
        # display as current.
        ENGINE.verify.add((record.stack_id, stage.key))
        row = ENGINE.runtime(record.stack_id, stage.key)
        row.last_frame = None
        row.request_wait = None
        if stage.state != stack_mod.STATE_UNBOUND:
            _set_state(stage, stack_mod.STATE_UNBOUND)
        prefs.log("[stageloom] %s: plumbing rebuilt, marked unbound" % stage.key, flush=True)
    return rebuilt


def start_server(port=None):
    if port is None:
        port = int(prefs._pref("port", prefs.DEFAULT_PORT))
    return server.SERVER.start(port)


def request_again(obj, stage=None, skip_frozen=False):
    """Force a fresh request: the nonce changes so the request id cannot be
    mistaken for the answer to the previous one. Used when a stage is created or
    its identity changes, and by Pull. The memoized prefix is retired with it: a
    fresh request must carry what the scene shows.

    The target is flushed first when it is in Edit Mode: a request built from
    the stale datablock is a `ref` claiming Grasshopper's copy is current, which
    is how Push after a stroke on a non-active edit object recovered nothing.
    """
    record = stack_mod.stack_of(obj)
    if record is None:
        return
    from .triggers import _flush_object

    _flush_object(obj)
    if not record.stack_id:
        record.stack_id = stack_mod.ensure_stack(obj).stack_id
    stages = [stage] if stage is not None else list(record.stages)
    for item in stages:
        if skip_frozen and item.frozen:
            continue
        item.nonce += 1
        ENGINE.forget(record.stack_id, item.key)
        _forget_prefix(obj, item.key)
        if item.frozen:
            # Pull on a frozen stage: one request, then parked again.
            ENGINE.arm_pull(
                record.stack_id, item.key, time.monotonic() + _timeout()
            )
            _set_state(item, stack_mod.STATE_FROZEN)
        else:
            # A disabled stage never leaves disabled; unfreeze/Pull cannot make
            # it idle behind the flag.
            _set_state(item, stack_mod.STATE_IDLE)
    _reindex_object(obj)
    # A new stage (or a Pull) brings the engine back from dormancy.
    ENGINE.ensure_active()
    ENGINE.dirty.add(obj.name)
    ENGINE.mark_hot()


def freeze(obj, stage):
    """Freeze a stage: stop requests; the helpers keep their last output. An
    answer already in flight is forgotten; Pull refreshes on demand while
    frozen."""
    record = stack_mod.stack_of(obj)
    if record is None:
        return
    ENGINE.clear_pull(record.stack_id, stage.key)
    ENGINE.forget(record.stack_id, stage.key)
    _set(stage, "rid", "")
    _set(stage, "error", "")
    _set_state(stage, stack_mod.STATE_FROZEN)


def unfreeze(obj, stage):
    """Resume a frozen stage: the next pass asks Grasshopper again.

    Only the frozen flag changed; a disabled or conflicted stage settles back
    to its own state instead of pretending to be idle.
    """
    record = stack_mod.stack_of(obj)
    if record is not None:
        ENGINE.clear_pull(record.stack_id, stage.key)
    _set_state(stage, stack_mod.STATE_IDLE)
    ENGINE.ensure_active()
    ENGINE.dirty.add(obj.name)
    ENGINE.mark_hot()


def pause_all_stages():
    """Freeze every stage not already held, marking the hold as this pause's."""
    entries = all_stages()
    paused = 0
    for obj, _record, stage in entries:
        if stage.frozen:
            continue
        stage.frozen = True
        stage.paused_by_all = True
        freeze(obj, stage)
        paused += 1
    return paused


def resume_all_stages():
    """Release this button's holds, leaving manual freezes and bakes in place."""
    entries = all_stages()
    resumed = 0
    for obj, _record, stage in entries:
        if not stage.paused_by_all:
            continue
        stage.paused_by_all = False
        # A bake or manual freeze may have taken over while paused; only the
        # stage still owned by this hold warms up.
        if stage.frozen and not stage.baked and not stage.frozen_by_bake:
            stage.frozen = False
            unfreeze(obj, stage)
            resumed += 1
    return resumed


def push(obj=None):
    """Force a fresh request for every live stage of a stack (increments the
    nonce). Frozen stages are parked and skipped entirely."""
    obj = obj or bpy.context.object
    if obj is None:
        return
    record = stack_mod.stack_of(obj)
    if record is None:
        return
    request_again(obj, skip_frozen=True)


