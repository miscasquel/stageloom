"""Snapshot and rollback for one response apply (issue #14).

The response plan validates and prepares everything that can go wrong before
this module is touched.  The apply commit still writes live Blender datablocks
one group at a time, and a writer (including a late failure injected into a
writer) can raise after an earlier group has already changed the scene.  This
module captures the stage-owned Blender state an apply may mutate just before
the commit starts, using datablock copies (copy-on-write for meshes in current
Blender, tiny metadata copies otherwise), and restores it on failure:

* base mesh/curve/point helpers, every definition collection and helper, and
  every row cloud are backed up by datablock copies; a same-topology mesh
  write on the hot path snapshots only its mutable channels instead;
* removed definitions and clouds are recreated from their snapshots, including
  collection names, links, custom properties and helper object links;
* newly created helpers, collections, clouds and a newly created node group
  are removed;
* the stage node group is restored in place from a snapshot copy.

A successful commit simply discards the backups.  This is deliberately scoped
to the apply path: it is a snapshot/restore pair, not a general transaction
framework for everything the add-on mutates.
"""

import bpy
import numpy as np

from .. import helpers, nodes, object_meta
from ..geometry_io import attributes as geometry_attributes


def _data_kind(data):
    if isinstance(data, bpy.types.Mesh):
        return "mesh"
    if isinstance(data, bpy.types.Curve):
        return "curve"
    if isinstance(data, bpy.types.PointCloud):
        return "pointcloud"
    return None


def _remove_data_raw(data):
    try:
        if isinstance(data, bpy.types.Mesh):
            bpy.data.meshes.remove(data)
        elif isinstance(data, bpy.types.Curve):
            bpy.data.curves.remove(data)
        elif isinstance(data, bpy.types.PointCloud):
            bpy.data.pointclouds.remove(data)
    except (ReferenceError, RuntimeError):
        pass


def _remove_object_raw(obj):
    """Remove an owned object and its data without calling any helpers API.

    Rollback must not route through helpers.remove_definition or other
    functions a fault-injection test may have patched to raise.
    """
    try:
        data = obj.data
    except (ReferenceError, RuntimeError):
        return
    try:
        bpy.data.objects.remove(obj, do_unlink=True)
    except (ReferenceError, RuntimeError):
        return
    if data is not None:
        try:
            if data.users == 0:
                _remove_data_raw(data)
        except (ReferenceError, RuntimeError):
            pass


def _remove_collection_raw(coll):
    try:
        objects = list(coll.objects)
    except (ReferenceError, RuntimeError):
        return
    for obj in objects:
        _remove_object_raw(obj)
    try:
        bpy.data.collections.remove(coll)
    except (ReferenceError, RuntimeError):
        pass


def _collection_scenes(coll):
    """Names of the scenes whose root collection directly links ``coll``."""
    names = []
    for scene in bpy.data.scenes:
        try:
            if scene.collection.children.get(coll.name) is not None:
                names.append(scene.name)
        except (AttributeError, ReferenceError, RuntimeError):
            continue
    return names


def _collection_props(coll):
    try:
        return dict(coll.items())
    except (AttributeError, ReferenceError, RuntimeError):
        return {}


def _object_props(obj):
    try:
        return dict(obj.items())
    except (AttributeError, ReferenceError, RuntimeError):
        return {}


def _capture_named_attribute(collection, name):
    try:
        attr = collection.get(name)
    except (AttributeError, ReferenceError, RuntimeError):
        return None
    if attr is None:
        return None
    values = geometry_attributes.raw_attribute_values(attr)
    if values is None:
        return None
    return {
        "domain": attr.domain,
        "data_type": attr.data_type,
        "values": values,
    }


def _capture_generic_attributes(owner):
    records = []
    try:
        attrs = list(owner.attributes)
    except (AttributeError, ReferenceError, RuntimeError):
        return records
    for attr in attrs:
        name = attr.name
        if not geometry_attributes.is_stage_attribute(name):
            continue
        record = _capture_named_attribute(owner.attributes, name)
        if record is None:
            continue
        record["name"] = name
        records.append(record)
    return records


def _capture_mesh_channels(mesh, include_material_index=False):
    """Channel snapshot of a fast-path mesh write (topology is unchanged).

    The position attribute's bulk ``foreach_get``/``foreach_set`` path is two
    orders of magnitude faster than ``mesh.vertices`` (probed in Blender 5.3),
    so a same-topology apply can keep an exact rollback snapshot without a
    copy-on-write mesh copy or the write-time COW detach it would force.
    """
    positions_attr = mesh.attributes.get("position")
    positions = None
    if (
        positions_attr is not None
        and positions_attr.domain == "POINT"
        and positions_attr.data_type == "FLOAT_VECTOR"
    ):
        positions = geometry_attributes.raw_attribute_values(positions_attr)
    if positions is None:
        positions = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", positions)
    color = _capture_named_attribute(
        mesh.color_attributes, geometry_attributes.COLOR_ATTRIBUTE
    )
    active_name = None
    try:
        color_attrs = mesh.color_attributes
        if hasattr(color_attrs, "active_color"):
            active = color_attrs.active_color
        else:
            active = getattr(color_attrs, "active", None)
        active_name = active.name if active is not None else None
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    crease = _capture_named_attribute(
        mesh.attributes, geometry_attributes.CREASE_ATTRIBUTE
    )
    material_index = None
    material_index_present = (
        include_material_index and mesh.attributes.get("material_index") is not None
    )
    if material_index_present:
        try:
            if len(mesh.polygons):
                material_index = np.empty(len(mesh.polygons), dtype=np.int32)
                mesh.polygons.foreach_get("material_index", material_index)
            else:
                material_index = np.empty(0, dtype=np.int32)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            material_index = None
    snapshot = {
        "positions": positions,
        "color": color,
        "color_active": active_name,
        "crease": crease,
        "generic": _capture_generic_attributes(mesh),
    }
    if include_material_index:
        snapshot["material_index"] = material_index
        snapshot["material_index_present"] = material_index_present
    return snapshot


def _restore_named_attribute(collection, name, record):
    try:
        current = collection.get(name)
    except (AttributeError, ReferenceError, RuntimeError):
        current = None
    if record is None:
        if current is not None:
            try:
                collection.remove(current)
            except (AttributeError, ReferenceError, RuntimeError):
                pass
        return None
    if current is not None and (
        current.domain != record["domain"]
        or current.data_type != record["data_type"]
    ):
        try:
            collection.remove(current)
        except (AttributeError, ReferenceError, RuntimeError):
            pass
        current = None
    if current is None:
        try:
            current = collection.new(
                name, record["data_type"], record["domain"]
            )
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return None
    geometry_attributes.write_raw_attribute_values(current, record["values"])
    return current


def _restore_mesh_channels(mesh, snapshot):
    positions = snapshot["positions"]
    try:
        same_vertices = len(mesh.vertices) * 3 == len(positions)
    except (ReferenceError, RuntimeError):
        return
    if same_vertices:
        position_attr = mesh.attributes.get("position")
        if (
            position_attr is not None
            and position_attr.domain == "POINT"
            and position_attr.data_type == "FLOAT_VECTOR"
        ):
            geometry_attributes.write_raw_attribute_values(position_attr, positions)
        else:
            try:
                mesh.vertices.foreach_set("co", positions)
            except (ReferenceError, RuntimeError, TypeError, ValueError):
                pass
    # Native colour channel.
    color_attrs = mesh.color_attributes
    _restore_named_attribute(
        color_attrs, geometry_attributes.COLOR_ATTRIBUTE, snapshot["color"]
    )
    active_name = snapshot.get("color_active")
    if active_name is not None:
        try:
            target = color_attrs.get(active_name)
            if target is not None:
                if hasattr(color_attrs, "active_color"):
                    color_attrs.active_color = target
                elif hasattr(color_attrs, "active"):
                    try:
                        color_attrs.active = target
                    except (AttributeError, TypeError, RuntimeError):
                        pass
        except (AttributeError, ReferenceError, RuntimeError):
            pass
    # Crease channel.
    _restore_named_attribute(
        mesh.attributes, geometry_attributes.CREASE_ATTRIBUTE,
        snapshot["crease"],
    )
    # Generic stage attributes: remove ones created by the failed apply, then
    # restore the captured set (values, domains and types).
    keep = {record["name"] for record in snapshot["generic"]}
    try:
        current_attrs = list(mesh.attributes)
    except (AttributeError, ReferenceError, RuntimeError):
        current_attrs = []
    for attr in current_attrs:
        if (geometry_attributes.is_stage_attribute(attr.name)
                and attr.name not in keep):
            try:
                mesh.attributes.remove(attr)
            except (RuntimeError, ReferenceError):
                pass
    for record in snapshot["generic"]:
        _restore_named_attribute(
            mesh.attributes, record["name"], record
        )
    if "material_index_present" in snapshot:
        material_index = snapshot.get("material_index")
        if snapshot.get("material_index_present"):
            if material_index is not None:
                try:
                    if len(mesh.polygons) == len(material_index):
                        mesh.polygons.foreach_set(
                            "material_index",
                            np.asarray(material_index, dtype=np.int32),
                        )
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pass
        else:
            current = mesh.attributes.get("material_index")
            if current is not None:
                try:
                    mesh.attributes.remove(current)
                except (AttributeError, RuntimeError):
                    pass
    try:
        mesh.update()
    except (ReferenceError, RuntimeError):
        pass


class ApplySnapshot:
    """Captured visible state of one stage, restorable after a failed apply."""

    def __init__(self, stack_obj, stage):
        self.stack_obj = stack_obj
        self.stage = stage
        self._data = {}  # (kind, pointer) -> (kind, original_name, backup)
        self._base = {}  # kind -> object record
        self._definitions = {}  # index -> collection record
        self._clouds = []  # object records
        self._cloud_names = set()
        self._helper_coll = None
        self._helper_coll_existed = False
        self._stage_scene_existed = False
        self._group = None
        self._origin_group = None
        self._group_modifiers = []
        self._group_objects = {}
        self._captured = False
        self._used_backups = set()
        self._metadata_enabled = False

    # ---------------------------------------------------------------- capture

    def capture(self, data_targets=None, metadata=False):
        """Record the stage state before the commit phase starts mutating it.

        ``data_targets`` maps object names to ``"full"`` (a datablock backup)
        or ``"mesh_channels"`` (a same-topology mesh channel snapshot). Missing
        entries still keep their object shell, links and flags, but skip any
        data copy so an unchanged empty helper costs nothing on the hot path.
        """
        if metadata:
            self._metadata_enabled = True
            self._capture_material_index = True
        try:
            self._helper_coll_existed = (
                bpy.data.collections.get(helpers.COLLECTION_NAME) is not None
            )
            self._stage_scene_existed = (
                bpy.data.scenes.get(helpers.SCENE_NAME) is not None
            )
            coll = bpy.data.collections.get(helpers.COLLECTION_NAME)
            if coll is not None:
                self._helper_coll = self._capture_collection_shell(coll)

            def data_mode(obj):
                if data_targets is None:
                    return "full"
                return data_targets.get(obj.name)

            for kind in helpers.KINDS:
                helper = helpers.helper_for(self.stack_obj, self.stage.key, kind)
                if helper is not None:
                    self._base[kind] = self._capture_object(
                        helper, mode=data_mode(helper)
                    )

            for index, definition_coll in sorted(
                helpers.definition_collections(
                    self.stack_obj, self.stage.key
                ).items()
            ):
                record = self._capture_collection_shell(definition_coll)
                record["index"] = index
                record["objects"] = [
                    self._capture_object(obj, mode=data_mode(obj))
                    for obj in list(definition_coll.objects)
                ]
                self._definitions[index] = record

            seen_clouds = set()
            for cloud in list(
                helpers.instance_clouds(self.stack_obj, self.stage.key).values()
            ) + list(
                helpers.nested_clouds(self.stack_obj, self.stage.key).values()
            ):
                if cloud is None:
                    continue
                pointer = cloud.as_pointer()
                if pointer in seen_clouds:
                    continue
                seen_clouds.add(pointer)
                record = self._capture_object(cloud, mode=data_mode(cloud))
                self._clouds.append(record)
                self._cloud_names.add(record["name"])

            name = nodes.group_name(self.stage.key)
            group = bpy.data.node_groups.get(name)
            if group is not None:
                self._origin_group = {
                    "name": group.name,
                    "pointer": group.as_pointer(),
                }
                self._group_objects = nodes.object_references(group)
                self._group_modifiers = [
                    modifier.name
                    for modifier in self.stack_obj.modifiers
                    if getattr(modifier, "node_group", None) == group
                ]
            if metadata:
                self._capture_metadata()
            self._captured = True
        except BaseException:
            self._cleanup_dangling()
            raise

    def _capture_metadata(self):
        """Snapshot the objects/1 helper tree, owned materials and data slots."""
        self._meta_prototypes = {}
        self._meta_collections = {}
        self._meta_materials = {}
        self._meta_data_materials = {}
        self._meta_helper_data_objects = []
        self._meta_helper_slots = {}
        for obj in object_meta.owned_prototypes(self.stack_obj, self.stage.key):
            data = getattr(obj, "data", None)
            slots = []
            try:
                for slot in obj.material_slots:
                    slots.append((
                        slot.link,
                        slot.material.name if slot.material is not None else None,
                    ))
            except (AttributeError, ReferenceError):
                slots = []
            self._meta_prototypes[obj.as_pointer()] = {
                "name": obj.name,
                "pointer": obj.as_pointer(),
                "type": obj.type,
                "data_name": getattr(data, "name", None) if data is not None else None,
                "collections": [coll.name for coll in obj.users_collection],
                "props": _object_props(obj),
                "hide_viewport": bool(obj.hide_viewport),
                "hide_render": bool(obj.hide_render),
                "display_type": getattr(obj, "display_type", "WIRE"),
                "material_slots": slots,
            }
        for coll in object_meta.owned_stage_collections(
            self.stack_obj, self.stage.key
        ):
            parents = [
                parent.name for parent in bpy.data.collections
                if coll.name in parent.children
            ]
            scenes = [
                scene.name for scene in bpy.data.scenes
                if scene.collection.children.get(coll.name) is not None
            ]
            self._meta_collections[coll.as_pointer()] = {
                "name": coll.name,
                "pointer": coll.as_pointer(),
                "props": _collection_props(coll),
                "parents": parents,
                "scenes": scenes,
                "hide_viewport": bool(coll.hide_viewport),
                "hide_render": bool(coll.hide_render),
            }
        for mat in object_meta.owned_materials(self.stack_obj, self.stage.key):
            self._meta_materials[mat.as_pointer()] = {
                "name": mat.name,
                "pointer": mat.as_pointer(),
                "props": dict(mat.items()),
                "state": object_meta.material_state(mat),
            }
        # Slot placeholders live on the helper data; capture the material list
        # of every helper/prototype data block this stage can touch.
        seen = set()
        candidates = []
        for kind in helpers.KINDS:
            helper = helpers.helper_for(self.stack_obj, self.stage.key, kind)
            if helper is not None:
                candidates.append(helper)
        for coll in helpers.definition_collections(self.stack_obj, self.stage.key).values():
            candidates.extend(list(coll.objects))
        candidates.extend([
            bpy.data.objects.get(record["name"])
            for record in self._meta_prototypes.values()
        ])
        seen_objs = set()
        for obj in candidates:
            if obj is None:
                continue
            if obj.as_pointer() in seen_objs:
                continue
            seen_objs.add(obj.as_pointer())
            try:
                helper_slots = [
                    (slot.link, slot.material.name if slot.material is not None else None)
                    for slot in obj.material_slots
                ]
            except (AttributeError, ReferenceError):
                helper_slots = []
            self._meta_helper_slots[obj.as_pointer()] = {
                "name": obj.name,
                "slots": helper_slots,
            }
            data = getattr(obj, "data", None)
            if data is None or not hasattr(data, "materials"):
                continue
            pointer = data.as_pointer()
            if pointer in seen:
                continue
            seen.add(pointer)
            self._meta_data_materials[pointer] = {
                "name": data.name,
                "kind": _data_kind(data),
                "materials": [
                    mat.name if mat is not None else None
                    for mat in data.materials
                ],
            }
            self._meta_helper_data_objects.append(obj.name)

    def prepare_group_rebuild(self, group):
        """Snapshot ``group`` when ``nodes.ensure_group`` is about to rebuild it.

        Adopted by the builder only after its signature/object match check has
        already failed, so an unchanged hot-path group pays no copy at all and
        a rebuild keeps exactly one backup (the builder does not copy again).
        """
        if self._group is None:
            self._group = {
                "name": group.name,
                "pointer": group.as_pointer(),
                "backup": nodes.snapshot_group(group),
            }
        return self._group["backup"], self._group_objects

    def _capture_collection_shell(self, coll):
        return {
            "name": coll.name,
            "pointer": coll.as_pointer(),
            "props": _collection_props(coll),
            "scenes": _collection_scenes(coll),
            "hide_viewport": bool(coll.hide_viewport),
            "hide_render": bool(coll.hide_render),
        }

    def _capture_object(self, obj, mode="full"):
        data = getattr(obj, "data", None)
        data_key = None
        data_channels = None
        if data is not None and _data_kind(data) is not None:
            if mode == "mesh_channels":
                if isinstance(data, bpy.types.Mesh):
                    if self._metadata_enabled:
                        data_channels = _capture_mesh_channels(
                            data, include_material_index=True
                        )
                    else:
                        data_channels = _capture_mesh_channels(data)
            elif mode == "full":
                data_key = self._backup_data(data)
        record = {
            "name": obj.name,
            "pointer": obj.as_pointer(),
            "type": obj.type,
            "data_key": data_key,
            "data_channels": data_channels,
            "data_name": getattr(data, "name", None) if data is not None else None,
            "collections": [coll.name for coll in obj.users_collection],
            "hide_viewport": bool(obj.hide_viewport),
            "hide_render": bool(obj.hide_render),
            "display_type": obj.display_type,
            "props": _object_props(obj),
        }
        if obj.type == "EMPTY":
            record["empty_display_type"] = getattr(
                obj, "empty_display_type", "PLAIN_AXES"
            )
            record["empty_display_size"] = float(
                getattr(obj, "empty_display_size", 1.0)
            )
        return record

    def _backup_data(self, data):
        kind = _data_kind(data)
        key = (kind, data.as_pointer())
        if key not in self._data:
            backup = data.copy()
            self._data[key] = (kind, data.name, backup)
        return key

    # ---------------------------------------------------------------- commit

    def commit(self):
        """Discard every backup after every group committed successfully."""
        if not self._captured:
            return
        for _kind, _name, backup in list(self._data.values()):
            _remove_data_raw(backup)
        self._data.clear()
        if self._group is not None:
            nodes.discard_group_snapshot(self._group["backup"])
            self._group = None
        if self._metadata_enabled:
            self._meta_prototypes = None
            self._meta_collections = None
            self._meta_materials = None
            self._meta_data_materials = None
            self._meta_helper_data_objects = None
            self._meta_helper_slots = None
            self._metadata_enabled = False
        self._captured = False

    # --------------------------------------------------------------- rollback

    def rollback(self):
        """Restore the exact pre-apply stage state."""
        if not self._captured:
            return
        self._used_backups = set()
        if self._metadata_enabled:
            self._rollback_remove_new_metadata()
        self._remove_new_definition_collections()
        self._remove_extra_objects()
        self._restore_containers()
        self._restore_definition_collections()
        self._restore_loose_objects()
        self._restore_definition_objects()
        if self._metadata_enabled:
            self._rollback_restore_materials()
            self._rollback_restore_data_materials()
            self._rollback_restore_collections()
            self._rollback_restore_prototypes()
        self._restore_group()
        self._cleanup_created_containers()
        self._cleanup_dangling()
        if self._metadata_enabled:
            self._metadata_enabled = False
            self._meta_prototypes = None
            self._meta_collections = None
            self._meta_materials = None
            self._meta_data_materials = None
            self._meta_helper_data_objects = None
            self._meta_helper_slots = None
        self._captured = False
        for record in list(self._base.values()):
            obj = bpy.data.objects.get(record["name"])
            if obj is not None:
                try:
                    obj.update_tag()
                except (ReferenceError, RuntimeError):
                    pass
        for record in self._definitions.values():
            for obj_record in record["objects"]:
                obj = bpy.data.objects.get(obj_record["name"])
                if obj is not None:
                    try:
                        obj.update_tag()
                    except (ReferenceError, RuntimeError):
                        pass

    def _rollback_remove_new_metadata(self):
        for obj in list(object_meta.owned_prototypes(self.stack_obj, self.stage.key)):
            if obj.as_pointer() not in self._meta_prototypes:
                object_meta._remove_object_raw(obj)
        for coll in list(object_meta.owned_stage_collections(
            self.stack_obj, self.stage.key
        )):
            if coll.as_pointer() in self._meta_collections:
                continue
            try:
                bpy.data.collections.remove(coll)
            except (ReferenceError, RuntimeError):
                pass
        for mat in list(object_meta.owned_materials(self.stack_obj, self.stage.key)):
            if mat.as_pointer() in self._meta_materials:
                continue
            try:
                bpy.data.materials.remove(mat, do_unlink=True)
            except (TypeError, ReferenceError, RuntimeError):
                try:
                    if getattr(mat, "users", 0) == 0:
                        bpy.data.materials.remove(mat)
                except (ReferenceError, RuntimeError):
                    pass

    @staticmethod
    def _find_by_pointer(collection, pointer):
        for item in collection:
            try:
                if item.as_pointer() == pointer:
                    return item
            except (ReferenceError, RuntimeError):
                continue
        return None

    def _rollback_restore_materials(self):
        mapping = {}
        for record in self._meta_materials.values():
            name = record["name"]
            mat = self._find_by_pointer(bpy.data.materials, record["pointer"])
            if mat is None:
                mat = bpy.data.materials.get(name)
            if mat is not None and mat.as_pointer() != record["pointer"]:
                mat = None
            if mat is None:
                mat = bpy.data.materials.new(name)
            try:
                mat.name = name
            except (TypeError, RuntimeError):
                pass
            for key in list(mat.keys()):
                try:
                    del mat[key]
                except (KeyError, RuntimeError, TypeError):
                    pass
            for key, value in record["props"].items():
                try:
                    mat[key] = value
                except (RuntimeError, TypeError, ValueError):
                    pass
            object_meta.apply_material_state(mat, record["state"])
            mapping[record["pointer"]] = mat
        return mapping

    def _rollback_restore_data_materials(self):
        for record in self._meta_data_materials.values():
            kind = record.get("kind")
            collection = {
                "mesh": bpy.data.meshes,
                "curve": bpy.data.curves,
                "pointcloud": bpy.data.pointclouds,
            }.get(kind)
            if collection is None:
                continue
            data = collection.get(record["name"])
            if data is None or not hasattr(data, "materials"):
                continue
            try:
                data.materials.clear()
                for name in record["materials"]:
                    data.materials.append(
                        bpy.data.materials.get(name) if name else None
                    )
            except (AttributeError, RuntimeError):
                continue

    def _rollback_restore_collections(self):
        for record in self._meta_collections.values():
            name = record["name"]
            coll = self._find_by_pointer(bpy.data.collections, record["pointer"])
            if coll is None:
                existing = bpy.data.collections.get(name)
                if existing is not None and existing.as_pointer() not in self._meta_collections:
                    try:
                        bpy.data.collections.remove(existing)
                    except (ReferenceError, RuntimeError):
                        pass
                coll = bpy.data.collections.new(name)
            try:
                coll.name = name
            except (TypeError, RuntimeError):
                pass
            for key in list(coll.keys()):
                try:
                    del coll[key]
                except (KeyError, RuntimeError, TypeError):
                    pass
            for key, value in record["props"].items():
                try:
                    coll[key] = value
                except (RuntimeError, TypeError, ValueError):
                    pass
            try:
                coll.hide_viewport = bool(record["hide_viewport"])
                coll.hide_render = bool(record["hide_render"])
            except (AttributeError, ReferenceError, RuntimeError):
                pass
            desired_parents = set(record["parents"])
            for parent in bpy.data.collections:
                try:
                    if coll.name in parent.children and parent.name not in desired_parents:
                        parent.children.unlink(coll)
                except (AttributeError, ReferenceError, RuntimeError):
                    continue
            for parent_name in desired_parents:
                parent = bpy.data.collections.get(parent_name)
                if parent is not None:
                    try:
                        if coll.name not in parent.children:
                            parent.children.link(coll)
                    except (AttributeError, ReferenceError, RuntimeError):
                        pass
            desired_scenes = set(record["scenes"])
            for scene in bpy.data.scenes:
                try:
                    linked = scene.collection.children.get(coll.name) is not None
                    want = scene.name in desired_scenes
                    if want and not linked:
                        scene.collection.children.link(coll)
                    elif linked and not want:
                        scene.collection.children.unlink(coll)
                except (AttributeError, ReferenceError, RuntimeError):
                    continue

    def _restore_data_by_name(self, name, obj_type):
        if not name:
            return None
        if obj_type == "MESH":
            return bpy.data.meshes.get(name)
        if obj_type == "CURVE":
            return bpy.data.curves.get(name)
        if obj_type == "POINTCLOUD":
            return bpy.data.pointclouds.get(name)
        return None

    def _restore_slot_list(self, obj, slots):
        try:
            obj_slots = obj.material_slots
        except (AttributeError, ReferenceError):
            return
        for index, (link, material_name) in enumerate(slots):
            if index >= len(obj_slots):
                break
            slot = obj_slots[index]
            try:
                slot.link = link
            except (AttributeError, TypeError, RuntimeError):
                pass
            try:
                slot.material = (
                    bpy.data.materials.get(material_name)
                    if material_name else None
                )
            except (AttributeError, TypeError, RuntimeError):
                pass

    def _rollback_restore_prototypes(self):
        for record in self._meta_prototypes.values():
            name = record["name"]
            obj = self._find_by_pointer(bpy.data.objects, record["pointer"])
            if obj is None:
                existing = bpy.data.objects.get(name)
                if existing is not None and existing.as_pointer() not in self._meta_prototypes:
                    try:
                        bpy.data.objects.remove(existing, do_unlink=True)
                    except (ReferenceError, RuntimeError):
                        pass
                data = self._restore_data_by_name(record["data_name"], record["type"])
                obj = bpy.data.objects.new(name, data)
            try:
                obj.name = name
            except (TypeError, RuntimeError):
                pass
            if record["type"] != "EMPTY":
                data = self._restore_data_by_name(record["data_name"], record["type"])
                if data is not None and obj.data != data:
                    try:
                        obj.data = data
                    except (AttributeError, TypeError, RuntimeError):
                        pass
            for key in list(obj.keys()):
                try:
                    del obj[key]
                except (KeyError, RuntimeError, TypeError):
                    pass
            for key, value in record["props"].items():
                try:
                    obj[key] = value
                except (RuntimeError, TypeError, ValueError):
                    pass
            for attr in ("hide_viewport", "hide_render"):
                try:
                    setattr(obj, attr, bool(record[attr]))
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
            try:
                obj.display_type = record["display_type"]
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass
            desired = set(record["collections"])
            for coll in list(obj.users_collection):
                if coll.name not in desired:
                    try:
                        coll.objects.unlink(obj)
                    except (ReferenceError, RuntimeError):
                        pass
            for coll_name in desired:
                coll = bpy.data.collections.get(coll_name)
                if coll is None:
                    continue
                try:
                    if obj.name not in coll.objects:
                        coll.objects.link(obj)
                except (ReferenceError, RuntimeError):
                    pass
            self._restore_slot_list(obj, record.get("material_slots") or [])
        for record in self._meta_helper_slots.values():
            obj = bpy.data.objects.get(record["name"])
            if obj is not None:
                self._restore_slot_list(obj, record.get("slots") or [])

    def _remove_new_definition_collections(self):
        current = helpers.definition_collections(
            self.stack_obj, self.stage.key
        )
        for index, coll in sorted(current.items()):
            record = self._definitions.get(index)
            if record is None or coll.as_pointer() != record["pointer"]:
                _remove_collection_raw(coll)

    def _cloud_prefixes(self):
        instance = helpers.instance_name(self.stack_obj, self.stage.key, 0)
        nested = helpers.nested_name(self.stack_obj, self.stage.key, 0)
        return instance[:-1], nested[:-1]

    def _is_cloud_name(self, name):
        for prefix in self._cloud_prefixes():
            if name.startswith(prefix):
                suffix = name[len(prefix):]
                if suffix.isdigit():
                    return True
        return False

    def _remove_extra_objects(self):
        # New base helpers.
        for kind in helpers.KINDS:
            if kind in self._base:
                continue
            helper = helpers.helper_for(self.stack_obj, self.stage.key, kind)
            if helper is not None:
                _remove_object_raw(helper)
        # New row clouds, and replacement clouds that took a snapshotted name.
        snapshot_pointers = {
            record["name"]: record["pointer"] for record in self._clouds
        }
        for obj in list(bpy.data.objects):
            if not self._is_cloud_name(obj.name):
                continue
            expected = snapshot_pointers.get(obj.name)
            if expected is None:
                _remove_object_raw(obj)
            elif obj.as_pointer() != expected:
                _remove_object_raw(obj)
        # New objects inside still-existing snapshot collections (for example
        # a part helper created by ensure_definition_parts before a later
        # writer failed).
        for record in self._definitions.values():
            coll = bpy.data.collections.get(record["name"])
            if coll is None or coll.as_pointer() != record["pointer"]:
                continue
            wanted = {obj["name"] for obj in record["objects"]}
            for obj in list(coll.objects):
                if obj.name not in wanted:
                    _remove_object_raw(obj)

    def _restore_containers(self):
        if self._helper_coll is not None:
            coll = self._ensure_collection(self._helper_coll)
            self._restore_collection_shell(coll, self._helper_coll)

    def _ensure_collection(self, record):
        name = record["name"]
        coll = bpy.data.collections.get(name)
        if coll is not None and coll.as_pointer() != record["pointer"]:
            _remove_collection_raw(coll)
            coll = None
        if coll is None:
            coll = bpy.data.collections.new(name)
        return coll

    def _restore_collection_shell(self, coll, record):
        self._restore_props(coll, record["props"])
        try:
            coll.hide_viewport = bool(record["hide_viewport"])
            coll.hide_render = bool(record["hide_render"])
        except (AttributeError, ReferenceError, RuntimeError):
            pass
        desired = set(record["scenes"])
        for scene in bpy.data.scenes:
            try:
                linked = scene.collection.children.get(coll.name) is not None
                want = scene.name in desired
                if want and not linked:
                    scene.collection.children.link(coll)
                elif linked and not want:
                    scene.collection.children.unlink(coll)
            except (AttributeError, ReferenceError, RuntimeError):
                continue

    def _restore_definition_collections(self):
        for index in sorted(self._definitions):
            record = self._definitions[index]
            coll = self._ensure_collection(record)
            self._restore_collection_shell(coll, record)

    def _restore_loose_objects(self):
        for record in self._base.values():
            self._restore_object(record)
        for record in self._clouds:
            self._restore_object(record)

    def _restore_definition_objects(self):
        for index in sorted(self._definitions):
            record = self._definitions[index]
            for obj_record in record["objects"]:
                self._restore_object(obj_record)

    def _backup_for(self, data_key):
        return self._data[data_key]

    def _restore_object(self, record):
        name = record["name"]
        obj = bpy.data.objects.get(name)
        if obj is not None and obj.as_pointer() != record["pointer"]:
            _remove_object_raw(obj)
            obj = None
        data_key = record["data_key"]
        data_channels = record.get("data_channels")
        if obj is None:
            if data_channels is not None:
                mesh = bpy.data.meshes.new(
                    record.get("data_name") or name
                )
                obj = bpy.data.objects.new(name, mesh)
            elif data_key is None:
                obj = bpy.data.objects.new(name, None)
            else:
                kind, original_name, backup = self._backup_for(data_key)
                obj = bpy.data.objects.new(name, backup)
                self._used_backups.add(data_key)
                self._name_backup(backup, original_name, kind)
        else:
            if data_channels is not None:
                if not isinstance(obj.data, bpy.types.Mesh):
                    mesh = bpy.data.meshes.new(
                        record.get("data_name") or name
                    )
                    obj.data = mesh
            elif data_key is not None:
                obj = self._restore_object_data(obj, data_key)
            elif obj.data is not None:
                # A snapshot object without data stays without data only if
                # Blender allows it (EMPTY); helper objects always have data.
                pass
        if data_channels is not None and isinstance(obj.data, bpy.types.Mesh):
            _restore_mesh_channels(obj.data, data_channels)
        if obj is None:
            return
        self._restore_props(obj, record["props"])
        for attr in ("hide_viewport", "hide_render"):
            try:
                setattr(obj, attr, bool(record[attr]))
            except (AttributeError, ReferenceError, RuntimeError):
                pass
        try:
            obj.display_type = record["display_type"]
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass
        if record["type"] == "EMPTY":
            try:
                obj.empty_display_type = record["empty_display_type"]
                obj.empty_display_size = record["empty_display_size"]
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass
        desired = set(record["collections"])
        for coll in list(obj.users_collection):
            if coll.name not in desired:
                try:
                    coll.objects.unlink(obj)
                except (ReferenceError, RuntimeError):
                    pass
        for coll_name in desired:
            coll = bpy.data.collections.get(coll_name)
            if coll is None:
                continue
            try:
                if obj.name not in coll.objects:
                    coll.objects.link(obj)
            except (ReferenceError, RuntimeError):
                pass
        try:
            obj.update_tag()
        except (ReferenceError, RuntimeError):
            pass

    def _restore_object_data(self, obj, data_key):
        kind, original_name, backup = self._backup_for(data_key)
        self._used_backups.add(data_key)
        try:
            current = obj.data
        except (ReferenceError, RuntimeError):
            current = None
        if current == backup:
            self._name_backup(backup, original_name, kind)
            return obj
        if current is not None:
            try:
                obj.data = backup
            except (AttributeError, TypeError, RuntimeError):
                return obj
            if current != backup:
                try:
                    if current.users == 0:
                        _remove_data_raw(current)
                    else:
                        current.name = current.name + ".__rollback_old"
                except (ReferenceError, RuntimeError):
                    pass
        else:
            try:
                obj.data = backup
            except (AttributeError, TypeError, RuntimeError):
                return obj
        self._name_backup(backup, original_name, kind)
        return obj

    def _name_backup(self, backup, original_name, kind):
        """Give a restored backup its original datablock name when possible."""
        try:
            if backup.name == original_name:
                return
        except ReferenceError:
            return
        collection = {
            "mesh": bpy.data.meshes,
            "curve": bpy.data.curves,
            "pointcloud": bpy.data.pointclouds,
        }[kind]
        try:
            existing = collection.get(original_name)
            if existing is not None and existing != backup:
                if existing.users == 0:
                    _remove_data_raw(existing)
                else:
                    existing.name = existing.name + ".__rollback_old"
            backup.name = original_name
        except (ReferenceError, RuntimeError):
            pass

    def _restore_props(self, owner, props):
        try:
            keys = list(owner.keys())
        except (AttributeError, ReferenceError, RuntimeError):
            return
        for key in keys:
            if key not in props:
                try:
                    del owner[key]
                except (KeyError, ReferenceError, RuntimeError):
                    pass
        for key, value in props.items():
            try:
                owner[key] = value
            except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError, ValueError):
                pass

    def _restore_group(self):
        name = nodes.group_name(self.stage.key)
        if self._group is None:
            if self._origin_group is None:
                group = bpy.data.node_groups.get(name)
                if group is not None:
                    try:
                        bpy.data.node_groups.remove(group)
                    except (ReferenceError, RuntimeError):
                        pass
                return
            # No rebuild snapshot was taken: the original group was predicted
            # to stay untouched and is still the live node tree. Ensure a
            # replacement did not slip in.
            group = bpy.data.node_groups.get(self._origin_group["name"])
            if group is not None and group.as_pointer() == self._origin_group["pointer"]:
                # Objects removed by the failed apply (definitions, row
                # clouds) were recreated above; Blender cleared their old
                # ObjectInfo pointers on deletion, so re-link by captured name.
                for node in group.nodes:
                    if node.bl_idname != "GeometryNodeObjectInfo":
                        continue
                    obj_name = self._group_objects.get(node.name)
                    if not obj_name:
                        continue
                    obj = bpy.data.objects.get(obj_name)
                    if obj is None:
                        continue
                    try:
                        node.inputs["Object"].default_value = obj
                    except (AttributeError, KeyError, TypeError, RuntimeError):
                        pass
                return
            if group is not None:
                try:
                    bpy.data.node_groups.remove(group)
                except (ReferenceError, RuntimeError):
                    pass
            return
        record = self._group
        group = nodes.restore_group_snapshot(
            record["name"], record["pointer"], record["backup"],
            self._group_objects,
        )
        self._group = None
        for modifier_name in self._group_modifiers:
            modifier = self.stack_obj.modifiers.get(modifier_name)
            if modifier is not None and getattr(modifier, "node_group", None) is not group:
                try:
                    modifier.node_group = group
                except (AttributeError, TypeError, RuntimeError):
                    pass

    def _cleanup_created_containers(self):
        if not self._helper_coll_existed:
            coll = bpy.data.collections.get(helpers.COLLECTION_NAME)
            if coll is not None:
                for obj in list(coll.objects):
                    if obj.name not in self._snapshot_object_names():
                        _remove_object_raw(obj)
                try:
                    if not len(coll.objects) and not len(coll.children):
                        bpy.data.collections.remove(coll)
                except (AttributeError, ReferenceError, RuntimeError):
                    pass
        if not self._stage_scene_existed:
            scene = bpy.data.scenes.get(helpers.SCENE_NAME)
            if scene is not None:
                try:
                    if (not len(scene.collection.children)
                            and not len(scene.collection.objects)):
                        bpy.data.scenes.remove(scene)
                except (AttributeError, ReferenceError, RuntimeError):
                    pass

    def _snapshot_object_names(self):
        names = {record["name"] for record in self._base.values()}
        names.update(record["name"] for record in self._clouds)
        for record in self._definitions.values():
            names.update(obj["name"] for obj in record["objects"])
        return names

    def _cleanup_dangling(self):
        """Remove backup copies that were not assigned during restoration."""
        for key, (_kind, _name, backup) in list(self._data.items()):
            if key in self._used_backups:
                continue
            try:
                if backup.users == 0:
                    _remove_data_raw(backup)
            except (ReferenceError, RuntimeError):
                pass
        self._data.clear()
        self._used_backups = set()
        if self._group is not None:
            nodes.discard_group_snapshot(self._group["backup"])
            self._group = None
        self._meta_prototypes = None
        self._meta_collections = None
        self._meta_materials = None
        self._meta_data_materials = None
        self._meta_helper_data_objects = None
        self._meta_helper_slots = None
        self._metadata_enabled = False
        self._captured = False
