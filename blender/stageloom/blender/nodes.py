"""Node groups and modifier wiring.

Each stage owns a node group: one Object Info per helper kind feeding a Join
Geometry and the group output. The group is rebuilt only when its shape changes,
never per tick. Modifier inputs are never set from Python; wiring is through
node values inside the group.
"""

import bpy

from . import helpers, prefs
from . import stack as stack_mod

GROUP_PREFIX = "SL "
MODIFIER_PREFIX = "Stageloom · "
OLD_GROUP_PREFIX = "GHS "
OLD_MODIFIER_PREFIX = "GH · "
# The node group's format. Stamped on every group the builder writes, and
# required by _group_matches: a group from an older build (no stamp, no nested
# chain) is stale even when the object set matches, which is what lets a
# same-hash frame repair a session that has not applied since the format
# changed. Version 4: the stage output passes through a native Bake node, so
# the modifier carries native bake data that renders without Grasshopper.
# Version 5: empty helper kinds are left out of the join (no empty Point Cloud
# or Curve component in the Spreadsheet) and a Set Geometry Name node labels
# the resulting geometry with the authored object's staged name.
# Version 6: each block definition prototype is named with its authored member
# prototype too, so Spreadsheet instance children carry that name and material.
GROUP_FORMAT = 6

# While Blender's native bake job steps frames it holds the evaluated node
# graph. Building, or even inspecting, that graph from `frame_change_post`
# crashes Blender 5.3 when the stage has a nested Instance-on-Points chain.
# A name lookup is safe, so the bake operator holds updates and `ensure_group`
# becomes a lookup-only path for the duration of the job. The graph is built
# before the bake starts.
_group_updates_held = False


def hold_group_updates(hold):
    """Freeze node-group wiring while a native bake job owns the graph."""
    global _group_updates_held
    _group_updates_held = bool(hold)


def group_name(stage_key):
    return "%s%s" % (GROUP_PREFIX, stage_key)


def rename_stage_key(stack_obj, stage, old_key, new_key):
    """Rename the stage's node group and modifier in place for a new key.

    Renaming the group datablock preserves its graph, users and any native bake
    data; the modifier keeps pointing at the same datablock and only its label
    changes. Returns True when a group and/or modifier was renamed.
    """
    renamed = False
    old_group = bpy.data.node_groups.get(group_name(old_key))
    if old_group is not None:
        target = group_name(new_key)
        if old_group.name != target:
            old_group.name = target
        _sync_geometry_names(stack_obj, new_key, old_group)
        renamed = True
    modifier = modifier_of(stack_obj, stage)
    if modifier is not None:
        modifier.name = MODIFIER_PREFIX + new_key
        renamed = True
    return renamed


def migrate_names():
    """Rename pre-Stageloom node groups and modifiers in place."""
    for group in bpy.data.node_groups:
        if group.name.startswith(OLD_GROUP_PREFIX):
            group.name = GROUP_PREFIX + group.name[len(OLD_GROUP_PREFIX):]
    for obj in bpy.data.objects:
        for modifier in obj.modifiers:
            if modifier.name.startswith(OLD_MODIFIER_PREFIX):
                modifier.name = MODIFIER_PREFIX + modifier.name[len(OLD_MODIFIER_PREFIX):]


def ensure_group(stack_obj, stage_key, nested_rows=None, rollback=None):
    """The node group for one stage, wired to all of its helpers and block
    definitions, nested placements included. Returns the group.

    ``nested_rows`` maps a definition index to ``[(target, matrix)]`` — the
    placements of other definitions inside it. Each definition's prototype
    chain is recursive: its own geometry joined with one Instance on Points per
    child definition, fed by the child's chain and the parent's placement cloud
    (its points carry the child index in a ``child`` attribute). Child chains
    are shared, so a nested placement is one instance per row and the graph
    grows with definitions and distinct placements, never with depth.

    ``rollback`` is an optional owner of the failure transaction (the apply
    snapshot or a same-hash repair guard). It is asked for a backup only when
    this call is actually about to rebuild an existing group; on failure it
    owns restoration, so no second snapshot copy is taken here.
    """
    if _group_updates_held:
        # A native bake is running. The group already exists and is wired for
        # the topology the bake started with; touching it here is the crash.
        return bpy.data.node_groups.get(group_name(stage_key))
    helpers_map = helpers.ensure_helpers(stack_obj, stage_key)
    nested_rows = nested_rows or {}
    definitions = _definitions(stack_obj, stage_key, nested_rows)
    signature = _nested_signature(nested_rows)
    geometry_name = _stage_geometry_name(stack_obj, stage_key)
    definition_names = _definition_geometry_names(stack_obj, stage_key)
    name = group_name(stage_key)
    group = bpy.data.node_groups.get(name)
    if group is not None and _group_matches(
        group, helpers_map, definitions, signature, nested_rows,
        geometry_name, definition_names,
    ):
        return group
    existed = group is not None
    external = False
    if group is None:
        group = bpy.data.node_groups.new(name, "GeometryNodeTree")
        backup = None
        group_objects = None
    elif rollback is not None:
        # A rebuild mutates the existing group in place (callers hold its
        # pointer and modifiers point at it). The owner supplies the one
        # copy-on-write backup and restores it if this call or a later writer
        # fails.
        backup, group_objects = rollback.prepare_group_rebuild(group)
        external = True
    else:
        # Direct callers keep the builder's own atomic backup.
        backup = snapshot_group(group)
        group_objects = object_references(group)
    try:
        _build_group(
            group, helpers_map, definitions, nested_rows, signature, stage_key,
            geometry_name, definition_names,
        )
    except BaseException:
        if not existed:
            try:
                bpy.data.node_groups.remove(group)
            except (ReferenceError, RuntimeError):
                pass
        elif not external:
            try:
                restore_group(group, backup, object_names=group_objects)
            finally:
                discard_group_snapshot(backup)
        raise
    else:
        if backup is not None and not external:
            discard_group_snapshot(backup)
    return group


def _helper_has_geometry(obj):
    """Whether a helper object carries geometry worth wiring into the output.

    An empty helper still has a datablock after a response clears that kind;
    joining its Object Info output produces an empty Point Cloud or Curve
    component in Blender's Spreadsheet. Skipping it keeps the output to the
    kinds that actually arrived.
    """
    data = getattr(obj, "data", None)
    if data is None:
        return False
    if obj.type == "MESH":
        return bool(len(data.vertices) or len(data.polygons))
    if obj.type == "CURVE":
        return bool(len(data.splines))
    if obj.type == "POINTCLOUD":
        return bool(len(data.points))
    return False


def _stage_geometry_name(stack_obj, stage_key):
    """The authored name the Spreadsheet should show for this stage's output.

    Objects/1 stages have one named prototype per authored object; the base
    object's prototype is the staged object users see (``Cube-stage.000``).
    Legacy frames without object metadata keep no name node so their geometry
    keeps its previous helper-derived name.
    """
    from . import object_meta

    for prototype in object_meta.owned_prototypes(stack_obj, stage_key):
        record = object_meta.record_prop(prototype) or {}
        if (
            record.get("kind", "geometry") == "geometry"
            and record.get("geometry") == "base"
        ):
            return prototype.name
    for kind in helpers.KINDS:
        helper = helpers.helper_for(stack_obj, stage_key, kind)
        if helper is None:
            continue
        value = helper.get(object_meta.MATERIALIZED_AS_PROP)
        if isinstance(value, str) and value:
            return value
    return ""


def _definition_geometry_names(stack_obj, stage_key):
    """Authored prototype names for each block definition index.

    A definition member is one or more object records whose geometry points at
    that definition. Naming the definition prototype after its first authored
    member keeps the native Spreadsheet child labelled with the staged object
    name (``Sphere-stage.000``) instead of the internal helper datablock.
    """
    from . import object_meta

    found = []
    for prototype in object_meta.owned_prototypes(stack_obj, stage_key):
        record = object_meta.record_prop(prototype) or {}
        if record.get("kind", "geometry") != "geometry":
            continue
        geometry = record.get("geometry")
        if not isinstance(geometry, dict):
            continue
        definition = geometry.get("definition")
        part = geometry.get("part", 0)
        if not isinstance(definition, int) or isinstance(definition, bool):
            continue
        if not isinstance(part, int) or isinstance(part, bool):
            part = 0
        found.append(((definition, part, prototype.name), prototype.name))
    result = {}
    for (definition, _part, _name), prototype_name in sorted(found):
        result.setdefault(definition, prototype_name)
    return result


def _expected_geometry_names(stack_obj, stage_key, geometry_name=None,
                             definition_names=None):
    expected = {}
    if geometry_name is None:
        geometry_name = _stage_geometry_name(stack_obj, stage_key)
    if geometry_name:
        expected["Set Geometry Name"] = geometry_name
    if definition_names is None:
        definition_names = _definition_geometry_names(stack_obj, stage_key)
    for index, name in definition_names.items():
        if name:
            expected["Set Geometry Name def%d" % index] = name
    return expected


def _sync_geometry_names(stack_obj, stage_key, group):
    """Update existing Set Geometry Name nodes in place after a stage rename."""
    expected = _expected_geometry_names(stack_obj, stage_key)
    for node in group.nodes:
        if node.bl_idname != "GeometryNodeSetGeometryName":
            continue
        name = expected.get(node.name)
        if name and node.inputs["Name"].default_value != name:
            node.inputs["Name"].default_value = name


def _build_group(group, helpers_map, definitions, nested_rows, signature,
                 stage_key, geometry_name="", definition_names=None):
    """Write the stage graph into ``group`` (which may already hold old nodes)."""
    group.nodes.clear()
    group.interface.clear()

    join = group.nodes.new("GeometryNodeJoinGeometry")
    join.location = (0.0, 0.0)

    bake = group.nodes.new("GeometryNodeBake")
    bake.name = "Bake"
    bake.location = (200.0, 0.0)
    # The standard Geometry input is a real bake item only when one is declared.
    # Without it the node emits empty geometry, even before a bake, so every
    # stage group carries one.
    bake.bake_items.new(socket_type="GEOMETRY", name="Geometry")

    output = group.nodes.new("NodeGroupOutput")
    output.location = (400.0, 0.0)
    group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")

    y = [0.0]

    def next_row():
        """The next free row of the layout. Node positions are cosmetic; this
        only keeps the builder's output readable."""
        y[0] -= 60.0
        return y[0]

    for kind in helpers.KINDS:
        helper = helpers_map[kind]
        if not _helper_has_geometry(helper):
            continue
        info = group.nodes.new("GeometryNodeObjectInfo")
        info.location = (-200.0, next_row())
        info.inputs["Object"].default_value = helper
        # The helper data is stack-local; Relative gives wrong coordinates.
        info.transform_space = "ORIGINAL"
        group.links.new(info.outputs["Geometry"], join.inputs["Geometry"])

    wired = _wired_edges(definitions, nested_rows)
    _note_skipped(stage_key, definitions, nested_rows, wired)

    def rotation_scale(iono):
        """Wire a placement cloud's rotation and scale by name. The implicit
        attribute fallback does not fire for datablock-backed attributes
        (probed 2026-10-16), so both are linked explicitly. The write path
        always puts both attributes on a cloud with rows, so a
        missing-attribute default cannot degenerate a transform."""
        rotation = group.nodes.new("GeometryNodeInputNamedAttribute")
        rotation.location = (-100.0, next_row())
        rotation.data_type = "QUATERNION"
        rotation.inputs["Name"].default_value = "rotation"
        group.links.new(rotation.outputs["Attribute"], iono.inputs["Rotation"])

        scale = group.nodes.new("GeometryNodeInputNamedAttribute")
        scale.location = (-100.0, next_row())
        scale.data_type = "FLOAT_VECTOR"
        scale.inputs["Name"].default_value = "scale"
        group.links.new(scale.outputs["Attribute"], iono.inputs["Scale"])

    prototype_by_index = {}

    definition_names = definition_names or {}

    def prototype_join(index):
        """The node chain for one definition's content: its own per-kind
        objects joined with one Instance-on-Points per wired child, each fed by
        the placement points that name it. Memoized, so a DAG shares one chain
        per definition (the graph does not grow per level), and a child's
        geometry stays a reference (no baked copies)."""
        existing = prototype_by_index.get(index)
        if existing is not None:
            return existing
        proto = group.nodes.new("GeometryNodeJoinGeometry")
        proto.location = (-800.0, next_row())
        prototype_by_index[index] = proto
        objects, _cloud, nested = definitions.get(index, ([], None, None))
        for obj in objects:
            if not _helper_has_geometry(obj):
                continue
            info = group.nodes.new("GeometryNodeObjectInfo")
            info.location = (-1200.0, next_row())
            info.inputs["Object"].default_value = obj
            info.transform_space = "ORIGINAL"
            group.links.new(info.outputs["Geometry"], proto.inputs["Geometry"])
        for target in wired.get(index, []):
            child = prototype_join(target)
            points = group.nodes.new("GeometryNodeObjectInfo")
            points.location = (-1400.0, next_row())
            points.inputs["Object"].default_value = nested
            points.transform_space = "ORIGINAL"
            # Select this child's placements: the cloud's ``child`` attribute
            # names the definition each point places.
            selector = group.nodes.new("FunctionNodeCompare")
            selector.location = (-1100.0, next_row())
            selector.data_type = "INT"
            selector.operation = "EQUAL"
            selector.inputs["B"].default_value = target
            child_attr = group.nodes.new("GeometryNodeInputNamedAttribute")
            child_attr.location = (-1200.0, next_row())
            child_attr.data_type = "INT"
            child_attr.inputs["Name"].default_value = "child"
            group.links.new(child_attr.outputs["Attribute"], selector.inputs["A"])
            iono = group.nodes.new("GeometryNodeInstanceOnPoints")
            iono.location = (-1000.0, next_row())
            group.links.new(points.outputs["Geometry"], iono.inputs["Points"])
            group.links.new(child.outputs["Geometry"], iono.inputs["Instance"])
            group.links.new(selector.outputs["Result"], iono.inputs["Selection"])
            rotation_scale(iono)
            group.links.new(iono.outputs["Instances"], proto.inputs["Geometry"])
        name = definition_names.get(index, "")
        if name:
            set_name = group.nodes.new("GeometryNodeSetGeometryName")
            set_name.name = "Set Geometry Name def%d" % index
            set_name.label = "Set Geometry Name"
            set_name.location = (-600.0, next_row())
            set_name.inputs["Name"].default_value = name
            group.links.new(proto.outputs["Geometry"], set_name.inputs["Geometry"])
            prototype_by_index[index] = set_name
            return set_name
        return proto

    for index in sorted(definitions):
        _objects, cloud, _nested = definitions[index]
        if cloud is None:
            # No top-level rows: the chain is only reached through a parent's
            # placements.
            continue
        iono = group.nodes.new("GeometryNodeInstanceOnPoints")
        iono.location = (0.0, next_row())
        group.links.new(prototype_join(index).outputs["Geometry"], iono.inputs["Instance"])

        pinfo = group.nodes.new("GeometryNodeObjectInfo")
        pinfo.location = (-200.0, next_row())
        pinfo.inputs["Object"].default_value = cloud
        pinfo.transform_space = "ORIGINAL"
        group.links.new(pinfo.outputs["Geometry"], iono.inputs["Points"])

        rotation_scale(iono)

        group.links.new(iono.outputs["Instances"], join.inputs["Geometry"])

    if geometry_name:
        set_name = group.nodes.new("GeometryNodeSetGeometryName")
        set_name.name = "Set Geometry Name"
        set_name.label = "Set Geometry Name"
        set_name.location = (100.0, -60.0)
        set_name.inputs["Name"].default_value = geometry_name
        group.links.new(join.outputs["Geometry"], set_name.inputs["Geometry"])
        group.links.new(set_name.outputs["Geometry"], bake.inputs["Geometry"])
    else:
        group.links.new(join.outputs["Geometry"], bake.inputs["Geometry"])
    group.links.new(bake.outputs["Geometry"], output.inputs["Geometry"])
    group["gh_stack_nested"] = signature
    group["gh_stack_format"] = GROUP_FORMAT


def snapshot_group(group):
    """A copy of a stage node group for rollback (copy-on-write in Blender)."""
    return group.copy()


def object_references(group):
    """``{node name: object name}`` for the group's Object Info nodes.

    Blender clears an Object Info node's Object pointer when its target object
    is deleted during a failed apply. Recording the names separately lets
    rollback re-link the restored nodes after the objects themselves have been
    restored.
    """
    references = {}
    if group is None:
        return references
    for node in group.nodes:
        if node.bl_idname != "GeometryNodeObjectInfo":
            continue
        try:
            obj = node.inputs["Object"].default_value
        except (AttributeError, KeyError):
            continue
        if obj is not None:
            references[node.name] = obj.name
    return references


def discard_group_snapshot(snapshot):
    """Drop one snapshot returned by :func:`snapshot_group`."""
    if snapshot is None:
        return
    try:
        if snapshot.name in bpy.data.node_groups:
            bpy.data.node_groups.remove(snapshot)
    except (ReferenceError, RuntimeError):
        pass


def restore_group(group, snapshot, object_names=None):
    """Restore ``group`` in place from a :func:`snapshot_group` copy.

    Keeps the live node-group datablock and its modifiers intact while
    clearing any half-built nodes, links, interface sockets and custom
    properties. The builder's graph vocabulary is small (Geometry Nodes with
    plain scalar/enum/pointer socket defaults); every writable scalar property
    and socket default is copied so a failure between any two builder steps
    restores the exact previous tree.
    """
    group.nodes.clear()
    group.interface.clear()
    for key in list(group.keys()):
        try:
            del group[key]
        except (KeyError, RuntimeError, TypeError):
            pass
    for key, value in snapshot.items():
        try:
            group[key] = value
        except (RuntimeError, TypeError, ValueError):
            pass
    for item in snapshot.interface.items_tree:
        if getattr(item, "item_type", "SOCKET") != "SOCKET":
            continue
        try:
            new_item = group.interface.new_socket(
                name=item.name, in_out=item.in_out, socket_type=item.socket_type
            )
            if getattr(item, "description", ""):
                new_item.description = item.description
            for attr in ("default_value",):
                if hasattr(item, attr):
                    try:
                        setattr(new_item, attr, getattr(item, attr))
                    except (AttributeError, TypeError, ValueError):
                        pass
        except (AttributeError, TypeError, ValueError, RuntimeError):
            continue

    by_name = {}
    skip_props = {
        "rna_type", "name", "bl_idname", "bl_label", "bl_description",
        "bl_icon", "bl_static_type", "bl_width_default", "bl_width_min",
        "bl_width_max", "bl_height_default", "bl_height_min", "bl_height_max",
    }
    for source in snapshot.nodes:
        try:
            target = group.nodes.new(source.bl_idname)
        except (TypeError, RuntimeError):
            continue
        target.name = source.name
        by_name[source.name] = target
        for prop in source.bl_rna.properties:
            name = prop.identifier
            if (prop.is_readonly or name in skip_props
                    or prop.type in ("COLLECTION", "POINTER")):
                continue
            try:
                value = getattr(source, name)
            except (AttributeError, ReferenceError, RuntimeError):
                continue
            try:
                if prop.type == "STRING":
                    setattr(target, name, value)
                elif prop.type in ("BOOLEAN", "INT", "FLOAT", "ENUM"):
                    setattr(target, name, tuple(value) if getattr(prop, "is_array", False) else value)
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass
        if hasattr(source, "bake_items") and hasattr(target, "bake_items"):
            try:
                items = list(source.bake_items)
            except (AttributeError, ReferenceError, RuntimeError):
                items = []
            for item in items:
                try:
                    target.bake_items.new(
                        socket_type=item.socket_type, name=item.name
                    )
                except (AttributeError, TypeError, ValueError, RuntimeError):
                    pass
        try:
            source_inputs = list(source.inputs)
            target_inputs = list(target.inputs)
        except (AttributeError, ReferenceError, RuntimeError):
            source_inputs, target_inputs = [], []
        for source_input, target_input in zip(source_inputs, target_inputs):
            if not (hasattr(source_input, "default_value")
                    and hasattr(target_input, "default_value")):
                continue
            try:
                value = source_input.default_value
            except (AttributeError, ReferenceError, RuntimeError):
                continue
            try:
                target_input.default_value = value
            except (AttributeError, TypeError, ValueError, RuntimeError):
                try:
                    target_input.default_value = tuple(value)
                except (AttributeError, TypeError, ValueError, RuntimeError):
                    pass

    for link in snapshot.links:
        from_node = by_name.get(link.from_node.name)
        to_node = by_name.get(link.to_node.name)
        if from_node is None or to_node is None:
            continue
        from_index = _socket_index(link.from_node.outputs, link.from_socket)
        to_index = _socket_index(link.to_node.inputs, link.to_socket)
        if from_index is None or to_index is None:
            continue
        try:
            group.links.new(from_node.outputs[from_index], to_node.inputs[to_index])
        except (AttributeError, IndexError, TypeError, RuntimeError):
            pass

    if object_names:
        for node in group.nodes:
            if node.bl_idname != "GeometryNodeObjectInfo":
                continue
            name = object_names.get(node.name)
            if not name:
                continue
            obj = bpy.data.objects.get(name)
            if obj is None:
                continue
            try:
                node.inputs["Object"].default_value = obj
            except (AttributeError, KeyError, TypeError, RuntimeError):
                pass


def restore_group_snapshot(name, original_pointer, snapshot, object_names=None):
    """Restore ``snapshot`` into the live group or a fresh datablock replacement.

    If the group was replaced while the transaction ran, the replacement is
    removed first so the name resolves to the restored copy. Returns the group.
    """
    group = bpy.data.node_groups.get(name)
    if group is not None and (
        original_pointer is None or group.as_pointer() != original_pointer
    ):
        try:
            bpy.data.node_groups.remove(group)
        except (ReferenceError, RuntimeError):
            pass
        group = None
    if group is None:
        group = bpy.data.node_groups.new(name, "GeometryNodeTree")
    restore_group(group, snapshot, object_names=object_names)
    discard_group_snapshot(snapshot)
    return group


def _socket_index(sockets, wanted):
    try:
        socket_list = list(sockets)
    except (ReferenceError, RuntimeError):
        return None
    for index, socket in enumerate(socket_list):
        if socket == wanted:
            return index
    wanted_identifier = getattr(wanted, "identifier", None)
    for index, socket in enumerate(socket_list):
        if socket.identifier == wanted_identifier:
            return index
    return None


def _nested_signature(nested_rows):
    """A deterministic string of the nested structure — which definition nests
    which — stored on the group so a changed structure rebuilds it instead of
    leaving a stale chain. Transform values are deliberately not part of it:
    the placement clouds carry them, so moving a nested placement updates the
    drawing without rebuilding the graph."""
    parts = []
    for index in sorted(nested_rows or {}):
        targets = sorted(set(target for target, _matrix in nested_rows[index]))
        if targets:
            parts.append("%d>%s" % (index, ",".join(str(target) for target in targets)))
    return ";".join(parts)


def _wired_edges(definitions, nested_rows):
    """The nested placements the builder wires: ``{index: [target, ...]}`` with
    duplicate targets collapsed, targets the response does not carry dropped,
    and edges that would close a cycle skipped. One source of truth for the
    builder and for :func:`_group_matches`, so a chain that dropped an edge is
    not taken for a stale group on every pass."""
    edges = []
    for index in sorted(nested_rows or {}):
        if index not in definitions:
            continue
        for target in sorted(set(target for target, _matrix in nested_rows[index])):
            if target in definitions:
                edges.append((index, target))
    wired = {}
    for source, target in edges:
        if _has_path(wired, target, source):
            continue
        wired.setdefault(source, []).append(target)
    return wired


def _has_path(wired, start, goal):
    """Whether ``start`` reaches ``goal`` over already-wired edges. A self edge
    counts: start == goal."""
    stack = [start]
    seen = set()
    while stack:
        node = stack.pop()
        if node == goal:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(wired.get(node, ()))
    return False


def _note_skipped(stage_key, definitions, nested_rows, wired):
    """Report the nested placements the wiring drops: a definition placed
    inside itself, or an edge that would close a cycle. A target the response
    does not carry is left to the apply path, which already reports it."""
    for index in sorted(nested_rows or {}):
        accepted = set(wired.get(index, []))
        for target in sorted(set(t for t, _matrix in nested_rows[index])):
            if target in accepted or target not in definitions:
                continue
            if target == index:
                prefs.log(
                    "[stageloom] %s: nested block %d is inside itself; the placement is skipped"
                    % (stage_key, index),
                    flush=True,
                )
            else:
                prefs.log(
                    "[stageloom] %s: the placement of block %d inside block %d would close "
                    "a cycle; the placement is skipped" % (stage_key, target, index),
                    flush=True,
                )


def _definitions(stack_obj, stage_key, nested_rows=None):
    """The stage's block definitions: index -> (prototype objects, top-level row
    cloud or None, nested placement cloud or None). A definition only a parent
    instances has no top cloud, so no chain of its own is drawn; one that nests
    children gets a nested cloud even before the first apply fills it, so a
    rebuilt chain still wires.

    ``objects`` is the definition's per-part, per-kind helpers in part order: a
    multi-part definition contributes every part to its prototype join, which is
    what keeps the parts together in one block (§5.2).
    """
    top = helpers.instance_clouds(stack_obj, stage_key)
    nested = helpers.nested_clouds(stack_obj, stage_key)
    rows = nested_rows or {}
    definitions = {}
    for index in sorted(helpers.definition_collections(stack_obj, stage_key)):
        _collection, part_objects = helpers.ensure_definition_layout(
            stack_obj, stage_key, index
        )
        objects = [
            part_objects[part][kind]
            for part in range(len(part_objects))
            for kind in helpers.KINDS
        ]
        if index not in nested and rows.get(index):
            # The apply path normally wrote it already; ensuring it here keeps
            # a rebuilt chain wired (empty until the next apply).
            nested[index] = helpers.ensure_nested_cloud(stack_obj, stage_key, index)
        definitions[index] = (objects, top.get(index), nested.get(index))
    return definitions


def _reachable(definitions, wired):
    """The definitions the builder actually wires: those with a top-level row
    cloud, plus everything their nested placements reference, transitively. A
    definition no row reaches gets no chain, so it must not be expected in the
    group either (otherwise every apply would see a mismatch and rebuild)."""
    reachable = set()
    stack = [
        index
        for index, (_objects, cloud, _nested) in definitions.items()
        if cloud is not None
    ]
    while stack:
        index = stack.pop()
        if index in reachable or index not in definitions:
            continue
        reachable.add(index)
        for target in (wired or {}).get(index, []):
            if target not in reachable:
                stack.append(target)
    return reachable


def _group_matches(group, helpers_map, definitions, signature="", nested_rows=None,
                   geometry_name=None, definition_names=None):
    """Whether the group already reads exactly this set of non-empty objects,
    the same nested structure, the current format, has the stage Bake node,
    and names the output with the expected staged geometry name."""
    if group.get("gh_stack_format") != GROUP_FORMAT:
        return False
    bake = next((node for node in group.nodes if node.bl_idname == "GeometryNodeBake"), None)
    if bake is None or not any(item.socket_type == "GEOMETRY" for item in bake.bake_items):
        return False
    if group.get("gh_stack_nested") != signature:
        return False
    wired = _wired_edges(definitions, nested_rows)
    expected = {
        helper for helper in helpers_map.values()
        if helper is not None and _helper_has_geometry(helper)
    }
    for index in _reachable(definitions, wired):
        objects, cloud, nested = definitions[index]
        expected.update(obj for obj in objects if _helper_has_geometry(obj))
        if cloud is not None:
            expected.add(cloud)
        if nested is not None and wired.get(index):
            expected.add(nested)
    referenced = set()
    name_nodes = []
    for node in group.nodes:
        if node.bl_idname == "GeometryNodeSetGeometryName":
            name_nodes.append(node)
        if node.bl_idname != "GeometryNodeObjectInfo":
            continue
        obj = node.inputs["Object"].default_value
        if obj is not None:
            referenced.add(obj)
    if referenced != expected:
        return False
    if geometry_name is not None or definition_names is not None:
        expected_names = {}
        if geometry_name:
            expected_names["Set Geometry Name"] = geometry_name
        for index, name in (definition_names or {}).items():
            if name:
                expected_names["Set Geometry Name def%d" % index] = name
        actual_names = {
            node.name: node.inputs["Name"].default_value for node in name_nodes
        }
        if actual_names != expected_names:
            return False
    return True


def group_reads_stage_helpers(group, stack_obj, stage_key):
    """Whether ``group`` references every base helper object of a stage.

    Definition prototypes and row clouds are not inspected here; this is the
    minimal "is the existing survivor group still wired to its helpers" check.
    """
    if group is None:
        return False
    referenced = {
        node.inputs["Object"].default_value
        for node in group.nodes
        if node.bl_idname == "GeometryNodeObjectInfo"
        and node.inputs["Object"].default_value is not None
    }
    return all(
        helper is None or not _helper_has_geometry(helper) or helper in referenced
        for helper in (
            helpers.helper_for(stack_obj, stage_key, kind) for kind in helpers.KINDS
        )
    )


def ensure_modifier(stack_obj, stage):
    """The GN modifier on the stack object for one stage, inserted after the
    active modifier, or after the last GH stage when there is no active one.

    The flag seed is the only place the add-on writes a modifier's visibility:
    from then on the three toggles in the modifiers panel are the control (plan
    §11), and the engine reads them back instead of writing them."""
    group = ensure_group(stack_obj, stage.key)
    # A new stage always gets its own modifier, even when its name duplicates
    # another stage's name and therefore its node group. Reusing the existing
    # modifier would leave one of the two conflicting records with no anchor.
    modifier = stack_obj.modifiers.new(
        name=MODIFIER_PREFIX + stack_mod.stage_name(stage), type="NODES"
    )
    modifier.node_group = group
    modifier.show_viewport = stage.enabled
    modifier.show_render = stage.enabled
    modifier.show_in_editmode = stage.enabled
    stage.modifier_uid = modifier.persistent_uid

    # Position: right after the active modifier, else at the end.
    order = [m.name for m in stack_obj.modifiers]
    if order and stack_obj.modifiers.active is not None and stack_obj.modifiers.active.name in order:
        at = order.index(stack_obj.modifiers.active.name) + 1
    else:
        at = len(order)
    if order.index(modifier.name) != at:
        stack_obj.modifiers.move(order.index(modifier.name), min(at, len(order) - 1))
    return modifier


def modifier_for(stack_obj, stage_key):
    """The stage's modifier, found through its node group name. Modifiers do not
    accept ID properties in Blender 5.2, so the group name is the link."""
    wanted = group_name(stage_key)
    for mod in stack_obj.modifiers:
        if mod.type == "NODES" and mod.node_group is not None and mod.node_group.name == wanted:
            return mod
    return None


def modifier_uid_count(stack_obj, uid):
    """How many modifiers carry one persistent uid. More than one is ambiguous:
    guessing would repair the wrong stage onto the wrong modifier."""
    if not uid:
        return 0
    count = 0
    for mod in stack_obj.modifiers:
        if mod.persistent_uid == uid:
            count += 1
    return count


def modifier_of(stack_obj, stage):
    """The stage's modifier, found by its persistent uid first.

    The uid survives a deleted or swapped node group — which leaves the modifier
    in place with ``node_group`` None — so it can tell "the modifier was
    deleted" (the stage goes with it) apart from "the group was deleted" (the
    group is rebuilt); the group-name link alone cannot. The name link stays as
    the fallback for records saved before the uid existed. (Object duplication
    copies the uid verbatim in Blender 5.2, so a duplicate resolves through the
    per-object search either way.)

    A repeated uid is ambiguous. Prefer the match whose node group names this
    stage; if that still leaves more than one, return None rather than adopting
    another stage's modifier.
    """
    uid = getattr(stage, "modifier_uid", 0)
    if uid:
        matches = [mod for mod in stack_obj.modifiers if mod.persistent_uid == uid]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            wanted = group_name(stage.key)
            named = [
                mod for mod in matches
                if mod.type == "NODES" and mod.node_group is not None
                and mod.node_group.name == wanted
            ]
            if len(named) == 1:
                return named[0]
            return None
    return modifier_for(stack_obj, stage.key)


def modifier_name_candidates(stack_obj, stage):
    """Every unattached modifier whose creation name could belong to the stage.

    Blender's duplicate names (``... .001``) share the creation-name prefix. A
    record saved before the uid existed has no other link once its node group is
    gone, so these are its possible modifiers. More than one is ambiguous, but
    even then the stage must be kept: a name collision is not proof that the
    modifier was deleted.
    """
    wanted = MODIFIER_PREFIX + stack_mod.stage_name(stage)
    matches = []
    for mod in stack_obj.modifiers:
        if mod.type != "NODES" or mod.node_group is not None:
            continue
        if mod.name == wanted or mod.name.startswith(wanted + "."):
            matches.append(mod)
    return matches


def modifier_by_name(stack_obj, stage):
    """Last-resort finder for a record saved before the uid existed whose node
    group is gone too, when the group-name link has nothing to match: the
    modifier's creation name (``Stageloom · <label>``). Only an *unattached* modifier
    (``node_group`` None) qualifies — one that still holds a group belongs to
    whoever owns that group's name — and binding it attaches a group, so a
    second same-label stage cannot claim the same modifier afterwards.

    Return a match only when exactly one unattached modifier fits, so two
    same-label stages cannot claim each other. Callers deciding whether the
    stage still exists must use :func:`modifier_name_candidates`: an ambiguous
    name is still evidence the modifier is there.
    """
    matches = modifier_name_candidates(stack_obj, stage)
    return matches[0] if len(matches) == 1 else None


def modifier_active(modifier):
    """Whether a stage modifier is visible in any context: viewport, render, or
    edit mode. All three off is what "disabled" means."""
    return bool(modifier.show_viewport or modifier.show_render or modifier.show_in_editmode)


def bind_modifier(stack_obj, stage, modifier):
    """Point a stage's modifier at its node group, rebuilding the group when the
    datablock is gone. Never moves or renames the modifier. Returns True when
    the group had to be (re)built."""
    wanted = group_name(stage.key)
    group = modifier.node_group
    if group is not None and group.name == wanted:
        return False
    modifier.node_group = ensure_group(stack_obj, stage.key)
    return True


def remove_orphan_group(stage_key):
    """Drop a stage's node group once nothing references it (the stage was
    removed by deleting its modifier)."""
    group = bpy.data.node_groups.get(group_name(stage_key))
    if group is not None and group.users == 0:
        bpy.data.node_groups.remove(group)
