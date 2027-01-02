"""The N-panel: connection status, stages, parameters.

Icons are Blender's own icon names, the same glyphs the Grasshopper components
carry (see grasshopper/src/gh/icons); where this Blender build lacks one (the
two-way IMPORT_EXPORT glyph on 5.2) the closest built-in is used. Value rows
follow Blender's own layout: a split label/widget column, no icons on the values
themselves, and the standard property decorators.
"""

import bpy

from . import bridge, ops, prefs, props, server as server_mod, stack as stack_mod
from .engine import ENGINE, all_stages
from .registration import safe_unregister

# IMPORT_EXPORT (the two-way glyph) landed after Blender 5.2. Keep the N-panel
# drawable on the declared floor: fall back to the bidirectional arrow when this
# Blender build does not register the newer icon.
_ICON_NAMES = {
    item.identifier
    for item in bpy.types.UILayout.bl_rna.functions["label"].parameters["icon"].enum_items
}
_STAGE_ICON = "IMPORT_EXPORT" if "IMPORT_EXPORT" in _ICON_NAMES else "ARROW_LEFTRIGHT"
_BAKE_ICON = "FILE_CACHE" if "FILE_CACHE" in _ICON_NAMES else "RECORD_ON"
# A generator stage has no Stage In. "NODES" is not an icon in every Blender
# build (5.3 dropped it), so use the geometry-nodes glyph with a floor.
_GENERATOR_ICON = "GEOMETRY_NODES" if "GEOMETRY_NODES" in _ICON_NAMES else "NODE"
# The resolve action gets its own glyph when this build has it.
_DUPLICATE_ICON = "DUPLICATE" if "DUPLICATE" in _ICON_NAMES else "ERROR"
# Blender's own Subdivision Surface modifier glyph for the per-stage SubD toggle.
_SUBD_ICON = "MOD_SUBSURF" if "MOD_SUBSURF" in _ICON_NAMES else "MESH_GRID"
# The file-wide Play/Pause button uses the transport glyphs, with a floor.
_PLAY_ICON = "PLAY"
_PAUSE_ICON = "PAUSE" if "PAUSE" in _ICON_NAMES else "FREEZE"

# One glyph per stage state; kept as data so the headless icon check can cover
# every one of them without drawing the panel.
_STATE_ICONS = {
    stack_mod.STATE_OK: "CHECKMARK",
    stack_mod.STATE_WAITING: "TIME",
    stack_mod.STATE_ERROR: "ERROR",
    stack_mod.STATE_DISCONNECTED: "UNLINKED",
    stack_mod.STATE_DISABLED: "CHECKBOX_DEHLT",
    stack_mod.STATE_FROZEN: "FREEZE",
    stack_mod.STATE_UNBOUND: "GHOST_ENABLED",
    stack_mod.STATE_CONFLICT: _DUPLICATE_ICON,
}

# A stage that fails to draw is logged once per distinct failure, not once per
# redraw: a broken stage redraws continuously (mouse movement is enough) and the
# old unconditional log flooded the console. The entry is cleared when the stage
# draws again, so a recovery followed by a new failure is logged again.
_draw_failures = {}  # stage key -> set of error reprs already logged


def _draw_failure_key(stage):
    return stack_mod.stage_name(stage) or "<unnamed>"


def _note_draw_failure(stage, exc):
    key = _draw_failure_key(stage)
    detail = repr(exc)
    logged = _draw_failures.setdefault(key, set())
    if detail in logged:
        return
    logged.add(detail)
    prefs.log(
        "[stageloom] stage %s panel draw failed: %r" % (key, exc),
        flush=True,
    )


def _clear_draw_failure(stage):
    _draw_failures.pop(_draw_failure_key(stage), None)


def _draw_all_stages(layout):
    """The file-wide Play/Pause button for when no stack object is in view."""
    stages = [stage for _obj, _record, stage in all_stages()]
    if not stages:
        return
    if any(stage.paused_by_all for stage in stages):
        layout.operator(
            "stageloom.toggle_all_stages",
            text="Play all stages",
            icon=_PLAY_ICON,
        )
    elif any(not stage.frozen for stage in stages):
        layout.operator(
            "stageloom.toggle_all_stages",
            text="Pause all stages",
            icon=_PAUSE_ICON,
        )


class STAGELOOM_PT_panel(bpy.types.Panel):
    bl_label = "Stageloom"
    bl_idname = "STAGELOOM_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Stageloom"

    def draw(self, context):
        layout = self.layout
        state = bridge.state

        box = layout.box()
        row = box.row()
        if state["connected"]:
            row.label(text="Connected: %s" % (state["doc"] or "unnamed"), icon="LINKED")
        elif state["listening"]:
            row.label(text="Listening on", icon="PLUGIN")
            row.label(text="ws://127.0.0.1:%d/" % _port())
        else:
            row.label(text="Server not running", icon="UNLINKED")
            row.operator("stageloom.start_server", text="Start Server", icon="PLAY")
        if state.get("error"):
            box.label(text=state["error"], icon="ERROR")
        if state.get("version_error"):
            box.label(text=state["version_error"], icon="ERROR")
        if state.get("version_warning"):
            box.label(text=state["version_warning"], icon="INFO")
        if state.get("notice"):
            box.label(text=state["notice"], icon="INFO")

        obj = context.object
        # Deselect-all can leave the previous active object set; the selection
        # is the truth for "nothing is selected".
        selected = getattr(context, "selected_objects", None)
        if selected is not None and not len(selected):
            obj = None
        record = stack_mod.stack_of(obj) if obj is not None else None
        if obj is not None and obj.type == "SURFACE":
            layout.label(text="Surface objects cannot hold a Stageloom stage", icon="ERROR")
            layout.label(text="Convert it to a mesh first (Object > Convert > Mesh)", icon="INFO")
            return
        if obj is None or obj.type not in ops.STACK_TYPES:
            _draw_all_stages(layout)
            layout.label(text="Select a mesh, curve or point cloud", icon="INFO")
            return
        if record is None or not record.stages:
            layout.operator("stageloom.add_stage", icon="ADD")
            layout.label(text="Add a stage to this object", icon="INFO")
            return

        row = layout.row()
        row.operator("stageloom.add_stage", icon="ADD")
        row.operator("stageloom.push", icon="FILE_REFRESH")

        for index, stage in enumerate(ENGINE.ordered_stages(obj, record)):
            try:
                self.draw_stage(layout, obj, record, stage, index)
            except Exception as exc:
                # One malformed stage must not hide the panels after it: a
                # single bad icon used to abort the whole N-panel draw. Show
                # the failure in place and keep going; the details still go
                # to the console for a bug report (throttled per failure).
                _note_draw_failure(stage, exc)
                box = layout.box()
                box.label(
                    text="%s: panel failed to draw" % stack_mod.stage_name(stage),
                    icon="ERROR",
                )
                box.label(text=str(exc), icon="INFO")
            else:
                _clear_draw_failure(stage)

    def draw_stage(self, layout, obj, record, stage, index):
        box = layout.box()
        row = box.row()
        # The leading glyph is the stage's own unless the stage is disconnected,
        # in which case the connection state takes that position. Pull, Freeze
        # and the mesh-only SubD cage toggle are the actions the modifiers
        # panel cannot offer.
        row.label(text="", icon=_stage_icon(stage))
        row.prop(stage, "name", text="")
        row.operator("stageloom.pull", text="", icon="IMPORT").index = index
        row.operator("stageloom.freeze", text="", icon="FREEZE", depress=stage.frozen).index = index
        if obj.type == "MESH":
            row.operator(
                "stageloom.toggle_subd",
                text="",
                icon=_SUBD_ICON,
                depress=stage.subd,
            ).index = index

        if stage.state == stack_mod.STATE_CONFLICT:
            # Keep a duplicate-name conflict visible right on the card; its
            # full explanation and resolve action live in Diagnostics.
            warning = box.row()
            warning.alert = True
            warning.label(
                text="Duplicate stage name: %s" % stack_mod.stage_name(stage),
                icon=_DUPLICATE_ICON,
            )

        row = box.row()
        if stage.baked:
            row.operator("stageloom.clear_bake", text="Clear Bake", icon=_BAKE_ICON).index = index
            box.label(text=ops.CLEAR_BAKE_WARNING, icon="ERROR")
        else:
            row.operator("stageloom.bake", text="Bake stage", icon=_BAKE_ICON).index = index

        if stage.params:
            params_box = box.box()
            row = params_box.row()
            row.label(text="Parameters", icon="PRESET")
            row.operator("stageloom.key_all", text="Key all").index = index
            # Group labels come from the Param component's Group input; parameters
            # with no group sit directly under the header, in schema order.
            groups = []
            for entry in stage.params:
                group = entry.group or ""
                if group not in groups:
                    groups.append(group)
            for group in groups:
                if group:
                    group_box = params_box.box()
                    group_box.label(text=group)
                    for entry in stage.params:
                        if (entry.group or "") == group:
                            self.draw_param(group_box, obj, stage, entry)
                else:
                    for entry in stage.params:
                        if not entry.group:
                            self.draw_param(params_box, obj, stage, entry)

    def draw_param(self, layout, obj, stage, entry):
        name = stack_mod.param_prop_name(stage.key, entry.param_id)
        if name not in obj:
            return
        # Blender's own layout: a label column and a widget column, aligned, with
        # the property decorators (keyframe diamond, driver badge) on the widget.
        col = layout.column()
        col.use_property_split = True
        col.use_property_decorate = True
        if entry.type == "value_list" and entry.values:
            # A dropdown over the custom property, which stays the real value
            # (keyframable, and what the engine sends). The entry's getter reads
            # it, so this row is a pure read; the schema application clamps a
            # stale index and the setter is the update path.
            col.prop(entry, "value_index", text=entry.label or entry.param_id)
        else:
            # Custom properties are addressed with the bracket syntax in the UI;
            # a bare name (or a slash path) does not resolve.
            col.prop(obj, '["%s"]' % name, text=entry.label or entry.param_id)


class STAGELOOM_PT_diagnostics(bpy.types.Panel):
    """What the add-on actually received, for when the panel and GH disagree.
    Collapsed by default; Blender-style child panel."""

    bl_label = "Diagnostics"
    bl_idname = "STAGELOOM_PT_diagnostics"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Stageloom"
    bl_parent_id = "STAGELOOM_PT_panel"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        state = bridge.state
        layout.label(text="connected: %s" % ("yes" if state["connected"] else "no"))
        layout.label(text="doc: %s" % (state["doc"] or "-"))
        # Trigger, send and apply ages: the difference between "the engine never
        # heard Blender" and "the engine heard it and stayed quiet". A frozen
        # trigger age with the scene being edited is the tell for a mute.
        health = ENGINE.trigger_health()
        layout.label(
            text="trigger %s · sent %s · applied %s"
            % (
                _age_text(health["trigger_age"]),
                _age_text(health["send_age"]),
                _age_text(health["apply_age"]),
            )
        )
        # Work counters, for the quiet viewport: a clone count that climbs while
        # nothing is being edited names the engine as the cost.
        layout.label(
            text="clones %d · applies %d · sends %d"
            % (
                ENGINE.stats()["prefix_clones"],
                ENGINE.stats()["applies"],
                ENGINE.stats()["sends"],
            )
        )
        if state.get("error"):
            layout.label(text=state["error"], icon="ERROR")

        obj = context.object
        record = stack_mod.stack_of(obj) if obj is not None else None
        if record is None or not record.stages:
            layout.label(text="no stage on this object")
            return
        for index, stage in enumerate(ENGINE.ordered_stages(obj, record)):
            box = layout.box()
            box.label(
                text="%s (%s)" % (stack_mod.stage_name(stage), stage.state)
            )
            if stack_mod.is_generator(stage):
                box.label(text="Generator (no Stage In)", icon=_GENERATOR_ICON)
            if not stage.has_stage_out:
                box.label(
                    text="No Stage Out in Grasshopper: output sync is ignored",
                    icon="INFO",
                )
            if stage.key and stage.key != stack_mod.stage_name(stage):
                box.label(text="committed key: %s" % stage.key)
            if stage.label and stage.label != stack_mod.stage_name(stage):
                box.label(text="legacy label: %s" % stage.label)
            if stage.error:
                box.label(text=stage.error, icon="ERROR")
            if stage.state == stack_mod.STATE_CONFLICT:
                box.operator(
                    "stageloom.resolve_duplicate_key",
                    text="Resolve duplicate name",
                    icon=_DUPLICATE_ICON,
                ).index = index
            for line in (stage.warnings or "").split("\n"):
                if line:
                    box.label(text=line, icon="INFO")
            input_warnings = [
                line for line in (stage.input_warnings or "").split("\n") if line
            ]
            if input_warnings:
                box.label(text="Input conversion notes", icon="INFO")
                for line in input_warnings:
                    box.label(text=line, icon="INFO")
            box.label(text="rid: %s" % (stage.rid[-16:] or "-"))
            # The last pass's latencies, so a slow round trip names its slowest
            # part instead of being a black box.
            timing_text = _timing_text(ENGINE.stage_timings(record.stack_id, stage.key))
            if timing_text:
                box.label(text=timing_text, icon="TIME")
            # Only while something is actually slow: an answer outstanding for a
            # second is where a sync fault looks like nothing at all.
            age = ENGINE.waiting_seconds(record.stack_id, stage.key)
            if stage.state == stack_mod.STATE_WAITING and age >= 1.0:
                box.label(text="waiting %.1f s" % age, icon="TIME")
            for entry in stage.params:
                detail = entry.type
                if entry.type == "value_list":
                    detail += " (%d values)" % len([c for c in entry.values.split("\n") if c])
                box.label(text="%s: %s" % (entry.label or entry.param_id, detail))
            # Parameters Grasshopper no longer declares keep their properties
            # and keyframes (protocol §4.2); the list is derived, and purge is
            # explicit.
            orphaned = props.orphans(obj, stage)
            if orphaned:
                box.label(text="Orphans: %d" % len(orphaned), icon="ORPHAN_DATA")
                for name in orphaned:
                    box.label(text=name.rsplit("/", 1)[-1])
                box.operator("stageloom.purge_orphans", icon="TRASH")

        activity = ENGINE.recent_activity(8)
        if activity:
            box = layout.box()
            box.label(text="Recent activity", icon="INFO")
            for line in activity:
                box.label(text=line)


def _age_text(age):
    """One heartbeat age as text: "-" until it has happened (the panel's line)."""
    return "-" if age is None else "%.1f s ago" % age


def _timing_text(timings):
    """The last pass's latencies, in the order one round trip happens."""
    parts = []
    for label, field in (
        ("clone", "prefix_ms"),
        ("encode", "encode_ms"),
        ("answer", "rtt_ms"),
        ("apply", "apply_ms"),
    ):
        value = timings.get(field)
        if value is not None:
            parts.append("%s %.0f ms" % (label, value))
    return " · ".join(parts)


def _state_icon(stage):
    return _STATE_ICONS.get(stage.state, "DOT")


def _stage_icon(stage):
    """The card's leading glyph: the disconnected icon takes the stage's slot."""
    if stage.state == stack_mod.STATE_DISCONNECTED:
        return _state_icon(stage)
    return _STAGE_ICON


def _port():
    """The port the add-on is on: the running server's, or the preference when it
    is not running. Reading only the preference is how the panel came to report a
    saved port while the socket listened on the default."""
    bound = server_mod.SERVER.port
    if bound:
        return bound
    return prefs._pref("port", prefs.DEFAULT_PORT)


def register():
    bpy.utils.register_class(STAGELOOM_PT_panel)
    bpy.utils.register_class(STAGELOOM_PT_diagnostics)


def unregister():
    safe_unregister(STAGELOOM_PT_diagnostics)
    safe_unregister(STAGELOOM_PT_panel)
