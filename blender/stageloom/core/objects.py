"""Protocol v1 ``objects/1`` metadata: object, collection and material tables.

Pure Python (no bpy, no numpy). The generic codec carries these header tables
as ordinary JSON; this module owns their structural rules and the canonical
hash additions described in protocol §5.3 and ADR 0031. Unknown keys inside
records are preserved verbatim; validation never rewrites a record except to
fill a derived ``primary_path`` on a returned working copy.
"""

from __future__ import annotations

import math

from . import hashing
from .codec import canonical_json

CAP_OBJECTS_1 = "objects/1"

PLATFORM_BLENDER = "blender"
PLATFORM_RHINO = "rhino"

OBJECT_KINDS = ("geometry", "instance")
MATERIAL_INDEX_GROUPS = {"mesh": "FACE", "subd": "FACE", "crv": "CURVE", "pts": "POINT"}


class MetadataError(Exception):
    """A structural violation in one of the metadata tables (``bad_frame``)."""

    code = "bad_frame"

    def __init__(self, message):
        super().__init__(message)


def _is_index(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _text(value):
    return isinstance(value, str)


def _id_map(value, where, allow_empty=True):
    if not isinstance(value, dict):
        raise MetadataError("%s ids must be an object" % where)
    result = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key or not isinstance(item, str) or not item:
            raise MetadataError("%s ids must map non-empty strings to non-empty strings" % where)
        result[key] = item
    if not allow_empty and not result:
        raise MetadataError("%s has no native ids" % where)
    return result


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _color(value, where, fallback):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise MetadataError("%s must be four finite numbers" % where)
    if not all(_finite(item) for item in value):
        raise MetadataError("%s must be four finite numbers" % where)
    return [float(item) for item in value]


def _optional_number(value, where, default=0.0):
    if value is None:
        return default
    if not _finite(value):
        raise MetadataError("%s must be a finite number" % where)
    return float(value)


def _transform(value, where):
    if not isinstance(value, (list, tuple)) or len(value) != 16:
        raise MetadataError("%s must be a list of 16 finite numbers" % where)
    if not all(_finite(item) for item in value):
        raise MetadataError("%s must be a list of 16 finite numbers" % where)
    return [float(item) for item in value]


def _index_list(value, limit, where):
    if not isinstance(value, list):
        raise MetadataError("%s must be a list" % where)
    result = []
    for item in value:
        if not _is_index(item) or item >= limit:
            raise MetadataError("%s references index %r outside 0..%d" % (where, item, limit - 1))
        result.append(int(item))
    return result


def _check_cycles(collections):
    visiting = set()
    done = set()

    def visit(index, stack):
        if index in visiting:
            raise MetadataError(
                "collection cycle: " + " -> ".join(str(i) for i in stack + [index])
            )
        if index in done:
            return
        visiting.add(index)
        for child in collections[index].get("children", ()):
            visit(child, stack + [index])
        visiting.remove(index)
        done.add(index)

    for index in range(len(collections)):
        visit(index, [])


def derive_primary_path(object_index, objects, collections):
    """Deterministic primary collection path for one object record.

    The shallowest root path wins; ties break by collection table order and
    then the collection's native Blender ID. Returns a list of display names.
    """
    memberships = objects[object_index].get("collections") or []
    if not memberships:
        return []
    paths = []
    for membership in memberships:
        chain = []
        seen = set()
        current = membership
        valid = True
        while current is not None:
            if current in seen:
                valid = False
                break
            seen.add(current)
            chain.append(current)
            parents = collections[current].get("parents") or []
            if not parents:
                current = None
            else:
                # A DAG path chooses its first ordered parent; a member with no
                # parents is a root. Ordered parents define the traversal.
                current = parents[0]
        if not valid:
            continue
        chain.reverse()
        names = [collections[index].get("name", "") for index in chain]
        native = (collections[membership].get("ids") or {}).get(PLATFORM_BLENDER, "")
        paths.append((len(chain), membership, native, names))
    if not paths:
        return []
    paths.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
    return paths[0][3]


def validate_metadata(header, definitions=None, note=None):
    """Validate the optional metadata tables in a frame header.

    Returns ``(objects, collections, materials, valid_material_indices)``.
    ``definitions`` is the frame's definition table (when known) for checking
    object geometry/instance references. Per-record optional field problems are
    passed to ``note`` and filled with safe defaults; structural problems
    (bad types, out-of-range indices, collection cycles, namespace/definition
    violations) raise :class:`MetadataError`.
    """
    if not isinstance(header, dict):
        raise MetadataError("header must be an object")
    raw_objects = header.get("objects")
    raw_collections = header.get("collections")
    raw_materials = header.get("materials")
    if raw_objects is None and raw_collections is None and raw_materials is None:
        return [], [], [], []

    for key, value in (
        ("objects", raw_objects),
        ("collections", raw_collections),
        ("materials", raw_materials),
    ):
        if value is not None and not isinstance(value, list):
            raise MetadataError("%s table must be an array" % key)
    objects_in = raw_objects if raw_objects is not None else []
    collections_in = raw_collections if raw_collections is not None else []
    materials_in = raw_materials if raw_materials is not None else []

    material_parts = {}
    if definitions is not None:
        if not isinstance(definitions, list):
            raise MetadataError("definitions is not an array")
        for index, entry in enumerate(definitions):
            if not isinstance(entry, dict):
                raise MetadataError("definitions[%d] is not an object" % index)
            parts = entry.get("parts", 1)
            if isinstance(parts, bool) or not isinstance(parts, int) or parts < 1:
                raise MetadataError("definitions[%d].parts is not a positive integer" % index)
            material_parts[index] = parts

    materials = []
    for index, record in enumerate(materials_in):
        where = "materials[%d]" % index
        if not isinstance(record, dict):
            raise MetadataError("%s is not an object" % where)
        ids = _id_map(record.get("ids", {}), where, allow_empty=True)
        name = record.get("name")
        if not _text(name):
            raise MetadataError("%s.name must be a string" % where)
        viewport = _color(record.get("viewport_color"), where + ".viewport_color", [0.8, 0.8, 0.8, 1.0])
        base = _color(record.get("base_color", viewport), where + ".base_color", viewport)
        emission = _color(
            record.get("emission_color", [0.0, 0.0, 0.0, 1.0]),
            where + ".emission_color",
            [0.0, 0.0, 0.0, 1.0],
        )
        # Copy the record so unknown keys survive; fill only recognised defaults.
        out = dict(record)
        out["ids"] = ids
        out["name"] = name
        out["viewport_color"] = viewport
        out["base_color"] = base
        out["metallic"] = _optional_number(record.get("metallic", 0.0), where + ".metallic")
        out["roughness"] = _optional_number(record.get("roughness", 0.5), where + ".roughness")
        out["alpha"] = _optional_number(record.get("alpha", 1.0), where + ".alpha")
        out["emission_color"] = emission
        out["emission_strength"] = _optional_number(
            record.get("emission_strength", 0.0), where + ".emission_strength"
        )
        passthrough = record.get("passthrough", {})
        if passthrough is None:
            passthrough = {}
        if not isinstance(passthrough, dict):
            raise MetadataError("%s.passthrough must be an object" % where)
        out["passthrough"] = dict(passthrough)
        materials.append(out)

    collections = []
    for index, record in enumerate(collections_in):
        where = "collections[%d]" % index
        if not isinstance(record, dict):
            raise MetadataError("%s is not an object" % where)
        name = record.get("name")
        if not _text(name) or not name:
            raise MetadataError("%s.name must be a non-empty string" % where)
        out = dict(record)
        out["ids"] = _id_map(record.get("ids", {}), where, allow_empty=True)
        out["name"] = name
        out["parents"] = _index_list(record.get("parents", []), len(collections_in), where + ".parents")
        out["children"] = _index_list(record.get("children", []), len(collections_in), where + ".children")
        out["objects"] = _index_list(record.get("objects", []), len(objects_in), where + ".objects")
        collections.append(out)
    _check_cycles(collections)

    objects = []
    for index, record in enumerate(objects_in):
        where = "objects[%d]" % index
        if not isinstance(record, dict):
            raise MetadataError("%s is not an object" % where)
        name = record.get("name", "")
        if not _text(name):
            raise MetadataError("%s.name must be a string" % where)
        out = dict(record)
        out["ids"] = _id_map(record.get("ids", {}), where, allow_empty=True)
        if "origin" in record and record["origin"] is not None:
            out["origin"] = _id_map(record["origin"], where + ".origin", allow_empty=True)
        if "materialized_as" in record and record["materialized_as"] is not None:
            if not _text(record["materialized_as"]):
                raise MetadataError("%s.materialized_as must be a string" % where)
        out["name"] = name
        if "transform" in record and record["transform"] is not None:
            out["transform"] = _transform(record["transform"], where + ".transform")
        out["collections"] = _index_list(
            record.get("collections", []), len(collections_in), where + ".collections"
        )
        collections_value = record.get("primary_path")
        if collections_value is not None:
            if not isinstance(collections_value, list) or not all(
                isinstance(item, str) for item in collections_value
            ):
                raise MetadataError("%s.primary_path must be a list of strings" % where)
            primary_path = list(collections_value)
        else:
            primary_path = derive_primary_path(index, objects_in, collections)
        out["primary_path"] = primary_path
        kind = record.get("kind", "geometry")
        if kind not in OBJECT_KINDS:
            raise MetadataError("%s.kind must be geometry or instance" % where)
        out["kind"] = kind
        if kind == "geometry":
            geometry = record.get("geometry", "base")
            if geometry == "base":
                out["geometry"] = "base"
            elif isinstance(geometry, dict):
                definition = geometry.get("definition")
                if not _is_index(definition):
                    raise MetadataError("%s.geometry.definition must be a non-negative integer" % where)
                if definitions is not None and definition >= len(material_parts):
                    raise MetadataError(
                        "%s.geometry.definition %d is outside the definitions table"
                        % (where, definition)
                    )
                part = geometry.get("part", 0)
                if not _is_index(part):
                    raise MetadataError("%s.geometry.part must be a non-negative integer" % where)
                if definitions is not None and part >= material_parts[definition]:
                    raise MetadataError(
                        "%s.geometry.part %d is outside definition %d"
                        % (where, part, definition)
                    )
                value = dict(geometry)
                value["definition"] = definition
                value["part"] = part
                out["geometry"] = value
            else:
                raise MetadataError("%s.geometry must be 'base' or an object" % where)
            out.pop("instance", None)
        else:
            instance = record.get("instance")
            if not isinstance(instance, dict) or not _is_index(instance.get("definition")):
                raise MetadataError("%s.instance must carry a definition index" % where)
            definition = instance["definition"]
            if definitions is not None and definition >= len(material_parts):
                raise MetadataError(
                    "%s.instance.definition %d is outside the definitions table"
                    % (where, definition)
                )
            value = dict(instance)
            value["definition"] = definition
            out["instance"] = value
            out.pop("geometry", None)
        slots = record.get("slots", [])
        if not isinstance(slots, list):
            raise MetadataError("%s.slots must be a list" % where)
        checked_slots = []
        for slot in slots:
            if slot is None:
                checked_slots.append(None)
            elif _is_index(slot) and slot < len(materials):
                checked_slots.append(slot)
            else:
                raise MetadataError("%s.slots references material %r outside the table" % (where, slot))
        out["slots"] = checked_slots
        objects.append(out)

    valid_indices = validate_material_indices(
        header.get("material_indices"), collections=None, materials=materials,
        definitions=definitions, note=note,
    )
    return objects, collections, materials, valid_indices


def validate_material_indices(descriptors, collections=None, materials=None, definitions=None, note=None):
    """Validate the optional ``material_indices`` descriptor list.

    Structural namespace/target violations raise :class:`MetadataError`.
    Malformed individual descriptors are passed to ``note`` and skipped,
    matching the attribute descriptor rules.
    """
    if descriptors is None:
        return []
    if not isinstance(descriptors, list):
        raise MetadataError("material_indices must be an array")
    valid = []
    for position, descriptor in enumerate(descriptors):
        if not isinstance(descriptor, dict):
            raise MetadataError("material_indices[%d] is not an object" % position)
        section = descriptor.get("section")
        if not isinstance(section, str) or not section:
            raise MetadataError("material_indices[%d].section must be a non-empty string" % position)
        definition = descriptor.get("definition")
        part = descriptor.get("part")
        if definition is not None and not _is_index(definition):
            raise MetadataError("material_indices[%d].definition must be a non-negative integer" % position)
        if part is not None and not _is_index(part):
            raise MetadataError("material_indices[%d].part must be a non-negative integer" % position)
        prefix = ""
        if definition is not None:
            if definitions is not None:
                if definition >= len(definitions):
                    raise MetadataError(
                        "material_indices[%d].definition %d is outside the definitions table"
                        % (position, definition)
                    )
            parts = 1
            if definitions is not None and isinstance(definitions[definition], dict):
                parts = definitions[definition].get("parts", 1)
            if parts > 1:
                if part is None or part >= parts:
                    raise MetadataError(
                        "material_indices[%d].part %r is outside definition %d"
                        % (position, part, definition)
                    )
                prefix = "idef.%d.%d." % (definition, part)
            else:
                if part is not None:
                    raise MetadataError(
                        "material_indices[%d] names a part on single-part definition %d"
                        % (position, definition)
                    )
                prefix = "idef.%d." % definition
        elif part is not None:
            raise MetadataError(
                "material_indices[%d] has a part without a definition" % position
            )
        if not section.startswith(prefix):
            raise MetadataError(
                "material_indices[%d] section %r does not match its target prefix %r"
                % (position, section, prefix)
            )
        rest = section[len(prefix):]
        tokens = rest.split(".")
        if len(tokens) != 3 or tokens[0] != "mat" or tokens[2] != "indices":
            raise MetadataError(
                "material_indices[%d] section %r is not a mat.<j>.indices namespace"
                % (position, section)
            )
        if hashing.parse_index_token(tokens[1]) is None:
            raise MetadataError(
                "material_indices[%d] section %r has a non-canonical index"
                % (position, section)
            )
        group = descriptor.get("group")
        domain = descriptor.get("domain")
        count = descriptor.get("count")
        if group not in MATERIAL_INDEX_GROUPS:
            if note:
                note("material index descriptor %d has unknown group %r; skipped" % (position, group))
            continue
        if domain != MATERIAL_INDEX_GROUPS[group]:
            if note:
                note(
                    "material index descriptor %d group %s requires domain %s; skipped"
                    % (position, group, MATERIAL_INDEX_GROUPS[group])
                )
            continue
        if not _is_index(count):
            if note:
                note("material index descriptor %d has invalid count; skipped" % position)
            continue
        valid.append(descriptor)
    return valid


def metadata_hash_entries(header):
    """Synthetic hash entries ``[(name, bytes)]`` for the metadata tables.

    Names and order match protocol §6.1/§6.3 and ADR 0031: the tables are
    ``objects``, ``collections``, ``materials`` and the material descriptor
    list is ``mat.descriptors`` (canonical JSON UTF-8). Entries are returned in
    the output-hash append order; geometry hash feeds them through the shared
    sorted-extra ordering.
    """
    if not isinstance(header, dict):
        return []
    entries = []
    for key, name in (
        ("objects", "objects"),
        ("collections", "collections"),
        ("materials", "materials"),
        ("material_indices", "mat.descriptors"),
    ):
        value = header.get(key)
        if value is None:
            continue
        entries.append((name, canonical_json(value).encode("utf-8")))
    return entries


def placement_object_sections(sections):
    """``{scope_prefix: object_section}`` for optional inst.object sections.

    ``scope_prefix`` is ``""`` for the frame-level pair or ``"idef.<i>."`` for
    a definition's nested pair.
    """
    found = {}
    for name in sections:
        if name == "inst.object":
            found[""] = name
        elif name.startswith("idef."):
            index, part, rest = _split_definition(name)
            if index is not None and part is None and rest == "inst.object":
                found["idef.%d." % index] = name
    return found


def _split_definition(name):
    from ..core import validation

    return validation.split_definition_name(name)
