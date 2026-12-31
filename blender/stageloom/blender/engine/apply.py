"""Response sections to hidden helpers: geometry, attributes and instances."""

import time

import bpy
import numpy as np

from ...core import codec, hashing, objects as core_objects
from .. import validation
from .. import geometry_io, helpers, nodes, object_apply, prefs
from ..geometry_io import attributes as geometry_attributes
from .. import stack as stack_mod
from .apply_rollback import ApplySnapshot
from .lifecycle import _ordered_stages
from .request import _bump_id
from .runtime import ENGINE


def _warnings_text(header):
    """The response's warnings as one line each (protocol §4.4)."""
    lines = []
    for warning in header.get("warnings") or []:
        if isinstance(warning, dict):
            text = warning.get("message") or warning.get("code")
        else:
            text = str(warning)
        if text:
            lines.append(text)
    return "\n".join(lines)


def _definition_helper(obj, stage, index, kind, part=None):
    return bpy.data.objects.get(
        helpers.definition_name(obj, stage.key, index, kind, part=part)
    )


def _invalidate_prefix_batch(obj, stage):
    """Drop the prefix batch entries an apply made stale.

    A prefix ends just before its stage's modifier, so a written output only
    changes the prefixes *below* the writing stage in the modifier stack.
    Entries above it — and the stage's own entry, whose prefix does not contain
    its output — stay valid for the rest of the pass. Stack order is
    authoritative: the stage record keeps creation order and a dragged modifier
    must not make an upstream stage look downstream (or the reverse).
    """
    record = stack_mod.stack_of(obj)
    if record is None:
        ENGINE.prefix_batch.pop((obj.as_pointer(), stage.key), None)
        return
    ordered = _ordered_stages(obj, record)
    try:
        position = ordered.index(stage)
    except ValueError:
        # A stale response for a stage no longer in the record: only its own
        # entry can be named safely.
        ENGINE.prefix_batch.pop((obj.as_pointer(), stage.key), None)
        return
    pointer = obj.as_pointer()
    for candidate in ordered[position + 1:]:
        ENGINE.prefix_batch.pop((pointer, candidate.key), None)


_LEGACY_DEFINITIONS = object()


def _geometry_groups(sections):
    """The response's base and definition geometry entries, by helper kind.

    One grouping owner for the full apply and the channel inventory, so both
    see the same sections/parts/definitions.
    """
    base = {"mesh": [], "curves": [], "points": []}
    groups = {}
    for name, values in sections.items():
        index, part, rest = _definition_split(name)
        if index is not None:
            if part is None and rest.startswith("inst."):
                continue  # handled with the other row pairs
            bucket = _kind_of(rest)
            if bucket is not None:
                entry = groups.setdefault(
                    (index, part if part is not None else 0),
                    {"mesh": [], "curves": [], "points": []},
                )
                entry[bucket].append((rest, values))
            continue
        if name.startswith("inst."):
            continue
        bucket = _kind_of(name)
        if bucket is not None:
            base[bucket].append((name, values))
    return base, groups


def _row_pair(sections, prefix, log=True):
    """The raw ``inst.*`` row pair ``(refs, transforms, count)`` or None.

    One parse of the pair's completeness, dtype and length rules for the full
    apply (which materializes matrices) and the same-hash inventory (which only
    needs refs and row counts). Warnings are logged only by the apply path.
    Both halves are all-or-nothing, matching C# ``InstanceBuild.ReadRows``: a
    mismatched pair drops every row instead of truncating to the shorter side.
    """
    refs = sections.get(prefix + "inst.ref_def")
    mats = sections.get(prefix + "inst.transforms")
    if refs is None and mats is None:
        return None
    if refs is None or mats is None:
        if log:
            prefs.log(
                "[stageloom] %sinst.* rows are incomplete (ref_def=%s, transforms=%s); skipped"
                % (prefix, refs is not None, mats is not None),
                flush=True,
            )
        return None
    count, problem = validation.validate_row_pair(
        refs, mats,
        prefix + "inst.ref_def", prefix + "inst.transforms",
    )
    if problem is not None:
        if log:
            prefs.log(
                "[stageloom] %sinst.* rows rejected (%s); all rows skipped"
                % (prefix, problem),
                flush=True,
            )
        return None
    if count == 0:
        return None
    return refs, mats, count


def _rows_from_summary(summary):
    """Materialize one row summary as ``[(target, matrix)]`` for the apply."""
    if summary is None:
        return []
    refs, mats, count = summary
    matrices = np.asarray(mats, dtype=np.float32).reshape(-1, 16)
    return [(int(refs[row]), matrices[row]) for row in range(count)]


def _summary_counts(summary):
    """The row count per definition index in one row summary."""
    counts = {}
    if summary is None:
        return counts
    refs, _mats, count = summary
    for row in range(count):
        target = int(refs[row])
        counts[target] = counts.get(target, 0) + 1
    return counts


def _nested_row_summaries(sections, log=True):
    """Every definition's raw nested row summary, keyed by definition index."""
    scopes = {}
    for name in sections:
        index, part, rest = _definition_split(name)
        if index is not None and part is None and rest.startswith("inst."):
            scopes.setdefault(index, None)
    return {
        index: _row_pair(sections, "idef.%d." % index, log=log)
        for index in scopes
    }


def _attribute_plan(sections, attributes, parts_by_index):
    """The generic attributes each helper target owns, in apply order.

    Both ``_apply_attributes`` and the channel inventory use this map: a
    target's entries are already filtered to the mesh/subd group the response
    actually selected, and every definition part gets a target even when it
    has no attributes (so stale generic attributes are pruned).
    """
    kinds = {"mesh": "mesh", "subd": "mesh", "pts": "points"}
    grouped = {}
    for descriptor in attributes or []:
        kind = kinds.get(descriptor.get("group"))
        if kind is None:
            continue
        values = sections.get(descriptor.get("section"))
        if values is None:
            continue
        offsets = sections.get(descriptor.get("offsets")) if descriptor.get("offsets") else None
        definition = descriptor.get("definition")
        part = descriptor.get("part")
        grouped.setdefault((definition, part, kind), []).append(
            (descriptor, values, offsets)
        )

    targets = {(None, None, "mesh"), (None, None, "points")}
    for index, parts in sorted(parts_by_index.items()):
        for part in range(parts):
            key_part = part if parts > 1 else None
            targets.add((int(index), key_part, "mesh"))
            targets.add((int(index), key_part, "points"))
    targets.update(grouped)

    def order(target):
        definition, part, kind = target
        if definition is None:
            return (0, -1, -1, kind)
        return (
            1,
            int(definition),
            -1 if part is None else int(part),
            kind,
        )

    selected_mesh = {}

    def selected_group(definition, part):
        key = (definition, part)
        if key not in selected_mesh:
            parts = parts_by_index.get(int(definition), 1) if definition is not None else 1
            selected_mesh[key] = _selected_mesh_group(
                sections, definition, part=part, parts=parts
            )
        return selected_mesh[key]

    plan = {}
    for target in sorted(targets, key=order):
        definition, part, kind = target
        entries = grouped.get(target, [])
        if kind == "mesh" and entries:
            chosen = selected_group(definition, part)
            if chosen is not None:
                entries = [
                    entry
                    for entry in entries
                    if (entry[0].get("group") or "") == chosen
                ]
        plan[target] = entries
    return plan


def metadata_header(header):
    """The optional objects/1 header metadata, or None for a legacy frame."""
    if not isinstance(header, dict):
        return None
    keys = ("objects", "collections", "materials")
    if not any(header.get(key) is not None for key in keys):
        return None
    result = {}
    for key in keys + ("material_indices",):
        if key in header and header[key] is not None:
            result[key] = header[key]
    return result


def _validate_metadata(metadata_header_value, table, definitions, sections,
                       note):
    if metadata_header_value is None:
        return None
    definitions_list = []
    if isinstance(definitions, list):
        for index, entry in enumerate(definitions):
            if isinstance(entry, dict):
                definitions_list.append({
                    "name": entry.get("name", ""),
                    "parts": table.get(index, 1),
                })
    else:
        limit = (max(table) + 1) if table else 0
        definitions_list = [
            {"name": "", "parts": table.get(index, 1)} for index in range(limit)
        ]
    try:
        objects, collections, materials, _valid = core_objects.validate_metadata(
            metadata_header_value, definitions=definitions_list, note=note
        )
    except core_objects.MetadataError as exc:
        raise geometry_io.GeometryIOError(str(exc))
    valid_indices = validation.validate_material_indices(
        metadata_header_value.get("material_indices"), table, sections,
        note=note,
    )
    object_count = len(objects)
    section_map = validation.index_sections(sections)
    for name, values in section_map.items():
        prefix = None
        if name == "inst.object":
            prefix = ""
        elif isinstance(name, str) and name.startswith("idef."):
            index, part, rest = _definition_split(name)
            if index is not None and part is None and rest == "inst.object":
                prefix = "idef.%d." % index
        if prefix is None:
            continue
        refs = sections.get(prefix + "inst.ref_def")
        _count, problem = validation.validate_row_objects(
            refs, values, object_count,
            ref_name=prefix + "inst.ref_def", object_name=name,
        )
        if problem is not None:
            raise geometry_io.GeometryIOError(problem)
    return {
        "objects": objects,
        "collections": collections,
        "materials": materials,
        "material_indices": valid_indices,
        "parts_by_index": table,
    }


def _response_plan(sections, attributes, definitions, stage_key, log=True,
                   metadata_header_value=None):
    """Validate and derive the complete state one response owns.

    The plan is the single inventory source: geometry groups, definitions,
    attributes, instance rows and optional objects/1 metadata are all derived
    here, then the full apply writes it and the same-hash repair check compares
    Blender state against it. All semantic validation happens here, before any
    Blender data is mutated.
    """
    table, strict = _definition_table(definitions, sections)
    validation.validate_sections(sections, vectorized=True)

    def descriptor_note(message):
        if log:
            prefs.log(
                "[stageloom] %s: %s" % (stage_key, message),
                flush=True,
            )

    metadata = None
    if metadata_header_value is not None:
        metadata = _validate_metadata(
            metadata_header_value, table, definitions, sections, descriptor_note
        )
    valid_attributes = validation.validate_frame_descriptors(
        attributes, table, sections, note=descriptor_note
    )
    base, groups = _geometry_groups(sections)
    top_summary = _row_pair(sections, "", log=log)
    nested_summaries = _nested_row_summaries(sections, log=log)
    top_counts = _summary_counts(top_summary)
    nested_counts = {
        index: _summary_counts(summary)
        for index, summary in nested_summaries.items()
    }
    if strict:
        _validate_row_targets(table, top_counts, nested_counts)

    keep = set(table) | set(nested_summaries)
    keep.update(top_counts)
    for index in sorted(nested_summaries):
        for target in nested_counts[index]:
            if target in table or target in nested_summaries:
                keep.add(target)
            elif log:
                # The response names a nested placement whose definition group
                # is absent: keep it visible instead of building an empty block.
                prefs.log(
                    "[stageloom] %s: block %d nests definition %d, which the response does not carry"
                    % (stage_key, index, target),
                    flush=True,
                )
    parts_by_index = {index: table.get(index, 1) for index in keep}
    return {
        "table": table,
        "strict": strict,
        "base": base,
        "groups": groups,
        "top_summary": top_summary,
        "nested_summaries": nested_summaries,
        "top_counts": top_counts,
        "nested_counts": nested_counts,
        "keep": keep,
        "parts_by_index": parts_by_index,
        "attributes": _attribute_plan(sections, valid_attributes, parts_by_index),
        "metadata": metadata,
    }


def _mesh_group_counts(by_name):
    """``(group, (vertices, polygons, loops))`` for the selected mesh group."""
    try:
        group = geometry_io.select_mesh_group(by_name)
    except geometry_io.GeometryIOError:
        return None
    if group is None:
        return None
    prefix = group + "."
    try:
        counts = (
            validation.element_count(by_name[prefix + "verts"]) // 3,
            validation.element_count(by_name[prefix + "face_counts"]),
            validation.element_count(by_name[prefix + "face_indices"]),
        )
    except KeyError:
        return None
    return group, counts


def _color_channel_ok(data, colors):
    """Whether ``data.color_attributes`` matches the optional native colours."""
    color = data.color_attributes.get(geometry_io.COLOR_ATTRIBUTE)
    if colors is None:
        return color is None
    return (
        color is not None
        and color.domain == "POINT"
        and color.data_type == "BYTE_COLOR"
        and len(color.data) == validation.element_count(colors) // 4
    )


def _mesh_helper_missing(helper, entries):
    by_name = {name: values for name, values in entries}
    selected = _mesh_group_counts(by_name)
    if selected is None:
        return True
    group, counts = selected
    mesh = helper.data
    if (len(mesh.vertices), len(mesh.polygons), len(mesh.loops)) != counts:
        return True
    if not _color_channel_ok(
        mesh, by_name.get("mesh.colors") if group == "mesh" else None
    ):
        return True
    crease = mesh.attributes.get(geometry_io.CREASE_ATTRIBUTE)
    if (
        crease is None
        or crease.domain != "EDGE"
        or crease.data_type != "FLOAT"
        or len(crease.data) != len(mesh.edges)
    ):
        return True
    return False


def _points_helper_missing(helper, entries):
    by_name = {name: values for name, values in entries}
    positions = by_name.get("pts.positions")
    if positions is None:
        return True
    data = helper.data
    if len(data.points) != validation.element_count(positions) // 3:
        return True
    return not _color_channel_ok(data, by_name.get("pts.colors"))


def _curves_helper_missing(helper, entries):
    by_name = {name: values for name, values in entries}
    counts = by_name.get("crv.counts")
    if counts is None:
        return True
    return len(helper.data.splines) != validation.element_count(counts)


def _geometry_missing(helper, kind, entries):
    if helper is None:
        return True
    if kind == "mesh":
        return _mesh_helper_missing(helper, entries)
    if kind == "curves":
        return _curves_helper_missing(helper, entries)
    return _points_helper_missing(helper, entries)


def _helper_has_data(helper, kind):
    data = helper.data
    if kind == "mesh":
        return bool(len(data.vertices) or len(data.polygons))
    if kind == "curves":
        return bool(len(data.splines))
    return bool(len(data.points))


def _empty_helper_missing(helper, kind):
    """Whether a helper that owns no geometry sections still holds data."""
    return helper is not None and _helper_has_data(helper, kind)


def _row_cloud_missing(cloud, count, with_child):
    if cloud is None or cloud.type != "POINTCLOUD":
        return True
    data = cloud.data
    if len(data.points) != count:
        return True
    channels = [("rotation", "QUATERNION"), ("scale", "FLOAT_VECTOR")]
    if with_child:
        channels.append(("child", "INT"))
    for name, type_name in channels:
        attr = data.attributes.get(name)
        if (
            attr is None
            or attr.domain != "POINT"
            or attr.data_type != type_name
            or len(attr.data) != count
        ):
            return True
    return False


def _inventory_missing(obj, stage, plan):
    """Whether any channel one response owns is absent or structurally stale."""
    for kind in helpers.KINDS:
        helper = helpers.helper_for(obj, stage.key, kind)
        entries = plan["base"].get(kind, [])
        if entries:
            if _geometry_missing(helper, kind, entries):
                return True
        elif _empty_helper_missing(helper, kind):
            return True

    collections = helpers.definition_collections(obj, stage.key)
    if set(collections) != set(plan["keep"]):
        return True
    for index in sorted(plan["keep"]):
        parts = plan["parts_by_index"][index]
        if helpers.definition_parts_count(obj, stage.key, index) != parts:
            return True
        for part in range(parts):
            part_arg = part if parts > 1 else None
            entries_by_kind = plan["groups"].get((index, part)) or {}
            for kind in helpers.KINDS:
                helper = _definition_helper(
                    obj, stage, index, kind, part=part_arg
                )
                if helper is None:
                    return True
                entries = entries_by_kind.get(kind, [])
                if entries:
                    if _geometry_missing(helper, kind, entries):
                        return True
                elif _empty_helper_missing(helper, kind):
                    return True

    for (definition, part, kind), entries in plan["attributes"].items():
        if definition is None:
            helper = helpers.helper_for(obj, stage.key, kind)
        else:
            parts = plan["parts_by_index"].get(int(definition), 1)
            helper = _definition_helper(
                obj,
                stage,
                int(definition),
                kind,
                part=part if parts > 1 else None,
            )
        if helper is None:
            if entries:
                return True
            continue
        if not geometry_io.attributes_match(helper.data, entries):
            return True

    top_counts = plan["top_counts"]
    top_clouds = helpers.instance_clouds(obj, stage.key)
    if set(top_clouds) != set(top_counts):
        return True
    for target, count in top_counts.items():
        if _row_cloud_missing(top_clouds[target], count, with_child=False):
            return True

    nested_counts = plan["nested_counts"]
    nested_expected = {}
    for index, counts in nested_counts.items():
        total = sum(counts.values())
        if total:
            nested_expected[index] = total
    nested_clouds = helpers.nested_clouds(obj, stage.key)
    if set(nested_clouds) != set(nested_expected):
        return True
    for index, count in nested_expected.items():
        if _row_cloud_missing(nested_clouds[index], count, with_child=True):
            return True
    if plan.get("metadata") is not None:
        if object_apply.metadata_missing(obj, stage, plan["metadata"]):
            return True
    return False


def _needs_repair(obj, stage, sections, attributes=None,
                  definitions=_LEGACY_DEFINITIONS, metadata_header_value=None):
    """Whether a same-hash response owns a channel the helpers no longer hold.

    Derived from the same response plan as the full apply; the check reads
    section lengths and attribute/cloud structure only, never bulk values, so
    an intact same-hash answer stays cheap.
    """
    plan = _response_plan(
        sections, attributes, definitions, stage.key, log=False,
        metadata_header_value=metadata_header_value,
    )
    return _inventory_missing(obj, stage, plan)


def _helper_data_dirty(helper, kind, entries, attr_entries):
    """Whether one helper's datablock can be mutated by this response."""
    if entries or attr_entries or _helper_has_data(helper, kind):
        return True
    return kind != "curves" and _has_generic_attributes(helper.data)


def _mesh_channels_safe(mesh, entries, topology, previous):
    """Whether the writer will take the same-topology path for this mesh.

    The fast path only writes positions, colours, creases and generic
    attributes, never topology, so rollback can snapshot those channels
    without a copy-on-write mesh copy (and without its write-time detach).
    Any doubt (no token, changed token, count mismatch, clear) falls back to
    the full datablock backup.
    """
    if not entries or topology is None or previous != topology:
        return False
    by_name = {name: values for name, values in entries}
    selected = _mesh_group_counts(by_name)
    if selected is None:
        return False
    _group, counts = selected
    if (len(mesh.vertices), len(mesh.polygons), len(mesh.loops)) != counts:
        return False
    color = mesh.color_attributes.get(geometry_io.COLOR_ATTRIBUTE)
    if color is not None and color.data_type not in geometry_attributes._FOREACH:
        return False
    crease = mesh.attributes.get(geometry_io.CREASE_ATTRIBUTE)
    if (
        crease is not None
        and crease.data_type not in geometry_attributes._FOREACH
        and crease.data_type != "STRING"
    ):
        return False
    for attr in mesh.attributes:
        if not geometry_attributes.is_stage_attribute(attr.name):
            continue
        if (attr.data_type not in geometry_attributes._FOREACH
                and attr.data_type != "STRING"):
            return False
    return True


def _snapshot_data_targets(obj, stage, plan, topology):
    """Map helper/cloud object names to the rollback capture mode they need.

    ``"full"`` keeps a datablock copy (removals, clears, rebuilds, curves,
    points, clouds); ``"mesh_channels"`` snapshots only the channels a
    same-topology mesh write mutates.
    """
    targets = {}
    base = plan["base"]
    groups = plan["groups"]
    attribute_plan = plan["attributes"]
    keep = plan["keep"]
    parts_by_index = plan["parts_by_index"]
    previous = stage.applied_topology

    def mark(helper, kind, entries, attr_entries):
        if not _helper_data_dirty(helper, kind, entries, attr_entries):
            return
        if (
            kind == "mesh"
            and isinstance(helper.data, bpy.types.Mesh)
            and _mesh_channels_safe(
                helper.data, entries, topology, previous
            )
        ):
            targets[helper.name] = "mesh_channels"
        else:
            targets[helper.name] = "full"

    for kind in helpers.KINDS:
        helper = helpers.helper_for(obj, stage.key, kind)
        if helper is not None:
            mark(
                helper, kind, base.get(kind, []),
                attribute_plan.get((None, None, kind), []),
            )

    for index, coll in helpers.definition_collections(obj, stage.key).items():
        if index not in keep:
            # The whole definition is removed; every helper is restored from
            # its datablock backup on rollback.
            for child in coll.objects:
                targets[child.name] = "full"
            continue
        parts_new = parts_by_index.get(index, 1)
        parts_old = helpers.definition_parts_count(obj, stage.key, index)
        if parts_old != parts_new:
            for child in coll.objects:
                targets[child.name] = "full"
            continue
        expected = set()
        for part in range(parts_new):
            part_arg = part if parts_new > 1 else None
            part_key = part if parts_new > 1 else None
            entry = groups.get((index, part)) or {}
            for kind in helpers.KINDS:
                name = helpers.definition_name(
                    obj, stage.key, index, kind, part=part_arg
                )
                expected.add(name)
                helper = bpy.data.objects.get(name)
                if helper is None:
                    continue
                mark(
                    helper, kind, entry.get(kind, []),
                    attribute_plan.get((index, part_key, kind), []),
                )
        for child in coll.objects:
            if child.name not in expected:
                targets[child.name] = "full"

    for cloud in list(helpers.instance_clouds(obj, stage.key).values()) + list(
        helpers.nested_clouds(obj, stage.key).values()
    ):
        if cloud is not None:
            targets[cloud.name] = "full"
    return targets


def _apply(obj, stage, sections, attributes=None, definitions=_LEGACY_DEFINITIONS,
           topology=None, metadata_header_value=None):
    """Write the response geometry into the stage's helpers, one per kind, then
    its attributes into the helpers that can hold them.

    A section group that is absent means "none": that helper is cleared, so a
    definition that stops returning curves stops showing them. Attributes are
    written after the geometry, because the geometry write is what fixes the
    element counts they have to match.

    Instance definitions (protocol §5.2) are the same rule one level up: each
    `idef.<i>.*` group fills definition i's prototype collection (created on
    first sight, removed when the response stops carrying it), the top-level
    `inst.*` rows fill each definition's row cloud, and a definition's own
    `idef.<i>.inst.*` rows fill its nested placement cloud, which the node
    group instances from.

    A multi-part definition (`definitions[i].parts > 1`) is one namespace per
    part: `idef.<i>.<p>.*`, with one per-kind helper per part inside the same
    definition collection. The whole frame is validated before anything is
    written, so a mixed namespace or a part outside `0..N-1` rejects the frame
    instead of pairing one part's vertices with another part's faces.

    ``topology`` is the response's additive mesh-topology token (protocol
    §4.4). It covers the base mesh and every definition part's mesh/SubD group,
    so all mesh helpers make the same fast/rebuilt decision under one token.
    Returns the token when at least one mesh helper applied it, or None when the
    frame did not prove one.
    """
    # Resolve and validate the whole response first: a bad entry must reject
    # the frame before any helper is touched (atomicity), and legacy direct
    # callers that omit the table infer single-part definitions from names.
    plan = _response_plan(
        sections, attributes, definitions, stage.key, log=True,
        metadata_header_value=metadata_header_value,
    )
    base = plan["base"]
    groups = plan["groups"]
    keep = plan["keep"]
    parts_by_index = plan["parts_by_index"]
    top_rows = _rows_from_summary(plan["top_summary"])
    nested_rows = {
        index: _rows_from_summary(summary)
        for index, summary in plan["nested_summaries"].items()
    }
    # Prepare every row cloud's matrices and decomposition before any live
    # Blender data is touched. A decomposition failure is therefore a clean
    # rejection, and the commit only does RNA writes.
    top_groups = {}
    for target, matrix in top_rows:
        top_groups.setdefault(target, []).append((target, matrix))
    prepared_top = {
        target: _prepare_row_cloud(rows, with_child=False)
        for target, rows in top_groups.items()
    }
    prepared_nested = {
        index: _prepare_row_cloud(rows, with_child=True)
        for index, rows in nested_rows.items()
        if rows
    }

    # Every failure-prone write now runs under a snapshot. The snapshot keeps
    # datablock backups (or, for a same-topology mesh fast path, per-channel
    # captures) and restores the old stage state if a writer raises after an
    # earlier group was already mutated.
    metadata_plan = plan.get("metadata")
    snapshot = ApplySnapshot(obj, stage)
    if metadata_plan is not None:
        snapshot.capture(
            _snapshot_data_targets(obj, stage, plan, topology), metadata=True
        )
    else:
        snapshot.capture(_snapshot_data_targets(obj, stage, plan, topology))
    try:
        # A prefix batch built earlier in this pass evaluated the helpers before
        # this write. Only the entries *downstream* of this stage in the modifier
        # stack are stale: an upstream prefix cannot contain this stage's output,
        # and neither can this stage's own prefix (which ends before its modifier).
        # Clearing the whole batch on every apply rebuilt all N prefixes for every
        # stage of a multi-stage pass, which is quadratic on playback.
        _invalidate_prefix_batch(obj, stage)
        # The per-helper writes stamp their own geometry, but instance rows,
        # definition collections and cloud removals only touch helper data the memo
        # does not watch. Stamp the apply itself so every real apply — including
        # an instance-only or definition-only frame — retires every prefix memo
        # downstream of it.
        _bump_id(stage)

        # Definitions the response no longer carries go away whole: collection,
        # helpers, nested empties and row cloud.
        for index in list(helpers.definition_collections(obj, stage.key)):
            if index not in keep:
                helpers.remove_definition(obj, stage.key, index)

        # Data first, wiring after: the node group reads the final definition set.
        # The response token covers every base and definition mesh group, so all
        # mesh helpers take the same topology decision and the stage stores the
        # token once, after the whole apply has succeeded.
        applied_topology = None
        for index in sorted(keep):
            _collection, part_objects = helpers.ensure_definition_parts(
                obj, stage.key, index, parts_by_index[index]
            )
            for part, objects in enumerate(part_objects):
                entry = groups.get((index, part))
                if entry is None:
                    entry = {"mesh": [], "curves": [], "points": []}
                if _apply_mesh(
                    objects["mesh"],
                    entry["mesh"],
                    topology=topology,
                    previous=stage.applied_topology,
                ) is not None:
                    applied_topology = topology
                _apply_curves(objects["curves"], entry["curves"])
                _apply_points(objects["points"], entry["points"])

        if _apply_mesh(
            helpers.ensure_helper(obj, stage.key, "mesh"),
            base["mesh"],
            topology=topology,
            previous=stage.applied_topology,
        ) is not None:
            applied_topology = topology
        _apply_curves(helpers.ensure_helper(obj, stage.key, "curves"), base["curves"])
        _apply_points(helpers.ensure_helper(obj, stage.key, "points"), base["points"])
        _apply_attributes(
            obj, stage, sections, attributes, parts_by_index, plan["attributes"]
        )
        _apply_instance_rows(
            obj, stage, keep, top_rows, nested_rows,
            prepared_top, prepared_nested,
        )
        if metadata_plan is not None:
            notes = []
            object_apply.apply_metadata(
                obj, stage, metadata_plan, sections, notes=notes,
            )
            for note in notes:
                prefs.log("[stageloom] %s: %s" % (stage.key, note), flush=True)

        nodes.ensure_group(obj, stage.key, nested_rows, rollback=snapshot)
    except BaseException:
        try:
            snapshot.rollback()
        except Exception:
            prefs.log(
                "[stageloom] %s: response rollback failed; showing the partial state"
                % stage.key,
                flush=True,
            )
            import traceback

            prefs.log(traceback.format_exc(), flush=True)
        raise
    else:
        snapshot.commit()
    # The frame is fully on screen: the heartbeat's "applied" stamp. Written
    # here rather than at the callers so every apply path is counted once.
    ENGINE.heartbeat["applied_at"] = time.monotonic()
    return applied_topology


def _style_section(name):
    """Whether a section is objects/1 metadata/style, not geometry."""
    if not isinstance(name, str):
        return False
    if name == "inst.object":
        return True
    if name.startswith("idef."):
        index, _part, rest = validation.split_definition_name(name)
        if index is None:
            return False
        relative = rest
    else:
        relative = name
    if relative == "inst.object":
        return True
    return relative.startswith("mat.") and relative.endswith(".indices")


def geometry_digest(sections, attributes=None, definitions=None):
    """Hash of geometry channels only (excludes style-only material sections)."""
    raw = {
        name: codec.section_bytes(name, dtype, values)
        for name, dtype, values in sections
        if not _style_section(name)
    }
    if attributes:
        raw["attr.descriptors"] = codec.canonical_json(attributes).encode("utf-8")
    if definitions:
        raw["definitions"] = codec.canonical_json(definitions).encode("utf-8")
    return hashing.geometry_hash(raw)


def _apply_metadata_only(obj, stage, sections, attributes, definitions,
                         topology=None, metadata_header_value=None):
    """Apply a style/name/membership-only metadata change without rewriting geometry."""
    plan = _response_plan(
        sections, attributes, definitions, stage.key, log=True,
        metadata_header_value=metadata_header_value,
    )
    metadata = plan.get("metadata")
    if metadata is None:
        return None
    targets = {
        name: "mesh_channels"
        for name in object_apply.style_data_targets(obj, stage, metadata)
    }
    snapshot = ApplySnapshot(obj, stage)
    snapshot.capture(targets, metadata=True)
    try:
        _invalidate_prefix_batch(obj, stage)
        _bump_id(stage)
        notes = []
        object_apply.apply_metadata(
            obj, stage, metadata, sections, notes=notes,
        )
        for note in notes:
            prefs.log("[stageloom] %s: %s" % (stage.key, note), flush=True)
    except BaseException:
        try:
            snapshot.rollback()
        except Exception:
            prefs.log(
                "[stageloom] %s: metadata rollback failed; showing the partial state"
                % stage.key,
                flush=True,
            )
            import traceback

            prefs.log(traceback.format_exc(), flush=True)
        raise
    else:
        snapshot.commit()
    ENGINE.heartbeat["applied_at"] = time.monotonic()
    return plan


# A part count is an object-allocation factor on the apply side: a malformed
# frame naming billions of empty parts must be rejected, not looped over.
MAX_DEFINITION_PARTS = 4096

_DEFINITION_GEOMETRY_GROUPS = ("mesh", "subd", "crv", "pts")


def _definition_split(name):
    """``(index, part, rest)`` when a section name is inside a definition
    group, else ``(None, None, name)``.

    Delegates to the shared validator's parser so every consumer agrees on the
    definition/part namespace grammar.
    """
    return validation.split_definition_name(name)


def _definition_table(definitions, sections):
    """Validate and return ``(parts by index, strict)``.

    ``_LEGACY_DEFINITIONS`` is the legacy direct-apply form (and a
    pre-instances caller): single-part definitions are inferred from the
    section names, as the path did before multi-part definitions. A list is
    authoritative: every `idef.*` section must fit it, and an entry's `parts`
    must be a positive integer. ``None`` is not a table and rejects the frame.

    Raises :class:`GeometryIOError` on anything the apply path must not guess:
    a malformed entry, a definition index outside the table, a part outside
    ``0..N-1``, or a section that mixes the single- and multi-part namespaces.
    """
    if definitions is _LEGACY_DEFINITIONS:
        table = {}
        for name in sections:
            index, part, rest = _definition_split(name)
            if index is None:
                _reject_unparsed_definition_name(name)
                continue
            if part is not None:
                raise geometry_io.GeometryIOError(
                    "section %r uses a part namespace but the frame has no definitions table"
                    % (name,)
                )
            _validate_definition_rest(name, rest, multi=False, definition_level=True)
            table[index] = 1
        return table, False

    if not isinstance(definitions, list):
        raise geometry_io.GeometryIOError("definitions is not an array")
    table = {}
    for index, entry in enumerate(definitions):
        if not isinstance(entry, dict):
            raise geometry_io.GeometryIOError(
                "definitions[%d] is not an object" % index
            )
        if not isinstance(entry.get("name", ""), str):
            raise geometry_io.GeometryIOError(
                "definitions[%d].name is not a string" % index
            )
        parts = entry.get("parts", 1)
        if isinstance(parts, bool) or not isinstance(parts, int) or parts < 1:
            raise geometry_io.GeometryIOError(
                "definitions[%d].parts is not a positive integer" % index
            )
        if parts > MAX_DEFINITION_PARTS:
            raise geometry_io.GeometryIOError(
                "definitions[%d].parts is %d, over the %d-part cap"
                % (index, parts, MAX_DEFINITION_PARTS)
            )
        table[index] = parts

    for name in sections:
        index, part, rest = _definition_split(name)
        if index is None:
            _reject_unparsed_definition_name(name)
            continue
        if index >= len(table):
            raise geometry_io.GeometryIOError(
                "section %r names definition %d outside the definitions table"
                % (name, index)
            )
        parts = table[index]
        if part is not None:
            if parts == 1:
                raise geometry_io.GeometryIOError(
                    "section %r uses the multi-part namespace on single-part definition %d"
                    % (name, index)
                )
            if part >= parts:
                raise geometry_io.GeometryIOError(
                    "section %r names part %d outside 0..%d"
                    % (name, part, parts - 1)
                )
        elif parts > 1 and not rest.startswith("inst."):
            raise geometry_io.GeometryIOError(
                "section %r is definition-level in multi-part definition %d"
                % (name, index)
            )
        _validate_definition_rest(
            name, rest, multi=parts > 1, definition_level=part is None
        )
    return table, True


def _reject_unparsed_definition_name(name):
    """A name in the `idef.` namespace that does not parse is not skipped.

    `_definition_split` returns no index both for a base section and for a
    malformed `idef.` name; only the latter is an error here.
    """
    if isinstance(name, str) and name.startswith("idef."):
        raise geometry_io.GeometryIOError(
            "section %r does not parse as a definition section" % (name,)
        )


def _validate_definition_rest(name, rest, multi, definition_level):
    """Reject a definition section outside the §5.2 namespaces.

    Single-part definitions accept every geometry group, `attr.*` and `inst.*`.
    Multi-part definitions only accept a definition-level `inst.*` pair; their
    geometry and attributes live under a part. An unparsed name is rejected
    rather than silently ignored.
    """
    head, separator, _inner = rest.partition(".")
    if definition_level:
        allowed = ("inst",) if multi else (
            _DEFINITION_GEOMETRY_GROUPS + ("attr", "inst")
        )
    else:
        # A part holds geometry and attributes; nested rows stay at definition
        # level, so `idef.<i>.<p>.inst.*` is never legal (§5.2).
        allowed = _DEFINITION_GEOMETRY_GROUPS + ("attr",)
    if not separator or head not in allowed:
        where = "multi-part" if multi else "single-part"
        raise geometry_io.GeometryIOError(
            "section %r does not parse as a %s definition section" % (name, where)
        )


def _validate_row_targets(table, top_counts, nested_counts):
    """Every row target must index the definition table (§5.2)."""
    for target in top_counts:
        if target not in table:
            raise geometry_io.GeometryIOError(
                "instance row references definition %d outside the table" % target
            )
    for scope, targets in nested_counts.items():
        if scope not in table:
            raise geometry_io.GeometryIOError(
                "nested row scope names definition %d outside the table" % scope
            )
        for target in targets:
            if target not in table:
                raise geometry_io.GeometryIOError(
                    "definition %d nests definition %d outside the table"
                    % (scope, target)
                )


def _nested_rows_of(sections):
    """Every definition's nested placements, ``{index: [(target, matrix)]}``.

    One source of truth for the apply path and for the same-hash repair path
    (a frame already applied still has to be able to rebuild the node group)."""
    return {
        index: _rows_from_summary(summary)
        for index, summary in _nested_row_summaries(sections).items()
    }


def _kind_of(name):
    if name.startswith("mesh.") or name.startswith("subd."):
        return "mesh"
    if name.startswith("crv."):
        return "curves"
    if name.startswith("pts."):
        return "points"
    return None


def _selected_mesh_group(sections, definition=None, part=None, parts=1):
    """The topology group the frame selects for one scope, or None.

    The attribute path uses the same ``select_mesh_group`` owner as the mesh
    writer, so attributes can never be attached from the group whose vertices
    and faces were not written. A multi-part definition's scope is its part
    prefix, never the whole definition.
    """
    if definition is None:
        prefix = ""
    elif parts > 1:
        prefix = "idef.%d.%d." % (int(definition), int(part))
    else:
        prefix = "idef.%d." % int(definition)
    by_name = {
        name[len(prefix):]: values
        for name, values in sections.items()
        if name.startswith(prefix)
    }
    try:
        return geometry_io.select_mesh_group(by_name)
    except geometry_io.GeometryIOError:
        # The mesh writer raises the classified error; the attribute pass must
        # not turn it into a second, different failure.
        return None


def _apply_instance_rows(obj, stage, definitions, top_rows, nested_rows,
                         prepared_top=None, prepared_nested=None):
    """The row pairs: each definition's top-level rows fill its row cloud, and
    its own rows fill its nested placement cloud (position/rotation/scale, read
    by the node group). Both are the same channel; nested clouds carry the row
    target as an INT ``child`` attribute, which the group's per-child instance
    selections compare against. Nothing bakes: the node group instances the
    child's prototype chain at these points (see nodes.ensure_group)."""
    if prepared_top is None or prepared_nested is None:
        clouds = {}
        for target, matrix in top_rows:
            clouds.setdefault(target, []).append((target, matrix))
        if prepared_top is None:
            prepared_top = {
                index: _prepare_row_cloud(rows, with_child=False)
                for index, rows in clouds.items()
            }
        if prepared_nested is None:
            prepared_nested = {
                index: _prepare_row_cloud(rows, with_child=True)
                for index, rows in nested_rows.items()
                if rows
            }
    # Earlier builds used an Empty with a collection instance for a nested
    # placement; the node graph carries it now, so remove any such object.
    for index in sorted(definitions):
        collection = bpy.data.collections.get(
            helpers.definition_collection_name(obj, stage.key, index)
        )
        if collection is None:
            continue
        for child in list(collection.objects):
            if child.type == "EMPTY":
                bpy.data.collections[collection.name].objects.unlink(child)
                bpy.data.objects.remove(child, do_unlink=True)
    for index, rows in sorted(nested_rows.items()):
        if not rows:
            continue
        known = helpers.definition_collections(obj, stage.key)
        missing = [target for target, _matrix in rows if target not in known]
        if missing:
            prefs.log(
                "[stageloom] %s: block %d nests definition %d, which the response does not carry"
                % (stage.key, index, missing[0]),
                flush=True,
            )

    # Top-level rows: one cloud per definition, or none when it has no rows.
    clouds = {}
    for target, matrix in top_rows:
        clouds.setdefault(target, []).append((target, matrix))
    for index, existing in sorted(helpers.instance_clouds(obj, stage.key).items()):
        if not clouds.get(index):
            helpers.remove_cloud(existing)
    for index, rows in sorted(clouds.items()):
        if rows:
            _write_rows_cloud(
                helpers.ensure_instance_cloud(obj, stage.key, index), rows, stage.key,
                prepared=prepared_top.get(index),
            )

    # Nested placements: one cloud per definition that nests something, or
    # none when its own rows are gone.
    for index, existing in sorted(helpers.nested_clouds(obj, stage.key).items()):
        if not nested_rows.get(index):
            helpers.remove_cloud(existing)
    for index, rows in sorted(nested_rows.items()):
        if rows:
            _write_rows_cloud(
                helpers.ensure_nested_cloud(obj, stage.key, index),
                rows,
                stage.key,
                with_child=True,
                prepared=prepared_nested.get(index),
            )


def _quaternions_from_basis(basis):
    """Unit quaternions ``(w, x, y, z)`` for a batch of 3x3 rotation bases.

    Shepperd's method, vectorized, with the ``w >= 0`` sign convention
    ``mathutils.Matrix.to_quaternion`` uses. ``basis`` must be a rotation (the
    caller folds a negative determinant into the sign, as ``to_scale`` does).
    """
    n = basis.shape[0]
    q = np.zeros((n, 4), dtype=np.float32)
    m00 = basis[:, 0, 0]
    m01 = basis[:, 0, 1]
    m02 = basis[:, 0, 2]
    m10 = basis[:, 1, 0]
    m11 = basis[:, 1, 1]
    m12 = basis[:, 1, 2]
    m20 = basis[:, 2, 0]
    m21 = basis[:, 2, 1]
    m22 = basis[:, 2, 2]
    trace = m00 + m11 + m22

    # One row per branch. np.select would evaluate every branch for every row;
    # boolean masks keep the work proportional to the rows each case owns.
    c0 = trace > 0.0
    c1 = (~c0) & (m00 >= m11) & (m00 >= m22)
    c2 = (~c0) & (~c1) & (m11 >= m22)
    c3 = (~c0) & (~c1) & (~c2)
    if c0.any():
        s = np.sqrt(np.maximum(trace[c0] + 1.0, 0.0)) * 2.0
        q[c0, 0] = 0.25 * s
        q[c0, 1] = (m21[c0] - m12[c0]) / s
        q[c0, 2] = (m02[c0] - m20[c0]) / s
        q[c0, 3] = (m10[c0] - m01[c0]) / s
    if c1.any():
        s = np.sqrt(np.maximum(1.0 + m00[c1] - m11[c1] - m22[c1], 0.0)) * 2.0
        q[c1, 0] = (m21[c1] - m12[c1]) / s
        q[c1, 1] = 0.25 * s
        q[c1, 2] = (m01[c1] + m10[c1]) / s
        q[c1, 3] = (m02[c1] + m20[c1]) / s
    if c2.any():
        s = np.sqrt(np.maximum(1.0 + m11[c2] - m00[c2] - m22[c2], 0.0)) * 2.0
        q[c2, 0] = (m02[c2] - m20[c2]) / s
        q[c2, 1] = (m01[c2] + m10[c2]) / s
        q[c2, 2] = 0.25 * s
        q[c2, 3] = (m12[c2] + m21[c2]) / s
    if c3.any():
        s = np.sqrt(np.maximum(1.0 + m22[c3] - m00[c3] - m11[c3], 0.0)) * 2.0
        q[c3, 0] = (m10[c3] - m01[c3]) / s
        q[c3, 1] = (m02[c3] + m20[c3]) / s
        q[c3, 2] = (m12[c3] + m21[c3]) / s
        q[c3, 3] = 0.25 * s
    q /= np.linalg.norm(q, axis=1, keepdims=True)
    q[q[:, 0] < 0.0] *= -1.0
    return q


def _quaternion_matrices(q):
    """The 3x3 rotation matrix of each quaternion, row-major."""
    w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    m = np.empty((q.shape[0], 3, 3), dtype=np.float32)
    m[:, 0, 0] = 1.0 - 2.0 * (y * y + z * z)
    m[:, 0, 1] = 2.0 * (x * y - w * z)
    m[:, 0, 2] = 2.0 * (x * z + w * y)
    m[:, 1, 0] = 2.0 * (x * y + w * z)
    m[:, 1, 1] = 1.0 - 2.0 * (x * x + z * z)
    m[:, 1, 2] = 2.0 * (y * z - w * x)
    m[:, 2, 0] = 2.0 * (x * z - w * y)
    m[:, 2, 1] = 2.0 * (y * z + w * x)
    m[:, 2, 2] = 1.0 - 2.0 * (x * x + y * y)
    return m


def _decompose_rows(matrices):
    """Positions, quaternions, scales and the shear mask of one row batch.

    Mirrors ``Matrix.to_translation`` / ``to_quaternion`` / ``to_scale``:
    the scale is each column's length with a global sign from the determinant,
    and the rotation is Shepperd's method over the sign-normalized basis. The
    shear mask flags every row whose position/rotation/scale cannot rebuild its
    matrix, the same ``1e-4`` test the per-row path used.

    A determinant within f32 noise of zero has no stable sign: numpy's and
    Blender's determinants can disagree about it. Those rows take the mathutils
    path one at a time, so a degenerate transform keeps the exact output it
    had before this batch path existed.
    """
    m = matrices.reshape(-1, 4, 4)
    positions = m[:, :3, 3].copy()
    basis = m[:, :3, :3]
    norms = np.linalg.norm(basis, axis=1)
    det = np.linalg.det(basis)
    sign = np.where(det < 0.0, -1.0, 1.0).astype(np.float32)
    scale = norms * sign[:, None]
    divisor = np.where(norms > 0.0, norms, 1.0) * sign[:, None]
    quaternions = _quaternions_from_basis(basis / divisor[:, None, :])

    unstable = ~np.isfinite(det) | (
        np.abs(det) <= 1e-6 * np.maximum(np.prod(norms, axis=1), 1e-30)
    )
    for row in np.nonzero(unstable)[0]:
        local = helpers.matrix_of(matrices[row])
        positions[row] = local.to_translation()
        quaternions[row] = local.to_quaternion()
        scale[row] = local.to_scale()

    rebuilt = np.zeros_like(m)
    rebuilt[:, :3, :3] = _quaternion_matrices(quaternions) * scale[:, None, :]
    rebuilt[:, :3, 3] = positions
    rebuilt[:, 3, 3] = 1.0
    shear = np.abs(rebuilt - m).max(axis=(1, 2)) >= 1e-4
    return positions.reshape(-1), quaternions, scale, shear


def _cloud_attribute(data, name, type_name):
    """The point-domain attribute of one row cloud, replaced if malformed."""
    attr = data.attributes.get(name)
    if attr is not None and (attr.domain != "POINT" or attr.data_type != type_name):
        data.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = data.attributes.new(name, type_name, "POINT")
    return attr


def _prepare_row_cloud(rows, with_child=False):
    """Decompose one batch of instance rows before its cloud is mutated.

    ``rows`` is ``[(target, matrix)]``; the result is everything
    ``_write_rows_cloud`` needs to write in one pass. Running this in the plan
    phase keeps the mathutils/numpy fallback out of the live commit.
    """
    n = len(rows)
    if not n:
        return {
            "n": 0,
            "positions": np.empty(0, dtype=np.float32),
            "quaternions": np.empty((0, 4), dtype=np.float32),
            "scales": np.empty((0, 3), dtype=np.float32),
            "shear": np.zeros(0, dtype=bool),
            "child": (
                np.empty(0, dtype=np.int32) if with_child else None
            ),
        }
    matrices = (
        np.vstack([matrix for _target, matrix in rows]).astype(np.float32, copy=False)
    )
    positions, quaternions, scales, shear = _decompose_rows(matrices)
    child = (
        np.fromiter((int(target) for target, _matrix in rows), np.int32, n)
        if with_child
        else None
    )
    return {
        "n": n,
        "positions": positions,
        "quaternions": quaternions,
        "scales": scales,
        "shear": shear,
        "child": child,
    }


def _write_rows_cloud(cloud, rows, stage_key, with_child=False, prepared=None):
    """One row cloud's data: a point per ``(target, matrix)`` row with
    ``rotation`` / ``scale`` attributes the node group reads by name. A nested
    cloud also carries the target definition index per point, so one
    Instance-on-Points per child can select its own placements.

    The whole batch is decomposed and written at once: per-row mathutils calls
    and per-element RNA writes made a 10k-row cloud cost ~80 ms. ``_decompose_rows``
    is the only decomposition owner; this function owns the datablock writes.
    ``prepared`` is the result of ``_prepare_row_cloud`` when the apply path
    already decomposed the batch before the commit phase.
    """
    if prepared is None:
        prepared = _prepare_row_cloud(rows, with_child=with_child)
    data = cloud.data
    n = prepared["n"]
    if len(data.points) != n:
        data.resize(n)
    rotation = _cloud_attribute(data, "rotation", "QUATERNION")
    scale = _cloud_attribute(data, "scale", "FLOAT_VECTOR")
    child = None
    if with_child:
        child = _cloud_attribute(data, "child", "INT")

    rotation.data.foreach_set("value", prepared["quaternions"].reshape(-1))
    scale.data.foreach_set("vector", prepared["scales"].reshape(-1))
    if child is not None:
        child.data.foreach_set("value", prepared["child"])
    data.points.foreach_set("co", prepared["positions"])
    data.points.update()
    cloud.update_tag()
    shear = prepared["shear"]
    if shear.any():
        # A shear (or a basis Blender cannot rebuild from position/rotation/
        # scale) is the one shape this channel cannot carry; the first one is
        # named and the transform is applied lossily.
        prefs.log(
            "[stageloom] %s: instance transform %d has shear; "
            "Blender can only carry position, rotation and scale"
            % (stage_key, int(np.argmax(shear))),
            flush=True,
        )


def _has_generic_attributes(owner):
    """Whether the owner still carries a stage-owned generic attribute."""
    return any(
        geometry_attributes.is_stage_attribute(attr.name)
        for attr in owner.attributes
    )


def _apply_attributes(obj, stage, sections, attributes, parts_by_index,
                      attribute_plan=None):
    """Reconcile the frame's attribute sections with the helpers they belong to.

    mesh and subd share the mesh helper (a SubD cage is a mesh); points go to
    the point cloud helper. A descriptor with a ``definition`` index targets
    that definition's helper instead (protocol §5.2), and for a multi-part
    definition its ``part`` selects that part's helper inside the same
    collection. Curve attributes are not transferred yet: Blender's curve
    helper is a Curve datablock, which cannot store attributes.

    Absent means none: a helper the frame gives no descriptors is pruned of
    its previous generic attributes. The native colour channel is handled by
    the geometry write path, and the crease attribute by ``write_creases``.
    """
    if attribute_plan is None:
        attribute_plan = _attribute_plan(sections, attributes, parts_by_index)
    for (definition, part, kind), entries in attribute_plan.items():
        if definition is None:
            helper = helpers.helper_for(obj, stage.key, kind)
        else:
            parts = parts_by_index.get(int(definition), 1)
            _collection, part_objects = helpers.ensure_definition_parts(
                obj, stage.key, int(definition), parts
            )
            helper = part_objects[part if part is not None else 0][kind]
        if helper is None:
            continue
        if not entries and not _has_generic_attributes(helper.data):
            continue
        _bump_id(helper)
        for note in geometry_io.write_attributes(helper.data, entries, prune=True):
            prefs.log("[stageloom] %s: %s" % (stage.key, note), flush=True)
        helper.update_tag()


def _prepare_entries(entries):
    """Pair each section value with its protocol dtype without coercing it.

    Container values (decoded ``array.array`` or numpy arrays) keep their own
    dtype so the shared validator rejects a mismatch; a plain Python sequence
    (legacy direct callers) carries no container dtype and is converted by the
    geometry writer after validation.
    """
    prepared = []
    for name, values in entries:
        dtype = validation.section_dtype(name) or _dtype_of(name)
        prepared.append((name, dtype, values))
    return prepared


def _apply_mesh(helper, entries, topology=None, previous=None):
    """Write one mesh helper's group and return the topology now displayed.

    The base and every definition helper get the response token and the token
    the stage displayed last; ``sections_to_mesh`` owns the topology decision.
    No entries means the group is gone: the helper is cleared and no token is
    returned, so the stage forgets a topology that no longer describes what it
    shows.
    """
    mesh = helper.data
    if not entries:
        if len(mesh.vertices) or len(mesh.polygons):
            _bump_id(helper)
            mesh.clear_geometry()
            helper.update_tag()
        return None
    _bump_id(helper)
    geometry_io.sections_to_mesh(
        mesh, _prepare_entries(entries), topology=topology, previous=previous,
        validated=True,
    )
    helper.update_tag()
    return topology


def _apply_curves(helper, entries):
    if not entries:
        if len(helper.data.splines):
            _bump_id(helper)
            helper.data.splines.clear()
            helper.update_tag()
        return
    _bump_id(helper)
    geometry_io.sections_to_curve(
        helper.data, _prepare_entries(entries), validated=True
    )
    helper.update_tag()


def _apply_points(helper, entries):
    if not entries:
        if len(helper.data.points):
            _bump_id(helper)
            helper.data.resize(0)
            helper.update_tag()
        return
    _bump_id(helper)
    geometry_io.sections_to_points(
        helper.data, _prepare_entries(entries), validated=True
    )
    helper.update_tag()


def _dtype_of(name):
    if name.endswith(".colors") or name in ("crv.types", "crv.orders", "crv.knots_mode", "crv.cyclic"):
        return "u8"
    if (
        name.endswith(".verts")
        or name.endswith(".crease_values")
        or name.endswith(".points")
        or name.endswith(".positions")
        or name.endswith(".radii")
        or name.endswith("inst.transforms")
    ):
        return "f32"
    return "u32"

