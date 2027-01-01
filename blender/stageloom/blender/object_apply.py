"""Blender-side objects/1 apply and reconciliation (protocol §5.3, plan §6).

The geometry writers keep their existing helpers/definitions. This module adds
the authored object layer on top: one named prototype object per object record,
a stage-owned collection tree mirroring the collection hierarchy, material
datablock reuse/copy-on-write, material slots and per-element material indices.
"""

from __future__ import annotations

import json

import bpy
import numpy as np

from . import helpers, object_meta, prefs


def _canonical(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def _record_ids(record):
    ids = record.get("ids") if isinstance(record, dict) else None
    if not isinstance(ids, dict):
        return set()
    return set(ids.items())


def _local_keys(records):
    """Stage-local reconciliation keys: primary path + name + duplicate ordinal."""
    counts = {}
    keys = []
    for record in records:
        path = tuple(record.get("primary_path") or ())
        name = record.get("name") or ""
        base = (path, name)
        ordinal = counts.get(base, 0)
        counts[base] = ordinal + 1
        keys.append([list(path), name, ordinal])
    return keys


def _key_tuple(key):
    return (tuple(key[0] or ()), key[1] or "", int(key[2]))


def _note(notes, message):
    if notes is None:
        return
    if hasattr(notes, "append"):
        if message not in notes:
            notes.append(message)
    if prefs is not None:
        prefs.log("[stageloom] " + message, flush=True)


def _helper_for_geometry(stack_obj, stage_key, record, parts_by_index):
    """The internal helper object(s) whose data an object record references."""
    if record.get("kind") == "instance":
        return []
    geometry = record.get("geometry", "base")
    if geometry == "base":
        return [
            helper for helper in (
                helpers.helper_for(stack_obj, stage_key, kind)
                for kind in helpers.KINDS
            ) if helper is not None
        ]
    if not isinstance(geometry, dict):
        return []
    index = int(geometry.get("definition", 0))
    part = int(geometry.get("part", 0))
    parts = parts_by_index.get(index, 1)
    part_arg = part if parts > 1 else None
    return [
        helper for helper in (
            bpy.data.objects.get(
                helpers.definition_name(stack_obj, stage_key, index, kind, part=part_arg)
            )
            for kind in helpers.KINDS
        ) if helper is not None
    ]


def _choose_helper(helpers_list, sections):
    """Prefer a non-empty helper matching the geometry the response carries."""
    if not helpers_list:
        return None
    for helper in helpers_list:
        if helper.type == "MESH" and len(helper.data.polygons):
            return helper
    for helper in helpers_list:
        if helper.type == "CURVE" and len(helper.data.splines):
            return helper
    for helper in helpers_list:
        if helper.type == "POINTCLOUD" and len(helper.data.points):
            return helper
    return helpers_list[0]


def _desired_prototype_name(record, stage_key, index):
    return object_meta.stage_datablock_name(record, stage_key, index)


def _note_collision(notes, kind, desired, actual):
    if actual and desired and actual != desired:
        _note(notes, "%s name %r was taken; materialized as %r" % (kind, desired, actual))


def _match_records(records, existing, record_of):
    """Match incoming records to existing helpers: native ids then local keys."""
    matched = [None] * len(records)
    used = set()
    existing_info = []
    for obj in existing:
        old = record_of(obj) or {}
        existing_info.append((obj, _record_ids(old), object_meta.local_key_prop(obj)))
    # Pass 1: any shared native identity (platform + id).
    for index, record in enumerate(records):
        ids = _record_ids(record)
        if not ids:
            continue
        for position, (obj, old_ids, _key) in enumerate(existing_info):
            if position in used:
                continue
            if ids & old_ids:
                matched[index] = obj
                used.add(position)
                break
    # Pass 2: stage-local path/name (+ ordinal for unnamed duplicates).
    keys = _local_keys(records)
    remaining = {}
    for position, (obj, _ids, old_key) in enumerate(existing_info):
        if position in used:
            continue
        if old_key is None:
            old = record_of(obj) or {}
            old_path = tuple(old.get("primary_path") or ())
            old_name = old.get("name") or ""
            old_key = (old_path, old_name, 0)
        remaining.setdefault(_key_tuple(old_key), []).append(position)
    for index, key in enumerate(keys):
        if matched[index] is not None:
            continue
        bucket = remaining.get(_key_tuple(key))
        while bucket:
            position = bucket.pop(0)
            if position in used:
                continue
            matched[index] = existing_info[position][0]
            used.add(position)
            break
    return matched, [existing_info[i][0] for i in range(len(existing_info)) if i not in used]


def _match_collections(records, existing):
    matched = [None] * len(records)
    used = set()
    info = []
    for coll in existing:
        old = object_meta.record_prop(coll) or {}
        info.append((coll, _record_ids(old), old.get("name") or coll.name))
    for index, record in enumerate(records):
        ids = _record_ids(record)
        if not ids:
            continue
        for position, (coll, old_ids, _name) in enumerate(info):
            if position in used:
                continue
            if ids & old_ids:
                matched[index] = coll
                used.add(position)
                break
    for index, record in enumerate(records):
        if matched[index] is not None:
            continue
        name = record.get("name") or ""
        for position, (coll, _ids, old_name) in enumerate(info):
            if position in used:
                continue
            if old_name == name:
                matched[index] = coll
                used.add(position)
                break
    return matched, [info[i][0] for i in range(len(info)) if i not in used]


def _unlink_object_everywhere(obj, keep_names=()):
    for coll in list(obj.users_collection):
        if coll.name in keep_names:
            continue
        try:
            coll.objects.unlink(obj)
        except (ReferenceError, RuntimeError):
            pass


def _link_object(obj, collections, root):
    targets = [coll for coll in collections if coll is not None]
    if not targets and root is not None:
        targets = [root]
    for coll in targets:
        try:
            if obj.name not in coll.objects:
                coll.objects.link(obj)
        except (ReferenceError, RuntimeError):
            pass


def _write_data_materials(data, materials, count):
    """Write the shared material list on the geometry datablock itself.

    Mesh/curve/point data is what Geometry Nodes output and the renderer read:
    an OBJECT-linked slot alone leaves the helper data with an empty material
    slot, which is why staged geometry rendered without its material. Data slots
    carry the common list; per-object overrides still use OBJECT-linked slots
    below when two authored objects share one datablock with different styles.
    """
    slots = getattr(data, "materials", None)
    if slots is None:
        return False
    try:
        if len(slots) != count:
            slots.clear()
            for _ in range(count):
                slots.append(None)
        for index in range(count):
            material = materials[index] if index < len(materials) else None
            if slots[index] != material:
                slots[index] = material
    except (AttributeError, RuntimeError, TypeError):
        return False
    return True


def _assign_slots(obj, materials, data_materials, slot_count):
    """Assign an object's slots, falling back to OBJECT links only on mismatch."""
    data = getattr(obj, "data", None)
    if data is None or not hasattr(data, "materials"):
        return
    try:
        slots = obj.material_slots
    except (AttributeError, ReferenceError):
        return
    for index in range(min(slot_count, len(slots))):
        slot = slots[index]
        desired = materials[index] if index < len(materials) else None
        shared = (
            data_materials is not None
            and index < len(data_materials)
            and data_materials[index] == desired
        )
        try:
            slot.link = "DATA" if shared else "OBJECT"
        except (AttributeError, TypeError, RuntimeError):
            pass
        try:
            if slot.material != desired:
                slot.material = desired
        except (AttributeError, TypeError, RuntimeError):
            pass


def _source_material(ids):
    blender_id = ids.get("blender") if isinstance(ids, dict) else None
    if not isinstance(blender_id, str) or not blender_id.startswith("MATERIAL:"):
        return None
    wanted = blender_id[len("MATERIAL:"):]
    fallback = None
    for mat in bpy.data.materials:
        if mat.get(object_meta.MATERIAL_OWNER_PROP):
            if fallback is None and object_meta.native_id("MATERIAL", mat) == blender_id:
                fallback = mat
            continue
        if object_meta.native_id("MATERIAL", mat) == blender_id:
            return mat
        if mat.name == wanted:
            fallback = mat
    return fallback


def _stage_material_target(base, record, stack_obj, stage, stack_id, stage_id,
                           source_ids, source_key, notes):
    name = record.get("name") or (base.name if base is not None else "Material")
    suffix = "-%s" % stage.key
    limit = 63 - len(suffix)
    if limit > 0 and len(name) > limit:
        name = name[:limit]
    desired = name + suffix
    if base is not None:
        try:
            target = base.copy()
        except (ReferenceError, RuntimeError):
            target = bpy.data.materials.new(desired)
    else:
        target = bpy.data.materials.new(desired)
    object_meta.stamp_owner(
        target, object_meta.MATERIAL_OWNER_PROP, stack_obj, stage,
        stack_id=stack_id, stage_id=stage_id,
    )
    target[object_meta.MATERIAL_SOURCE_IDS_PROP] = json.dumps(
        source_ids, sort_keys=True, separators=(",", ":")
    )
    target[object_meta.MATERIAL_SOURCE_NAME_PROP] = record.get("name") or desired
    target[object_meta.MATERIAL_SOURCE_KEY_PROP] = source_key
    target[object_meta.RECORD_PROP] = _canonical(record)
    if target.name != desired:
        target.name = desired
        _note_collision(notes, "material", desired, target.name)
    object_meta.apply_material_state(target, record)
    target[object_meta.MATERIAL_SOURCE_NAME_PROP] = record.get("name") or desired
    object_meta.stamp_owner(
        target, object_meta.MATERIAL_OWNER_PROP, stack_obj, stage,
        stack_id=stack_id, stage_id=stage_id,
    )
    return target


def _resolve_materials(stack_obj, stage, materials, notes):
    stack_id = ""
    record = getattr(stack_obj, "gh_stack", None)
    if record is not None:
        stack_id = record.stack_id
    stage_id = object_meta.stage_owner_id(stack_obj, stage.key, stack_id=stack_id)
    existing_owned = {}
    for mat in object_meta.owned_materials(stack_obj, stage.key):
        key = mat.get(object_meta.MATERIAL_SOURCE_KEY_PROP)
        if isinstance(key, str) and key:
            existing_owned[key] = mat
    resolved = []
    used_stage = set()
    source_by_key = {}
    for index, record in enumerate(materials):
        ids = record.get("ids") or {}
        name = record.get("name") or ""
        source_key = _canonical(ids) + "|" + name if ids else "name:" + name
        # Repeated identical references in one table resolve to the same copy.
        if source_key in source_by_key:
            resolved.append(source_by_key[source_key])
            continue
        source = _source_material(ids) if ids else None
        owned = existing_owned.get(source_key)
        if source is not None and object_meta.material_matches(source, record):
            # The record matches the source: reuse it; any old stage copy is
            # obsolete and cleaned up after slot assignment.
            chosen = source
        else:
            chosen = owned
            if chosen is None:
                chosen = _stage_material_target(
                    source, record, stack_obj, stage, stack_id, stage_id,
                    ids, source_key, notes,
                )
            else:
                if not object_meta.material_matches(chosen, record):
                    object_meta.apply_material_state(chosen, record)
                name_source = record.get("name") or chosen.name
                suffix = "-%s" % stage.key
                limit = 63 - len(suffix)
                if limit > 0 and len(name_source) > limit:
                    name_source = name_source[:limit]
                desired = name_source + suffix
                if chosen.name != desired:
                    chosen.name = desired
                object_meta.stamp_owner(
                    chosen, object_meta.MATERIAL_OWNER_PROP, stack_obj, stage,
                    stack_id=stack_id, stage_id=stage_id,
                )
                chosen[object_meta.MATERIAL_SOURCE_IDS_PROP] = json.dumps(
                    ids, sort_keys=True, separators=(",", ":")
                )
                chosen[object_meta.MATERIAL_SOURCE_NAME_PROP] = record.get("name") or desired
                chosen[object_meta.MATERIAL_SOURCE_KEY_PROP] = source_key
                chosen[object_meta.RECORD_PROP] = _canonical(record)
            if chosen.get(object_meta.MATERIAL_OWNER_PROP):
                used_stage.add(chosen.as_pointer())
        if chosen.get(object_meta.MATERIAL_OWNER_PROP):
            used_stage.add(chosen.as_pointer())
        source_by_key[source_key] = chosen
        resolved.append(chosen)
    return resolved, used_stage


def _write_material_indices(stack_obj, stage, material_indices, sections, notes):
    for descriptor in material_indices or []:
        group = descriptor.get("group")
        if group not in ("mesh", "subd"):
            _note(notes, "per-element material indices on %s are not supported; ignored"
                  % (group,))
            continue
        section_name = descriptor.get("section")
        values = sections.get(section_name)
        if values is None:
            continue
        definition = descriptor.get("definition")
        part = descriptor.get("part")
        if definition is None:
            helper = helpers.helper_for(stack_obj, stage.key, "mesh")
        else:
            # A single-part definition descriptor omits part; multi-part carries
            # it. The helper for part p is looked up by its internal name.
            part_arg = part
            helper = bpy.data.objects.get(
                helpers.definition_name(
                    stack_obj, stage.key, int(definition), "mesh", part=part_arg,
                )
            )
        if helper is None or not isinstance(helper.data, bpy.types.Mesh):
            continue
        mesh = helper.data
        if len(mesh.polygons) != len(values):
            _note(notes, "material indices for %s do not match %d face(s)"
                  % (section_name, len(mesh.polygons)))
            continue
        array = np.asarray(values, dtype=np.int32)
        try:
            mesh.polygons.foreach_set("material_index", array)
            mesh.update()
        except (AttributeError, RuntimeError, TypeError, ValueError):
            continue


def apply_metadata(stack_obj, stage, metadata, sections, notes=None):
    """Reconcile prototypes, collection tree, materials and slot indices.

    ``metadata`` is the validated dict from ``validate_metadata`` plus the
    material descriptor list validated against the frame's sections.
    """
    objects = metadata.get("objects") or []
    collections = metadata.get("collections") or []
    materials = metadata.get("materials") or []
    material_indices = metadata.get("material_indices") or []
    record = getattr(stack_obj, "gh_stack", None)
    stack_id = record.stack_id if record is not None else ""
    stage_id = object_meta.stage_owner_id(stack_obj, stage.key, stack_id=stack_id)

    parts_by_index = metadata.get("parts_by_index") or {}

    # 1. Collection tree: reuse, rename, create missing, then reconcile links.
    existing_collections = object_meta.owned_stage_collections(stack_obj, stage.key)
    collection_matches, obsolete_collections = _match_collections(
        collections, existing_collections
    )
    collection_objects = []
    for index, coll_record in enumerate(collections):
        coll = collection_matches[index]
        desired = object_meta.stage_datablock_name(coll_record, stage.key, index)
        if coll is None:
            coll = bpy.data.collections.new(desired)
        elif coll.name != desired:
            coll.name = desired
        _note_collision(notes, "collection", desired, coll.name)
        coll.hide_viewport = True
        coll.hide_render = True
        object_meta.stamp_owner(
            coll, object_meta.COLLECTION_OWNER_PROP, stack_obj, stage,
            stack_id=stack_id, stage_id=stage_id,
        )
        coll[object_meta.RECORD_PROP] = _canonical(coll_record)
        collection_objects.append(coll)
    stage_scene = helpers.stage_scene()
    root = stage_scene.collection
    owned_collection_set = set(collection_objects) | set(existing_collections)
    for index, coll_record in enumerate(collections):
        coll = collection_objects[index]
        parents = [
            collection_objects[parent]
            for parent in (coll_record.get("parents") or ())
            if 0 <= parent < len(collection_objects)
        ]
        if not parents:
            parents = [root]
        desired = set(parents)
        for candidate in list(owned_collection_set) + [root]:
            try:
                if candidate != coll and coll.name in candidate.children:
                    if candidate not in desired:
                        candidate.children.unlink(coll)
            except (AttributeError, ReferenceError, RuntimeError):
                continue
        for scene in bpy.data.scenes:
            try:
                if scene is not stage_scene and scene.collection.children.get(coll.name):
                    scene.collection.children.unlink(coll)
            except (AttributeError, ReferenceError, RuntimeError):
                continue
        for parent in parents:
            try:
                if coll.name not in parent.children:
                    parent.children.link(coll)
            except (AttributeError, ReferenceError, RuntimeError):
                continue

    # 2. Materials: reuse unchanged source datablocks, copy changed/new ones.
    resolved_materials, used_stage_materials = _resolve_materials(
        stack_obj, stage, materials, notes
    )

    # 3. Prototypes: match by native identity then stage-local key.
    existing_prototypes = object_meta.owned_prototypes(stack_obj, stage.key)
    prototype_matches, obsolete_prototypes = _match_records(
        objects, existing_prototypes, object_meta.record_prop
    )
    keys = _local_keys(objects)
    prototypes = []
    for index, obj_record in enumerate(objects):
        kind = obj_record.get("kind", "geometry")
        if kind == "instance":
            desired_data = None
            desired_type = "EMPTY"
        else:
            internal = _helper_for_geometry(
                stack_obj, stage.key, obj_record, parts_by_index
            )
            # definitions parts are looked up by part argument; find by helper
            # name directly for geometry dictionaries.
            geometry = obj_record.get("geometry")
            if isinstance(geometry, dict):
                definition = int(geometry.get("definition", 0))
                part = int(geometry.get("part", 0))
                helper = None
                for candidate_part in (part, None):
                    helper = bpy.data.objects.get(
                        helpers.definition_name(
                            stack_obj, stage.key, definition, "mesh",
                            part=candidate_part,
                        )
                    )
                    if helper is not None:
                        break
                if helper is None:
                    helper = _choose_helper(internal, sections)
            else:
                helper = _choose_helper(internal, sections)
            desired_data = getattr(helper, "data", None) if helper is not None else None
            desired_type = helper.type if helper is not None else "EMPTY"
        prototype = prototype_matches[index]
        desired_name = _desired_prototype_name(obj_record, stage.key, index)
        if prototype is not None and prototype.type != desired_type:
            bpy.data.objects.remove(prototype, do_unlink=True)
            prototype = None
        if prototype is None:
            prototype = bpy.data.objects.new(desired_name, desired_data)
        else:
            if prototype.name != desired_name:
                prototype.name = desired_name
            if desired_type != "EMPTY" and prototype.data != desired_data:
                try:
                    prototype.data = desired_data
                except (AttributeError, TypeError, RuntimeError):
                    pass
        _note_collision(notes, "helper", desired_name, prototype.name)
        prototype.hide_viewport = True
        prototype.hide_render = True
        try:
            prototype.display_type = "WIRE"
        except (AttributeError, TypeError, ValueError):
            pass
        object_meta.stamp_helper(
            prototype, obj_record, stage_key=stage.key, stage_id=stage_id,
            stack_id=stack_id, prototype=True, materialized_as=prototype.name,
            local_key=keys[index],
        )
        member_collections = [
            collection_objects[coll_index]
            for coll_index in (obj_record.get("collections") or ())
            if 0 <= coll_index < len(collection_objects)
        ]
        _unlink_object_everywhere(prototype)
        _link_object(prototype, member_collections, root)
        prototypes.append(prototype)
        # Stamp literal helper objects with the same origin/provenance so a
        # downstream Stage In normalizes them to the original object identity.
        for helper in internal:
            if helper is None:
                continue
            object_meta.stamp_helper(
                helper, obj_record, stage_key=stage.key, stage_id=stage_id,
                stack_id=stack_id, prototype=False,
                materialized_as=prototype.name, local_key=keys[index],
            )

    # Remove obsolete prototypes and collections only after every new record
    # validated and materialized (plan §6.2).
    for prototype in obsolete_prototypes:
        data = getattr(prototype, "data", None)
        bpy.data.objects.remove(prototype, do_unlink=True)
        if data is not None and getattr(data, "users", 1) == 0:
            try:
                if isinstance(data, bpy.types.Mesh):
                    bpy.data.meshes.remove(data)
                elif isinstance(data, bpy.types.Curve):
                    bpy.data.curves.remove(data)
                elif isinstance(data, bpy.types.PointCloud):
                    bpy.data.pointclouds.remove(data)
            except (ReferenceError, RuntimeError):
                pass
    for coll in obsolete_collections:
        try:
            bpy.data.collections.remove(coll)
        except (ReferenceError, RuntimeError):
            pass

    # 4. Material slots: assign per-object materials on prototypes and on the
    # internal helpers the node group reads, using OBJECT-linked slots so
    # shared geometry data can carry different styles per object.
    data_groups = {}

    def add_slot_target(obj, record_materials, order):
        if obj is None:
            return
        data = getattr(obj, "data", None)
        if data is None or not hasattr(data, "materials"):
            return
        entry = data_groups.setdefault(
            data.as_pointer(), {"data": data, "targets": [], "max": 0}
        )
        entry["targets"].append((obj, order, record_materials))
        entry["max"] = max(entry["max"], len(record_materials))

    for index, obj_record in enumerate(objects):
        slot_mats = [
            resolved_materials[slot] if slot is not None and slot < len(resolved_materials)
            else None
            for slot in (obj_record.get("slots") or ())
        ]
        add_slot_target(prototypes[index], slot_mats, index * 2)
        internal = _helper_for_geometry(
            stack_obj, stage.key, obj_record, parts_by_index
        )
        if isinstance(obj_record.get("geometry"), dict):
            geometry = obj_record["geometry"]
            definition = int(geometry.get("definition", 0))
            part = int(geometry.get("part", 0))
            parts = parts_by_index.get(definition, 1)
            part_arg = part if parts > 1 else None
            helper = bpy.data.objects.get(
                helpers.definition_name(
                    stack_obj, stage.key, definition, "mesh", part=part_arg,
                )
            )
            chosen = [helper] if helper is not None else []
        else:
            chosen = internal
        for position, helper in enumerate(chosen):
            add_slot_target(helper, slot_mats, index * 2 + position + 1)
    for entry in data_groups.values():
        targets = sorted(entry["targets"], key=lambda target: target[1])
        representative = targets[0][2]
        count = entry["max"]
        data_materials = [
            representative[index] if index < len(representative) else None
            for index in range(count)
        ]
        if not _write_data_materials(entry["data"], data_materials, count):
            data_materials = None
        for obj, _order, slot_mats in targets:
            desired = [
                slot_mats[index] if index < len(slot_mats) else None
                for index in range(count)
            ]
            _assign_slots(obj, desired, data_materials, count)

    # 5. Remove stage-owned materials that are no longer referenced, and any
    # stale slots on this stage's helpers that still point at them.
    for mat in object_meta.owned_materials(stack_obj, stage.key):
        if mat.as_pointer() in used_stage_materials:
            continue
        for obj in existing_prototypes + prototypes + object_meta.owned_objects(
            stack_obj, stage.key, prototypes=False
        ):
            try:
                slots = obj.material_slots
            except (AttributeError, ReferenceError):
                continue
            for slot in slots:
                try:
                    if slot.material == mat:
                        slot.material = None
                except (AttributeError, TypeError, RuntimeError):
                    pass
        if getattr(mat, "users", 0) == 0:
            try:
                bpy.data.materials.remove(mat)
            except (ReferenceError, RuntimeError):
                pass

    # 6. Refresh material indices after slots were prepared (mesh data may have
    # been untouched; this also runs for a style-only update).
    _write_material_indices(stack_obj, stage, material_indices, sections, notes)
    return prototypes


def metadata_missing(stack_obj, stage, metadata):
    """Whether owned metadata state is absent or structurally stale."""
    if not metadata:
        return False
    objects = metadata.get("objects") or []
    prototypes = object_meta.owned_prototypes(stack_obj, stage.key)
    if len(prototypes) < len(objects):
        return True
    stored_records = []
    for proto in prototypes:
        stored_records.append(_canonical(object_meta.record_prop(proto) or {}))
    for record in objects:
        if _canonical(record) not in stored_records:
            return True
    collections = metadata.get("collections") or []
    owned_collections = object_meta.owned_stage_collections(stack_obj, stage.key)
    if len(owned_collections) < len(collections):
        return True
    stored_collections = [
        _canonical(object_meta.record_prop(coll) or {}) for coll in owned_collections
    ]
    for record in collections:
        if _canonical(record) not in stored_collections:
            return True
    return False


def style_data_targets(stack_obj, stage, metadata):
    """Helper object names whose mesh material_index channel a style apply writes."""
    names = []
    for descriptor in (metadata or {}).get("material_indices") or []:
        if descriptor.get("group") not in ("mesh", "subd"):
            continue
        definition = descriptor.get("definition")
        part = descriptor.get("part")
        if definition is None:
            helper = helpers.helper_for(stack_obj, stage.key, "mesh")
        else:
            helper = bpy.data.objects.get(
                helpers.definition_name(
                    stack_obj, stage.key, int(definition), "mesh", part=part,
                )
            )
        if helper is not None and helper.name not in names:
            names.append(helper.name)
    return names
