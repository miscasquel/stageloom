"""Stack records: what lives on a stack object.

The stack object is any object the user points the add-on at. Its stage records
and parameter schema live in property groups so they save with the .blend;
parameter *values* are custom properties (``gh/<stage>/<param>``) so they can be
keyframed and driven.
"""

import hashlib
import secrets

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
)

from .registration import register_classes, unregister_classes

PARAM_PREFIX = "gh"

# What a stage consumes from Blender. A prefix stage reads the evaluated
# geometry before its modifier (its Stage In); a generator stage has no Stage In
# at all — its GH definition is driven entirely by Params and a Stage Out.
INPUT_PREFIX = "prefix"
INPUT_GENERATOR = "generator"

# Stage states are a projection of the stage's flags and the last activity.
# `enabled` and `frozen` stay flags; their states are derived and are written
# only by the engine's state owner (engine/state.py). `conflict` is not a mode:
# it means the stage key has no proven owner, and it outranks every other state
# until the user resolves the duplicate.
STATE_IDLE = "idle"
STATE_WAITING = "waiting"
STATE_OK = "ok"
STATE_ERROR = "error"
STATE_DISCONNECTED = "disconnected"
STATE_DISABLED = "disabled"
STATE_FROZEN = "frozen"
STATE_UNBOUND = "unbound"
STATE_CONFLICT = "conflict"
STATE_VALUES = frozenset(
    (
        STATE_IDLE,
        STATE_WAITING,
        STATE_OK,
        STATE_ERROR,
        STATE_DISCONNECTED,
        STATE_DISABLED,
        STATE_FROZEN,
        STATE_UNBOUND,
        STATE_CONFLICT,
    )
)
# The states that stand for a flag (or a key-ownership fact) rather than for
# activity. They are never written when the corresponding fact is absent.
FLAG_STATES = frozenset((STATE_DISABLED, STATE_FROZEN, STATE_CONFLICT))


def rest_state(stage):
    """The state a stage settles into when no request is in flight.

    The flags decide, in precedence order: a disabled stage reports disabled,
    a frozen stage reports frozen, and a live stage reports idle. An answer
    settling to ``ok`` asks for that state directly; the engine's state owner
    clamps it back to a flag state when one is set. A conflicted key overrides
    both through that owner, which is the only writer of ``stage.state``; this
    function deliberately knows nothing about the index.
    """
    if not getattr(stage, "enabled", True):
        return STATE_DISABLED
    if getattr(stage, "frozen", False):
        return STATE_FROZEN
    return STATE_IDLE


def stage_name(stage):
    """The stage's user-facing name, falling back to its committed key.

    Older files carry only ``key`` until the name reconciler adopts it. Fake
    records in unit tests may not define ``name`` at all.
    """
    return (getattr(stage, "name", "") or "").strip() or (stage.key or "")


def _used_stage_names():
    used = set()
    for obj in bpy.data.objects:
        record = getattr(obj, "gh_stack", None)
        if record is None:
            continue
        for stage in record.stages:
            name = (getattr(stage, "name", "") or "").strip()
            if name:
                used.add(name)
            if stage.key:
                used.add(stage.key)
    return used


def next_stage_name(base="stage"):
    """The first unused Blender-style name: ``stage.000``, ``stage.001``..."""
    base = (base or "stage").strip() or "stage"
    used = _used_stage_names()
    number = 0
    while True:
        candidate = "%s.%03d" % (base, number)
        if candidate not in used:
            return candidate
        number += 1


def new_stack_id():
    """A fresh session identity for one object's stack."""
    return secrets.token_hex(8)


def _value_labels(entry):
    return [c for c in (entry.values or "").split("\n") if c]


def _value_items(self, context):
    """Dropdown entries for a value list parameter, from its schema values."""
    labels = _value_labels(self)
    if not labels:
        return [("0", "(no values)", "")]
    return [(str(i), label, "") for i, label in enumerate(labels)]


# The engine registers hooks so UI-driven writes can mark the object dirty and,
# for a stage name, ask for the identity reconciliation pass.
_param_changed = None
_stage_name_changed = None


def set_param_changed_hook(hook):
    global _param_changed
    _param_changed = hook


def set_stage_name_changed_hook(hook):
    global _stage_name_changed
    _stage_name_changed = hook


def notify_param_changed(obj):
    try:
        obj.update_tag()
    except (AttributeError, ReferenceError):
        pass
    if _param_changed is not None:
        _param_changed(obj)


def _stage_changed(self, context):
    """A stage-level control changed: queue a pass so the engine acts on it.

    A PropertyGroup write does not tag the depsgraph, so without this a mode
    change made outside `hello` (a saved file, a test) would wait for an
    unrelated edit before the engine noticed it.
    """
    obj = getattr(self, "id_data", None)
    if obj is not None:
        notify_param_changed(obj)


def _stage_name_edited(self, context):
    """A stage name is also its Grasshopper key: re-reconcile identities."""
    if _stage_name_changed is not None:
        _stage_name_changed(self)
    else:
        _stage_changed(self, context)


def _value_index_get(self):
    """The dropdown's current entry, read from the parameter's custom property.

    The custom property is the real value (keyframable, and what the engine
    sends); ``value_index`` is a view of it. Reading it here rather than storing
    a copy keeps a keyframed or driven value list truthful without a UI write
    during draw. An out-of-range stored index reads as the first entry: the
    panel must not raise, and the schema application clamps the property.
    """
    obj = getattr(self, "id_data", None)
    name = param_prop_name(self.stage_key, self.param_id)
    if obj is None or name not in obj:
        return 0
    try:
        index = int(obj[name])
    except (TypeError, ValueError):
        return 0
    if index < 0 or index >= len(_value_labels(self)):
        return 0
    return index


def _value_index_set(self, value):
    """Write the picked index to the parameter's custom property, which is the
    value the engine sends and the one keyframes live on."""
    obj = self.id_data  # the owning object, not context: works headless too
    if obj is None or not self.stage_key or not self.param_id:
        return
    name = param_prop_name(self.stage_key, self.param_id)
    if name in obj:
        obj[name] = int(value)
        notify_param_changed(obj)


class StageloomParam(bpy.types.PropertyGroup):
    """One parameter declaration, from the GH schema message."""

    param_id: StringProperty(name="ID", default="")
    stage_key: StringProperty(name="Stage", default="")
    label: StringProperty(name="Label", default="")
    type: StringProperty(name="Type", default="float")
    group: StringProperty(name="Group", default="")
    default: StringProperty(name="Default", default="")
    # A range may declare either side independently. The numeric fields hold
    # the declared value only while their `has_*` flag is set; an absent side
    # is reported as None to the core and uses the type's extreme in the UI.
    min: FloatProperty(name="Min", default=0.0)
    max: FloatProperty(name="Max", default=0.0)
    has_min: BoolProperty(name="Has min", default=False)
    has_max: BoolProperty(name="Has max", default=False)
    step: FloatProperty(name="Step", default=0.01)
    values: StringProperty(name="Values", default="")  # newline separated
    # A live view of the custom property, so the panel can draw a dropdown. The
    # getter reads (never writes) the property, so a draw is pure; the setter is
    # the user's pick.
    value_index: EnumProperty(
        name="Value", items=_value_items, get=_value_index_get, set=_value_index_set
    )


class StageloomStage(bpy.types.PropertyGroup):
    """One GH stage on a stack object."""

    # The single user-facing name. Settled state: key == name. A pending or
    # conflicted rename keeps the last unique key as the storage namespace.
    name: StringProperty(name="Name", default="", update=_stage_name_edited)
    key: StringProperty(name="Key", default="")
    # Previous pre-unification display label, kept for diagnostics only.
    label: StringProperty(name="Legacy Label", default="")
    # Whether this stage's base geometry is a SubD control cage (mesh stages).
    # A SubD cage travels as subd.* sections, carrying edge-crease tags.
    subd: BoolProperty(
        name="SubD cage",
        default=False,
        update=_stage_changed,
    )
    # Derived from the modifier's own visibility flags on every pass: a stage is
    # active while its modifier is visible in any context (viewport, render or
    # edit mode), and disabled only when all three are off. Kept as a field so
    # saved files and readers of the record stay coherent; the toggles in the
    # modifiers panel are the control, not a checkbox in the panel.
    enabled: BoolProperty(name="Enabled", default=True)
    # Freeze: no requests — the helpers keep their last output. Pull still
    # refreshes on demand.
    frozen: BoolProperty(name="Frozen", default=False)
    # Owned by the file-wide Play/Pause button: only stages that button froze
    # carry it, so Play resumes those stages and leaves manual or bake holds
    # alone.
    paused_by_all: BoolProperty(name="Paused by all stages", default=False)
    # What the stage consumes. Hello publishes effective `has_stage_in` (at
    # least one enabled Stage In); an absent field means an older client, whose
    # claim is unknown, so the saved mode stays.
    input_mode: EnumProperty(
        name="Input",
        items=(
            (INPUT_PREFIX, "Prefix", "The stage consumes the geometry before its modifier"),
            (
                INPUT_GENERATOR,
                "Generator",
                "The stage has no Stage In and consumes only its parameters",
            ),
        ),
        default=INPUT_PREFIX,
        update=_stage_changed,
    )
    # Whether Grasshopper has an enabled Stage Out for this key. False (missing
    # or disabled) is a one-way stage: Blender still delivers geometry to its
    # Stage In, but there is no answer to wait for or apply. The field is
    # unknown on older clients, so the default keeps the two-way path.
    has_stage_out: BoolProperty(name="Has Stage Out", default=True)
    # True while the stage's native Bake node holds render data. Baking freezes
    # the stage automatically; Clear Bake removes the data and unfreezes it.
    baked: BoolProperty(name="Baked", default=False)
    # The freeze set one bake owns: the baked stage carries the token, and every
    # upstream or downstream stage it froze carries the same token here. Clear
    # Bake matches them, so a stage the user had frozen before the bake is left
    # frozen and a stage with its own bake is never unfrozen by another bake.
    bake_token: StringProperty(name="Bake token", default="")
    frozen_by_bake: StringProperty(name="Frozen by bake", default="")
    # The modifier's persistent_uid, written when the modifier is created or
    # first seen. It is what tells "the modifier was deleted" (the stage goes
    # with it) apart from "the node group was deleted" (the group is rebuilt),
    # which the group-name link alone cannot.
    modifier_uid: IntProperty(name="Modifier", default=0)
    state: StringProperty(name="State", default=STATE_IDLE)
    # The request the stage last asked for: set when a request goes out, never
    # for a frame the scene has merely moved to. `_handle_response` compares an
    # incoming rid against this to recognise the answer the stage is waiting
    # for; a reply for any other request is dropped.
    rid: StringProperty(name="Request ID", default="")
    nonce: IntProperty(name="Nonce", default=0)
    geom_hash: StringProperty(name="Geometry hash", default="")
    applied_out_hash: StringProperty(name="Applied output hash", default="")
    # The mesh topology token the last applied response carried (protocol
    # §4.4), covering the base group and every definition part. Equal to the
    # next response's token and with matching element counts, each mesh helper
    # can take the position-only path without reading its polygon and loop
    # arrays. Empty means no proven topology: old peers, an error, a rebuilt
    # helper, a load or an undo clear it.
    applied_topology: StringProperty(name="Applied topology", default="")
    # Geometry-channel digest of the last objects/1 apply. Equal digest with a
    # changed out_hash means a style/name/membership-only update.
    applied_geometry_hash: StringProperty(name="Applied geometry hash", default="")
    error: StringProperty(name="Last error", default="")
    warnings: StringProperty(name="Warnings", default="")
    # Outbound conversion losses from this stage's prefix (Catmull-Rom comps,
    # missing Bezier handles, unmatched creases, ...). Runtime-only: response
    # warnings stay in `warnings` and are never overwritten by this channel.
    input_warnings: StringProperty(name="Input warnings", default="")
    params: CollectionProperty(type=StageloomParam)


class StageloomStack(bpy.types.PropertyGroup):
    """Per-object stack record. `stack_id` scopes the stage's session state."""

    stack_id: StringProperty(name="Stack ID", default="")
    # Legacy stack-level flag from before SubD became per-stage. Migrated onto
    # every existing stage on the next rebuild and then cleared; kept declared
    # so older files load the setting this property holds.
    subd: BoolProperty(name="Legacy SubD cage", default=False, options={"HIDDEN"})
    stages: CollectionProperty(type=StageloomStage)


def stack_of(obj):
    """The Stageloom stack record for an object, or None when it has no stages."""
    return getattr(obj, "gh_stack", None)


def ensure_stack(obj):
    record = stack_of(obj)
    if record is None:
        return None
    if not record.stack_id:
        record.stack_id = new_stack_id()
    return record


def is_generator(stage):
    """Whether the stage's GH definition has no Stage In.

    A generator consumes only Params: the Blender-side prefix is not part of its
    request, so its request id does not depend on the object's geometry.
    """
    return stage.input_mode == INPUT_GENERATOR


# Blender caps IDProperty names at 63 characters. Parameter ids are normally
# 36-character UUIDs; leave room for the separator and that UUID before falling
# back to a short hash namespace for long user-chosen stage names.
_PARAM_ID_BUDGET = 36
_IDPROPERTY_NAME_LIMIT = 63


def _param_namespace(stage_key):
    readable = "%s/%s/" % (PARAM_PREFIX, stage_key)
    # One byte of slack for a non-ASCII separator is unnecessary (both slashes
    # are ASCII); compare UTF-8 bytes because Blender's limit is byte-based.
    if len(readable.encode("utf-8")) + _PARAM_ID_BUDGET <= _IDPROPERTY_NAME_LIMIT:
        return readable
    digest = hashlib.sha256(stage_key.encode("utf-8")).hexdigest()[:16]
    return "%s/~%s/" % (PARAM_PREFIX, digest)


def param_prop_name(stage_key, param_id):
    return "%s%s" % (_param_namespace(stage_key), param_id)


def stage_prefix(stage_key):
    return _param_namespace(stage_key)


def clear_stage_params(obj, stage_key):
    """Remove the custom properties of one stage (values, not the schema)."""
    prefix = stage_prefix(stage_key)
    for name in list(obj.keys()):
        if name.startswith(prefix):
            del obj[name]


def register():
    register_classes((StageloomParam, StageloomStage, StageloomStack))
    bpy.types.Object.gh_stack = bpy.props.PointerProperty(type=StageloomStack)


def unregister():
    try:
        del bpy.types.Object.gh_stack
    except AttributeError:
        pass
    unregister_classes((StageloomStack, StageloomStage, StageloomParam))
