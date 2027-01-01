"""Blender-side objects/1 metadata: native identity, collections and materials.

This is the single owner of the helper provenance properties and the Stage In
extractor for the objects/collections/materials tables. Stage Out reconciliation
uses the same naming and provenance helpers so a helper created by one stage is
recognized by the next.
"""

from __future__ import annotations

import json

import bpy
import numpy as np

from ..core import objects as core_objects
from . import stack as stack_mod

# Custom properties stamped on stage-created helper objects. They are native
# Blender storage (not synthetic identity) and let a later Stage In normalize a
# helper back to the authored object it derives from.
ORIGIN_IDS_PROP = "gh_stageloom_origin_ids"
ORIGIN_NAME_PROP = "gh_stageloom_origin_name"
DISPLAY_NAME_PROP = "gh_stageloom_display_name"
STAGE_KEY_PROP = "gh_stageloom_stage_key"
MATERIALIZED_AS_PROP = "gh_stageloom_materialized_as"
STAGE_ID_PROP = "gh_stageloom_stage_id"
RECORD_PROP = "gh_stageloom_record"

HELPER_OWNER_PROP = "gh_stageloom_object_helper"
PROTOTYPE_PROP = "gh_stageloom_object_prototype"
STACK_ID_PROP = "gh_stageloom_stack_id"
LOCAL_KEY_PROP = "gh_stageloom_local_key"
COLLECTION_OWNER_PROP = "gh_stageloom_collection_owner"
MATERIAL_OWNER_PROP = "gh_stageloom_material_owner"
MATERIAL_SOURCE_IDS_PROP = "gh_stageloom_material_source_ids"
MATERIAL_SOURCE_NAME_PROP = "gh_stageloom_material_source_name"
MATERIAL_SOURCE_KEY_PROP = "gh_stageloom_material_source_key"

_NO_OBJECT = 0xFFFFFFFF
_MATERIAL_IMAGE_NODES = ("ShaderNodeTexImage", "ShaderNodeTexEnvironment")


def full_name(id_block):
    """Blender's ID.full_name (includes the library path for linked data)."""
    value = getattr(id_block, "name_full", None)
    if isinstance(value, str) and value:
        return value
    name = getattr(id_block, "name", "")
    library = getattr(id_block, "library", None)
    if library is not None:
        return "%s/%s" % (library.filepath, name)
    return name


def native_id(kind, id_block):
    return "%s:%s" % (kind.upper(), full_name(id_block))


def _json_prop(obj, key, default=None):
    raw = obj.get(key)
    if not isinstance(raw, str) or not raw:
        return default
    try:
        value = json.loads(raw)
    except ValueError:
        return default
    if default is None:
        return value
    return value if isinstance(value, type(default)) else default


def origin_of(obj):
    """``(ids, display_name)`` for a helper, or None for an authored object.

    Helpers created for an authored object carry the original native ids and
    display name; helpers created for GH-created objects carry an empty ids map
    (the helper's own Blender name becomes the native identity on readback) and
    the display name.
    """
    ids = _json_prop(obj, ORIGIN_IDS_PROP)
    if not isinstance(ids, dict):
        return None
    display = obj.get(DISPLAY_NAME_PROP) or obj.get(ORIGIN_NAME_PROP) or ""
    return (dict(ids), display if isinstance(display, str) else "")


def record_identity(obj):
    """Normalized ``(ids, name, materialized_as, origin)`` for one Blender object."""
    original = getattr(obj, "original", None) or obj
    origin = origin_of(original) or origin_of(obj)
    materialized = original.get(MATERIALIZED_AS_PROP) or original.name
    if origin is not None:
        origin_ids, display = origin
        if origin_ids:
            return (
                dict(origin_ids),
                display or original.name,
                materialized,
                dict(origin_ids),
            )
        # GH-created helper: the suffixed helper datablock name is its native
        # Blender identity on the next round trip.
        return (
            {"blender": native_id("OBJECT", original)},
            display or original.name,
            materialized,
            {},
        )
    return (
        {"blender": native_id("OBJECT", original)},
        original.name,
        materialized,
        None,
    )


def stage_owner_id(stack_obj, stage_key, stack_id=None):
    """Opaque owner token for metadata datablocks of one stage."""
    if not stack_id:
        record = stack_mod.stack_of(stack_obj)
        stack_id = record.stack_id if record is not None else ""
        if not stack_id:
            stack_id = getattr(stack_obj, "gh_stack", None)
            stack_id = stack_id.stack_id if stack_id is not None else ""
    return "%s:%s" % (stack_id or "", stage_key or "")


def owner_stack_id(stage_id):
    if isinstance(stage_id, str) and ":" in stage_id:
        return stage_id.split(":", 1)[0]
    return stage_id or ""


def stamp_helper(obj, record, stage_key="", stage_id="", stack_id="",
                 prototype=False, materialized_as=None, local_key=None):
    """Record provenance on a helper object from one object record."""
    ids = record.get("ids") or {}
    name = record.get("name") or ""
    obj[ORIGIN_IDS_PROP] = json.dumps(ids, sort_keys=True, separators=(",", ":"))
    obj[ORIGIN_NAME_PROP] = name
    obj[DISPLAY_NAME_PROP] = name
    obj[STAGE_KEY_PROP] = stage_key or ""
    obj[STAGE_ID_PROP] = stage_id or ""
    obj[STACK_ID_PROP] = stack_id or owner_stack_id(stage_id)
    obj[RECORD_PROP] = json.dumps(record, sort_keys=True, separators=(",", ":"))
    obj[HELPER_OWNER_PROP] = True
    obj[PROTOTYPE_PROP] = bool(prototype)
    if local_key is not None:
        obj[LOCAL_KEY_PROP] = json.dumps(local_key, sort_keys=True, separators=(",", ":"))
    obj[MATERIALIZED_AS_PROP] = materialized_as or obj.name


def clear_helper_stamp(obj):
    for key in (
        ORIGIN_IDS_PROP, ORIGIN_NAME_PROP, DISPLAY_NAME_PROP, STAGE_KEY_PROP,
        STAGE_ID_PROP, STACK_ID_PROP, RECORD_PROP, HELPER_OWNER_PROP,
        PROTOTYPE_PROP, MATERIALIZED_AS_PROP, LOCAL_KEY_PROP,
    ):
        if key in obj:
            try:
                del obj[key]
            except (KeyError, TypeError, RuntimeError):
                pass


def record_prop(obj):
    raw = obj.get(RECORD_PROP)
    if not isinstance(raw, str) or not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def local_key_prop(obj):
    raw = obj.get(LOCAL_KEY_PROP)
    if not isinstance(raw, str) or not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if isinstance(value, list) and len(value) == 3:
        return (tuple(value[0] or ()), value[1] or "", int(value[2]))
    return None


def stamp_owner(id_block, prop, stack_obj, stage, stack_id=None, stage_id=None):
    if stack_id is None:
        record = stack_mod.stack_of(stack_obj)
        stack_id = record.stack_id if record is not None else ""
    if stage_id is None:
        stage_id = stage_owner_id(stack_obj, stage.key, stack_id=stack_id)
    id_block[prop] = True
    id_block[STAGE_ID_PROP] = stage_id
    id_block[STAGE_KEY_PROP] = stage.key or ""
    id_block[STACK_ID_PROP] = stack_id or ""
    return stage_id


def owned_objects(stack_obj, stage_key, prototypes=None):
    """Stamped helper objects owned by one stage (optionally prototypes only)."""
    record = stack_mod.stack_of(stack_obj)
    stack_id = record.stack_id if record is not None else ""
    stage_id = stage_owner_id(stack_obj, stage_key, stack_id=stack_id)
    found = []
    for obj in bpy.data.objects:
        if not obj.get(HELPER_OWNER_PROP) or obj.get(STAGE_ID_PROP) != stage_id:
            continue
        if prototypes is True and not obj.get(PROTOTYPE_PROP):
            continue
        if prototypes is False and obj.get(PROTOTYPE_PROP):
            continue
        found.append(obj)
    return found


def owned_prototypes(stack_obj, stage_key):
    return owned_objects(stack_obj, stage_key, prototypes=True)


def owned_stage_collections(stack_obj, stage_key):
    record = stack_mod.stack_of(stack_obj)
    stack_id = record.stack_id if record is not None else ""
    stage_id = stage_owner_id(stack_obj, stage_key, stack_id=stack_id)
    return [
        coll for coll in bpy.data.collections
        if coll.get(COLLECTION_OWNER_PROP) and coll.get(STAGE_ID_PROP) == stage_id
    ]


def owned_materials(stack_obj, stage_key):
    record = stack_mod.stack_of(stack_obj)
    stack_id = record.stack_id if record is not None else ""
    stage_id = stage_owner_id(stack_obj, stage_key, stack_id=stack_id)
    return [
        mat for mat in bpy.data.materials
        if mat.get(MATERIAL_OWNER_PROP) and mat.get(STAGE_ID_PROP) == stage_id
    ]


def _remove_object_raw(obj):
    data = getattr(obj, "data", None)
    bpy.data.objects.remove(obj, do_unlink=True)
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


def remove_stage_objects(stack_obj, stage_key):
    """Remove all objects/collections/materials owned by one stage."""
    for obj in list(owned_prototypes(stack_obj, stage_key)):
        _remove_object_raw(obj)
    for obj in list(owned_objects(stack_obj, stage_key, prototypes=False)):
        clear_helper_stamp(obj)
    for coll in list(owned_stage_collections(stack_obj, stage_key)):
        for child in list(coll.objects):
            try:
                coll.objects.unlink(child)
            except (ReferenceError, RuntimeError):
                pass
        try:
            bpy.data.collections.remove(coll)
        except (ReferenceError, RuntimeError):
            pass
    for mat in list(owned_materials(stack_obj, stage_key)):
        if getattr(mat, "users", 0) == 0:
            try:
                bpy.data.materials.remove(mat)
            except (ReferenceError, RuntimeError):
                pass


def rename_stage_objects(stack_obj, old_key, new_key):
    """Rename metadata-owned datablocks to the new stage-key suffix in place."""
    if not old_key or old_key == new_key:
        return
    stack_id = ""
    record = stack_mod.stack_of(stack_obj)
    if record is not None:
        stack_id = record.stack_id
    old_id = stage_owner_id(stack_obj, old_key, stack_id=stack_id)
    new_id = stage_owner_id(stack_obj, new_key, stack_id=stack_id)
    for obj in bpy.data.objects:
        if not obj.get(HELPER_OWNER_PROP) or obj.get(STAGE_ID_PROP) != old_id:
            continue
        obj[STAGE_ID_PROP] = new_id
        obj[STAGE_KEY_PROP] = new_key
        rec = record_prop(obj) or {}
        display = rec.get("name") or obj.get(DISPLAY_NAME_PROP) or obj.name
        base = display if display else obj.name
        if obj.get(PROTOTYPE_PROP):
            desired = stage_datablock_name(rec or {"name": base}, new_key)
            if obj.name != desired:
                obj.name = desired
            obj[MATERIALIZED_AS_PROP] = obj.name
        else:
            # Internal helpers keep their stable SL name; provenance reports
            # the owned prototype-style suffixed name for the next stage.
            obj[MATERIALIZED_AS_PROP] = stage_datablock_name(
                {"name": rec.get("name") or display} if rec else {"name": display},
                new_key,
            )
    for coll in bpy.data.collections:
        if coll.get(COLLECTION_OWNER_PROP) and coll.get(STAGE_ID_PROP) == old_id:
            coll[STAGE_ID_PROP] = new_id
            coll[STAGE_KEY_PROP] = new_key
            rec = record_prop(coll) or {}
            desired = stage_datablock_name(
                {"name": rec.get("name") or coll.name}, new_key
            )
            if coll.name != desired:
                coll.name = desired
    for mat in bpy.data.materials:
        if mat.get(MATERIAL_OWNER_PROP) and mat.get(STAGE_ID_PROP) == old_id:
            mat[STAGE_ID_PROP] = new_id
            mat[STAGE_KEY_PROP] = new_key
            source_name = mat.get(MATERIAL_SOURCE_NAME_PROP) or mat.name
            suffix = "-%s" % new_key
            base = source_name
            if base.endswith("-%s" % old_key):
                base = base[: -len("-%s" % old_key)]
            limit = 63 - len(suffix)
            if limit > 0 and len(base) > limit:
                base = base[:limit]
            desired = base + suffix
            if mat.name != desired:
                mat.name = desired


def sweep_stage_metadata(live_stack_ids, live_stage_ids):
    """Remove owned metadata datablocks whose stack/stage is gone."""
    live_stack_ids = set(live_stack_ids or ())
    live_stage_ids = set(live_stage_ids or ())
    for obj in list(bpy.data.objects):
        if not obj.get(HELPER_OWNER_PROP):
            continue
        sid = obj.get(STAGE_ID_PROP)
        if sid and sid not in live_stage_ids and owner_stack_id(sid) not in live_stack_ids:
            _remove_object_raw(obj)
    for coll in list(bpy.data.collections):
        if not coll.get(COLLECTION_OWNER_PROP):
            continue
        sid = coll.get(STAGE_ID_PROP)
        if sid and sid not in live_stage_ids and owner_stack_id(sid) not in live_stack_ids:
            try:
                bpy.data.collections.remove(coll)
            except (ReferenceError, RuntimeError):
                pass
    for mat in list(bpy.data.materials):
        if not mat.get(MATERIAL_OWNER_PROP):
            continue
        sid = mat.get(STAGE_ID_PROP)
        if sid and sid not in live_stage_ids and owner_stack_id(sid) not in live_stack_ids:
            if getattr(mat, "users", 0) == 0:
                try:
                    bpy.data.materials.remove(mat)
                except (ReferenceError, RuntimeError):
                    pass


def material_state(mat):
    """Mutable material state for snapshot/restore and equality checks."""
    viewport = [float(c) for c in mat.diffuse_color]
    state = {
        "viewport_color": viewport,
        "base_color": list(viewport),
        "metallic": 0.0,
        "roughness": 0.5,
        "alpha": 1.0,
        "emission_color": [0.0, 0.0, 0.0, 1.0],
        "emission_strength": 0.0,
    }
    node = _principled_of(mat)
    if node is not None:
        state["base_color"] = _principled_color(node, ("Base Color",), viewport)
        state["metallic"] = _principled_float(node, ("Metallic",), 0.0)
        state["roughness"] = _principled_float(node, ("Roughness",), 0.5)
        state["alpha"] = _principled_float(node, ("Alpha",), 1.0)
        state["emission_color"] = _principled_color(
            node, ("Emission Color", "Emission"), state["emission_color"]
        )
        state["emission_strength"] = _principled_float(
            node, ("Emission Strength",), 0.0
        )
    passthrough = {}
    for field in ("use_backface_culling", "surface_render_method", "blend_method"):
        if hasattr(mat, field):
            value = getattr(mat, field)
            if isinstance(value, (bool, int, float, str)):
                passthrough[field] = value
    state["passthrough"] = {"blender": passthrough}
    return state


def _socket_set(node, names, value):
    for name in names:
        socket = node.inputs.get(name)
        if socket is None:
            continue
        try:
            if isinstance(value, (list, tuple)):
                socket.default_value = tuple(value[: len(socket.default_value)])
            else:
                socket.default_value = value
            return True
        except (AttributeError, TypeError, ValueError):
            continue
    return False


def apply_material_state(mat, record):
    """Apply a canonical material record/state to a Blender material."""
    viewport = record.get("viewport_color") or [0.8, 0.8, 0.8, 1.0]
    mat.diffuse_color = tuple(float(item) for item in viewport[:4])
    node = _principled_of(mat)
    if node is not None:
        _socket_set(node, ("Base Color",), record.get("base_color") or viewport)
        _socket_set(node, ("Metallic",), float(record.get("metallic", 0.0)))
        _socket_set(node, ("Roughness",), float(record.get("roughness", 0.5)))
        _socket_set(node, ("Alpha",), float(record.get("alpha", 1.0)))
        _socket_set(
            node, ("Emission Color", "Emission"),
            record.get("emission_color") or [0.0, 0.0, 0.0, 1.0],
        )
        _socket_set(
            node, ("Emission Strength",),
            float(record.get("emission_strength", 0.0)),
        )
    passthrough = record.get("passthrough") or {}
    blender_fields = passthrough.get("blender") if isinstance(passthrough, dict) else None
    if isinstance(blender_fields, dict):
        for field, value in blender_fields.items():
            if field in ("use_backface_culling", "surface_render_method", "blend_method"):
                if hasattr(mat, field):
                    try:
                        setattr(mat, field, value)
                    except (AttributeError, TypeError, ValueError):
                        pass


def material_matches(mat, record):
    """Whether a material already carries the record's viewport/PBR subset."""
    current = material_state(mat)
    for field in (
        "viewport_color", "base_color", "emission_color",
    ):
        left = current.get(field) or []
        right = record.get(field) or []
        if len(left) != len(right):
            return False
        for a, b in zip(left, right):
            if abs(float(a) - float(b)) > 1e-4:
                return False
    for field in ("metallic", "roughness", "alpha", "emission_strength"):
        if abs(float(current.get(field, 0.0)) - float(record.get(field, 0.0))) > 1e-4:
            return False
    return True


def display_name_for(record, index=0):
    name = record.get("name")
    if isinstance(name, str) and name:
        return name
    return "Object.%03d" % int(index)


def stage_datablock_name(record, stage_key, index=0):
    """The stage-suffixed Blender datablock name (protocol §3.3)."""
    base = display_name_for(record, index)
    suffix = "-%s" % stage_key
    # Blender caps ID names at 63 bytes; leave room for the stage suffix and
    # let Blender's own .001 collision fallback handle clashes.
    limit = 63 - len(suffix)
    if limit > 0 and len(base) > limit:
        base = base[:limit]
    return base + suffix


def _principled_float(node, names, default):
    for name in names:
        socket = node.inputs.get(name)
        if socket is None:
            continue
        value = getattr(socket, "default_value", default)
        if isinstance(value, (int, float)):
            return float(value)
        try:
            return float(value[0])
        except (TypeError, ValueError, IndexError):
            return default
    return default


def _principled_color(node, names, default):
    for name in names:
        socket = node.inputs.get(name)
        if socket is None:
            continue
        value = getattr(socket, "default_value", None)
        if value is None:
            continue
        try:
            return [float(value[0]), float(value[1]), float(value[2]), float(value[3])]
        except (TypeError, ValueError, IndexError):
            continue
    return list(default)


def _principled_of(material):
    tree = getattr(material, "node_tree", None)
    if tree is None:
        return None
    for node in tree.nodes:
        if node.bl_idname == "ShaderNodeBsdfPrincipled":
            return node
    return None


def material_record(material, notes=None):
    """One canonical material record from a Blender material datablock."""
    viewport = [float(c) for c in material.diffuse_color]
    base = list(viewport)
    metallic = 0.0
    roughness = 0.5
    alpha = 1.0
    emission = [0.0, 0.0, 0.0, 1.0]
    strength = 0.0
    node = _principled_of(material)
    if node is not None:
        base = _principled_color(node, ("Base Color",), viewport)
        metallic = _principled_float(node, ("Metallic",), 0.0)
        roughness = _principled_float(node, ("Roughness",), 0.5)
        alpha = _principled_float(node, ("Alpha",), 1.0)
        emission = _principled_color(node, ("Emission Color", "Emission"), emission)
        strength = _principled_float(node, ("Emission Strength",), 0.0)
        tree = getattr(material, "node_tree", None)
        if tree is not None and any(
            item.bl_idname in _MATERIAL_IMAGE_NODES for item in tree.nodes
        ):
            _note(notes, "material %r uses image nodes; carried as fallback colour" % material.name)
    passthrough = {"blender": {}}
    for field in ("use_backface_culling", "surface_render_method", "blend_method"):
        if hasattr(material, field):
            value = getattr(material, field)
            if isinstance(value, (bool, int, float, str)):
                passthrough["blender"][field] = value
    source_ids = _json_prop(material, MATERIAL_SOURCE_IDS_PROP)
    if not isinstance(source_ids, dict) or not source_ids:
        source_ids = {"blender": native_id("MATERIAL", material)}
    source_name = material.get(MATERIAL_SOURCE_NAME_PROP)
    display = source_name if isinstance(source_name, str) and source_name else material.name
    result = {
        "ids": source_ids,
        "name": display,
        "viewport_color": viewport,
        "base_color": base,
        "metallic": metallic,
        "roughness": roughness,
        "alpha": alpha,
        "emission_color": emission,
        "emission_strength": strength,
        "passthrough": passthrough,
    }
    if material.name != display:
        result["materialized_as"] = material.name
    return result


def _note(notes, message):
    if notes is None:
        return
    try:
        if message not in notes:
            notes.append(message)
    except AttributeError:
        pass


def _object_materials(obj):
    """Ordered material datablocks of an object (or mesh data), with Nones."""
    if obj is None:
        return []
    slots = getattr(obj, "material_slots", None)
    if slots is not None and len(slots):
        return [slot.material for slot in slots]
    data = getattr(obj, "data", None)
    materials = getattr(data, "materials", None)
    if materials is not None:
        return [material for material in materials]
    return []


def _source_object(blender_ref):
    if not isinstance(blender_ref, bpy.types.Object):
        return None
    original = getattr(blender_ref, "original", None)
    return original if isinstance(original, bpy.types.Object) else blender_ref


class ExtractionContext:
    """Collects objects/collections/materials while geometry is serialized."""

    def __init__(self, stack_obj, stage_key="", notes=None):
        self.stack_obj = stack_obj
        self.stage_key = stage_key or ""
        self.notes = notes
        self.objects = []
        self.collections = []
        self.materials = []
        self.material_indices = []
        self._material_by_key = {}
        self._record_by_key = {}
        self._sources = {}
        self._collection_objs = {}
        self._object_collections = {}
        self._collecting_notes = notes if notes is not None else []
        self._mesh_section_count = 0
        self.base_index = None
        base = _source_object(stack_obj) or stack_obj
        self._register_object(base, kind="geometry")
        self.base_index = len(self.objects) - 1
        matrix = getattr(base, "matrix_world", None)
        if matrix is not None:
            # The prefix geometry is stack-local (protocol §4.3), so the base
            # object's world transform travels on its object record. Grasshopper
            # applies it to place native ModelObjects in the Rhino document and
            # maps the response back to stack-local before it reaches Blender.
            self.objects[self.base_index]["transform"] = [
                float(value)
                for value in np.asarray(matrix, dtype=np.float32).reshape(-1)
            ]

    # ------------------------------------------------------------- sources

    def bind_source(self, reference, source):
        """Associate a GeometrySet reference with the Object it came from."""
        if reference is not None and source is not None:
            self._sources[id(reference)] = source

    def source_for(self, reference):
        source = self._sources.get(id(reference))
        if source is not None:
            return source
        return _source_object(reference)

    @staticmethod
    def _reference_has_components(reference):
        for member in ("mesh", "curves", "pointcloud"):
            component = getattr(reference, member, None)
            if component is None:
                continue
            count = (
                len(component.vertices) if member == "mesh"
                else len(component.points) if member in ("curves", "pointcloud")
                else 0
            )
            if count:
                return True
        return False

    def reference_object(self, reference, depth=0):
        """The authored Object a GeometrySet reference stands for, if any.

        A node group's Object Info output is a componentless GeometrySet
        wrapper around one Object reference. Resolving it keeps the instanced
        object's identity, name and materials on its definition and placement
        records instead of manufacturing an empty synthetic record.
        """
        if reference is None or depth >= 8:
            return None
        source = self.source_for(reference)
        if isinstance(source, bpy.types.Object):
            return source
        if isinstance(reference, bpy.types.Object):
            return _source_object(reference)
        if isinstance(reference, bpy.types.Collection):
            return None
        name = getattr(reference, "name", "")
        if isinstance(name, str) and name:
            candidate = bpy.data.objects.get(name)
            if (
                isinstance(candidate, bpy.types.Object)
                and not candidate.get(HELPER_OWNER_PROP)
                and not candidate.get(PROTOTYPE_PROP)
            ):
                return _source_object(candidate)
        if not hasattr(reference, "instance_references"):
            return None
        if self._reference_has_components(reference):
            return None
        try:
            refs = list(reference.instance_references())
        except (AttributeError, ReferenceError, RuntimeError):
            return None
        if len(refs) != 1:
            return None
        return self.reference_object(refs[0], depth + 1)

    # ---------------------------------------------------------- collections

    def _add_collection(self, coll):
        if not isinstance(coll, bpy.types.Collection):
            return
        original = getattr(coll, "original", None)
        if isinstance(original, bpy.types.Collection):
            coll = original
        self._collection_objs.setdefault(coll.as_pointer(), coll)
        for child in coll.children:
            self._add_collection(child)

    def _add_object_collections(self, obj):
        users = getattr(obj, "users_collection", None) or ()
        for coll in users:
            self._add_collection(coll)

    def _add_collection_ancestors(self):
        # Blender exposes children, not parents; one scan finds every parent in
        # the data. Scene master collections are not part of the DAG.
        by_child = {}
        for coll in bpy.data.collections:
            for child in coll.children:
                by_child.setdefault(child.as_pointer(), []).append(coll)
        changed = True
        while changed:
            changed = False
            for pointer, coll in list(self._collection_objs.items()):
                for parent in by_child.get(pointer, ()):
                    if parent.as_pointer() not in self._collection_objs:
                        self._collection_objs[parent.as_pointer()] = parent
                        changed = True

    # ------------------------------------------------------------- materials

    def _material_index(self, material):
        if material is None:
            return None
        key = (material.as_pointer(), native_id("MATERIAL", material))
        index = self._material_by_key.get(key)
        if index is None:
            index = len(self.materials)
            self.materials.append(material_record(material, notes=self._collecting_notes))
            self._material_by_key[key] = index
        return index

    def _slots_for(self, obj):
        slots = []
        for material in _object_materials(obj):
            slots.append(self._material_index(material))
        return slots

    # --------------------------------------------------------------- objects

    def _identity_key(self, obj):
        ids, _name, _materialized, _origin = record_identity(obj)
        if ids:
            return ("ids", tuple(sorted(ids.items())))
        original = getattr(obj, "original", None) or obj
        return ("obj", original.as_pointer())

    def _register_object(self, obj, definition=None, part=None, kind=None,
                         synthetic_key=None, name=""):
        original = getattr(obj, "original", None) or obj if obj is not None else None
        if original is not None:
            ids, display, materialized, origin = record_identity(original)
            key = self._identity_key(original)
            slots = self._slots_for(original)
            self._add_object_collections(original)
            memberships = [
                coll.as_pointer()
                for coll in (getattr(original, "users_collection", None) or ())
            ]
        else:
            ids, display, materialized, origin = {}, name, "", None
            key = ("synthetic", synthetic_key if synthetic_key is not None else id(obj))
            slots = []
            memberships = []
        index = self._record_by_key.get(key)
        if index is None:
            if kind is None:
                if original is not None and getattr(original, "type", "") == "EMPTY":
                    kind = "instance"
                else:
                    kind = "geometry"
            record = {
                "ids": dict(ids),
                "name": display,
                "materialized_as": materialized,
                "collections": [],
                "primary_path": [],
                "kind": kind,
                "slots": list(slots),
            }
            if origin is not None:
                record["origin"] = dict(origin)
            if kind == "geometry":
                record["geometry"] = "base"
            index = len(self.objects)
            self.objects.append(record)
            self._record_by_key[key] = index
            self._object_collections[index] = memberships
        record = self.objects[index]
        if slots and not record.get("slots"):
            record["slots"] = list(slots)
        if definition is not None:
            if record.get("kind") == "instance":
                record["instance"] = {"definition": int(definition)}
            else:
                record["kind"] = "geometry"
                record["geometry"] = {
                    "definition": int(definition),
                    "part": int(part) if part is not None else 0,
                }
        return index

    def record_reference(self, reference, definition=None, part=None,
                         nested=False):
        """Create or find the object record for one instance reference.

        Returns the object-table index, ``_NO_OBJECT`` for a bare Collection,
        or None when metadata is not tracking this reference.
        """
        source = self.source_for(reference)
        if isinstance(reference, bpy.types.Collection) and source is None:
            self._add_collection(reference)
            return _NO_OBJECT
        if source is None and not isinstance(reference, bpy.types.Collection):
            source = self.reference_object(reference)
        if source is not None:
            original = getattr(source, "original", None) or source
            kind = None
            if isinstance(original, bpy.types.Object) and original.type == "EMPTY":
                if getattr(original, "instance_type", "NONE") == "COLLECTION":
                    kind = "instance"
                elif definition is not None and original.type == "EMPTY":
                    kind = "instance"
            if kind == "instance":
                return self._register_object(
                    original, definition=definition, kind="instance"
                )
            return self._register_object(
                original, definition=definition, part=part, kind="geometry"
            )
        # Node-generated GeometrySet: no native identity; its stage-local key
        # is derived later from the primary path and display name.
        kind = (
            "geometry"
            if self._reference_has_components(reference) or definition is None
            else "instance"
        )
        return self._register_object(
            None, definition=definition, part=part, kind=kind,
            synthetic_key=id(reference),
        )

    # ------------------------------------------------------ material sections

    def mesh_material_indices(self, mesh, sections, prefix="", definition=None,
                              part=None, as_subd=False):
        """Append per-face material slot indices when any face uses slot > 0."""
        if mesh is None:
            return
        try:
            faces = len(mesh.polygons)
        except (AttributeError, ReferenceError):
            return
        if not faces:
            return
        indices = np.empty(faces, dtype=np.int32)
        attr = mesh.attributes.get("material_index")
        try:
            if (
                attr is not None
                and attr.domain == "FACE"
                and attr.data_type == "INT"
                and len(attr.data) == faces
            ):
                attr.data.foreach_get("value", indices)
            else:
                mesh.polygons.foreach_get("material_index", indices)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        if not np.any(indices):
            return
        name = "%smat.%d.indices" % (prefix, self._mesh_section_count)
        self._mesh_section_count += 1
        sections.append((name, "u32", indices.astype(np.uint32, copy=False)))
        descriptor = {
            "group": "subd" if as_subd else "mesh",
            "domain": "FACE",
            "count": int(faces),
            "section": name,
        }
        if definition is not None:
            descriptor["definition"] = int(definition)
        if part is not None:
            descriptor["part"] = int(part)
        self.material_indices.append(descriptor)

    def mesh_materials(self, mesh):
        if mesh is None:
            return []
        slots = []
        for material in getattr(mesh, "materials", ()) or ():
            slots.append(self._material_index(material))
        return slots

    # ------------------------------------------------------------- finalize

    def finalize(self):
        """Build the ordered collection table and return the metadata dict."""
        self._add_collection_ancestors()
        all_collections = list(bpy.data.collections)
        traversal = {coll.as_pointer(): index for index, coll in enumerate(all_collections)}
        ordered = [
            coll for coll in all_collections
            if coll.as_pointer() in self._collection_objs
        ]
        seen = {coll.as_pointer() for coll in ordered}
        for pointer, coll in self._collection_objs.items():
            if pointer not in seen:
                ordered.append(coll)
                seen.add(pointer)
        ordered.sort(
            key=lambda coll: (
                0,
                traversal.get(coll.as_pointer(), 0),
            ) if coll.as_pointer() in traversal else (
                1,
                native_id("COLLECTION", coll),
            )
        )
        by_pointer = {}
        self.collections = []
        for index, coll in enumerate(ordered):
            by_pointer[coll.as_pointer()] = index
            self.collections.append({
                "ids": {"blender": native_id("COLLECTION", coll)},
                "name": coll.name,
                "parents": [],
                "children": [],
                "objects": [],
            })
        for index, coll in enumerate(ordered):
            record = self.collections[index]
            for child in coll.children:
                child_index = by_pointer.get(child.as_pointer())
                if child_index is not None and child_index not in record["children"]:
                    record["children"].append(child_index)
        for index, coll in enumerate(ordered):
            for parent in bpy.data.collections:
                parent_index = by_pointer.get(parent.as_pointer())
                if parent_index is None:
                    continue
                if any(child.as_pointer() == coll.as_pointer()
                       for child in parent.children):
                    if parent_index not in self.collections[index]["parents"]:
                        self.collections[index]["parents"].append(parent_index)
        for index, record in enumerate(self.objects):
            memberships = []
            for pointer in self._object_collections.get(index, ()):
                coll_index = by_pointer.get(pointer)
                if coll_index is not None and coll_index not in memberships:
                    memberships.append(coll_index)
            record["collections"] = memberships
        for obj_index, record in enumerate(self.objects):
            for coll_index in record["collections"]:
                objects = self.collections[coll_index]["objects"]
                if obj_index not in objects:
                    objects.append(obj_index)
        for obj_index, record in enumerate(self.objects):
            record["primary_path"] = core_objects.derive_primary_path(
                obj_index, self.objects, self.collections
            )
        result = {
            "objects": self.objects,
            "collections": self.collections,
            "materials": self.materials,
        }
        if self.material_indices:
            result["material_indices"] = self.material_indices
        return result


def metadata_header(metadata):
    """The header table fields for a finalized metadata dict, or {}."""
    if not metadata:
        return {}
    header = {
        "objects": metadata.get("objects") or [],
        "collections": metadata.get("collections") or [],
        "materials": metadata.get("materials") or [],
    }
    if metadata.get("material_indices"):
        header["material_indices"] = metadata["material_indices"]
    return header


NO_OBJECT = _NO_OBJECT
