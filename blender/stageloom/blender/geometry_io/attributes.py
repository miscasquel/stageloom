"""The attribute wire vocabulary and its Blender mapping.

One ``_FOREACH`` table owns the Blender type -> foreach property/dtype mapping
in both directions; ``WIRE_TYPES`` (in core) owns which types travel.
"""

import numpy as np

from ...core import attributes as attr_mod
from .. import validation

from .common import (COLOR_ATTRIBUTE, CREASE_ATTRIBUTE,
                     _active_color, _count_note)

# Blender attribute type -> (foreach property, dtype). The dtype matters:
# Blender refuses float buffers for ints; STRING is element-wise (no row).
# Generic attributes carry raw numeric values (§5.1): FLOAT_COLOR uses the
# raw ``color`` property unchanged (no sRGB transfer; that is native-only).
_FOREACH = {
    "FLOAT": ("value", np.float32, np.float32),
    "INT": ("value", np.int32, np.int32),
    "BOOLEAN": ("value", np.bool_, np.bool_),
    "FLOAT_VECTOR": ("vector", np.float32, np.float32),
    "FLOAT2": ("vector", np.float32, np.float32),
    "FLOAT4": ("vector", np.float32, np.float32),
    "FLOAT_COLOR": ("color", np.float32, np.float32),
    "BYTE_COLOR": ("color_srgb", np.float32, np.float32),
    "QUATERNION": ("value", np.float32, np.float32),
    "FLOAT4X4": ("value", np.float32, np.float32),
    "INT8": ("value", np.int8, np.int8),
    "INT16_2D": ("value", np.int32, np.int32),
    "INT32_2D": ("value", np.int32, np.int32),
}


# Generic f32 attribute payloads are canonicalised at the Blender read boundary
# so Blender's last-bit evaluation noise maps to identical wire bytes before
# both hashing and sending. Four low mantissa bits are rounded away (round to
# nearest, ties to even): the observed Bevel UV noise is one ULP, this gives an
# 8x margin over it, and the worst-case relative error is at most 2^-20
# (~9.5e-7) while keeping a 20-bit significand. Positions, radii, curves,
# instances, creases and non-f32 attributes stay exact.
_F32_CANON_DROP_BITS = 4
_F32_CANON_MASK = np.uint32(~((1 << _F32_CANON_DROP_BITS) - 1) & 0xFFFFFFFF)
_F32_CANON_HALF_MINUS_ONE = np.uint32((1 << (_F32_CANON_DROP_BITS - 1)) - 1)
_F32_CANON_NAN = np.uint32(0x7FC00000)
_F32_CANON_MAX_FINITE = np.uint32(0x7F7FFFF0)
_F32_CANON_SIGN = np.uint32(0x80000000)
_F32_CANON_ABS = np.uint32(0x7FFFFFFF)
_F32_CANON_INF = np.uint32(0x7F800000)
_F32_CANON_MIN_NORMAL = np.uint32(0x00800000)
_F32_CANON_U32_ONE = np.uint32(1)


def _canonical_f32(values, copy=True):
    """Canonical wire representation of one generic f32 attribute payload.

    Every NaN (any sign or payload) becomes one quiet NaN bit pattern, and
    finite normal values round to the nearest multiple of 16 ULPs with ties to
    even. Infinities, signed zero and subnormals are left untouched. ``copy``
    may be false when the caller owns a fresh buffer.

    The input may be a list or any-shape numpy array; the result is a
    contiguous float32 array. Exact byte equality is therefore the same thing
    as canonical value equality: hashing and transmitting agree, and any real
    change that survives canonicalisation moves the bytes, hash and memo.
    """
    arr = np.ascontiguousarray(values, dtype=np.float32)
    if copy:
        arr = arr.copy()
    if arr.size == 0:
        return arr
    bits = arr.view(np.uint32)
    abs_bits = bits & _F32_CANON_ABS

    nan = abs_bits > _F32_CANON_INF
    if nan.any():
        bits[nan] = _F32_CANON_NAN

    # Round normal (non-zero, non-subnormal, finite) magnitudes to the grid.
    normal = (abs_bits >= _F32_CANON_MIN_NORMAL) & (abs_bits < _F32_CANON_INF)
    if normal.any():
        rounded = bits[normal]
        lsb = (rounded >> np.uint32(_F32_CANON_DROP_BITS)) & _F32_CANON_U32_ONE
        rounded = rounded + (_F32_CANON_HALF_MINUS_ONE + lsb)
        rounded = rounded & _F32_CANON_MASK
        overflow = (rounded & _F32_CANON_ABS) == _F32_CANON_INF
        if overflow.any():
            sign = rounded[overflow] & _F32_CANON_SIGN
            rounded[overflow] = sign | _F32_CANON_MAX_FINITE
        bits[normal] = rounded
    return arr


def _attribute_values(attr):
    """One attribute's values in canonical wire form.

    Non-STRING attributes come back as a flat numpy array in the wire dtype
    (u8 for BOOLEAN/BYTE_COLOR, i32 for INT8, f32 otherwise); STRING comes back
    as a list of byte strings. Keeping this in one place lets the mesh and curve
    readers reindex values without duplicating the Blender type handling, and
    puts f32 canonicalisation on the single read boundary used by both hashing
    and transmission.
    """
    type_name = attr.data_type
    if type_name == "STRING":
        # Strings have no foreach path; element access is the only way and
        # the counts are small by nature.
        return [bytes(element.value) for element in attr.data]

    prop, buf_dtype, _write_dtype = _FOREACH[type_name]
    comps = attr_mod.components(type_name)
    buf = np.zeros(len(attr.data) * comps, dtype=buf_dtype)
    attr.data.foreach_get(prop, buf)
    if type_name == "BYTE_COLOR":
        return np.clip(np.rint(buf * 255.0), 0.0, 255.0).astype(np.uint8)
    if type_name == "BOOLEAN":
        return buf.astype(np.uint8)
    if type_name == "INT8":
        return buf.astype(np.int32)
    if attr_mod.wire_dtype(type_name) == "f32":
        return _canonical_f32(buf, copy=False)
    return np.ascontiguousarray(buf)


def _take_attribute_values(values, indices, comps):
    """The values at ``indices``, flattened in that order.

    ``values`` is either the numpy array or string list ``_attribute_values``
    returned. This is how a mesh attribute is reindexed onto the curves and
    points the exporter emits.
    """
    if isinstance(values, list):
        return [values[int(index)] for index in indices]
    if len(indices) == 0:
        return values[:0]
    return np.ascontiguousarray(values.reshape(-1, comps)[indices].reshape(-1))


def is_stage_attribute(name):
    """Whether ``name`` is a user attribute this layer owns.

    Blender's internal attributes (leading dot), the geometry base channels and
    the two native channels that travel outside the generic vocabulary are not.
    """
    return not (
        name.startswith(".")
        or name in attr_mod.SKIP_NAMES
        or name in (COLOR_ATTRIBUTE, CREASE_ATTRIBUTE)
    )


def raw_attribute_values(attr):
    """Exact current values of one Blender attribute, or None if unsupported."""
    if attr.data_type == "STRING":
        try:
            return [bytes(element.value) for element in attr.data]
        except (AttributeError, ReferenceError, RuntimeError):
            return None
    spec = _FOREACH.get(attr.data_type)
    if spec is None:
        return None
    prop, buf_dtype, _write_dtype = spec
    try:
        comps = attr_mod.components(attr.data_type)
        values = np.zeros(len(attr.data) * comps, dtype=buf_dtype)
        attr.data.foreach_get(prop, values)
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError):
        return None
    return values


def write_raw_attribute_values(attr, values):
    """Write exact values captured by :func:`raw_attribute_values` back."""
    if values is None:
        return
    if attr.data_type == "STRING":
        for index, raw in enumerate(values):
            try:
                attr.data[index].value = raw
            except (AttributeError, IndexError, ReferenceError, RuntimeError, TypeError):
                break
        return
    spec = _FOREACH.get(attr.data_type)
    if spec is None:
        return
    prop, _buf_dtype, _write_dtype = spec
    try:
        attr.data.foreach_set(prop, values)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass


def _emit_attribute(group, name, domain, type_name, values, index, prefix="",
                    definition=None, part=None):
    """Sections plus descriptor for one already-read attribute value array."""
    value_section, offsets_section = attr_mod.section_names(index, prefix)
    if type_name == "STRING":
        data = values
        raw = np.frombuffer(b"".join(data), dtype=np.uint8) if data else np.zeros(0, np.uint8)
        sections = [
            (value_section, "u8", raw),
            (offsets_section, "u32", np.asarray([len(item) for item in data], dtype=np.uint32)),
        ]
        count = len(data)
    else:
        sections = [(value_section, attr_mod.wire_dtype(type_name), values)]
        count = len(values) // attr_mod.components(type_name)

    descriptor = attr_mod.descriptor(
        group, name, domain, type_name, count, index,
        prefix=prefix, definition=definition, part=part,
    )
    return sections, descriptor


def _emit_mapped(sections, descriptors, index0, group, name, domain, type_name,
                 values, indices, comps, prefix="", definition=None, part=None):
    """Reindex one attribute onto ``indices`` and append its sections/descriptor."""
    mapped = _take_attribute_values(values, indices, comps)
    index = index0 + len(descriptors)
    attribute_sections, descriptor = _emit_attribute(
        group, name, domain, type_name, mapped, index,
        prefix=prefix, definition=definition, part=part,
    )
    sections += attribute_sections
    descriptors.append(descriptor)


def read_attributes(owner, group, index0=0, skip=(), prefix="", definition=None,
                    part=None):
    """Every transportable attribute of one geometry data owner, as
    ``(sections, descriptors)``.

    ``owner`` is anything with Blender's attribute API (Mesh, PointCloud,
    Curves component). Internal attributes (leading dot) and the geometry
    itself (``position``) are skipped, as is anything in ``skip`` — the names
    the caller already carries through a native channel (``mesh.colors``,
    ``crease_edge``), so nothing travels twice. ``index0`` is the running
    attribute count of the frame: the sections are named from it. ``prefix``
    and ``definition`` namespace a definition's attributes (§5.2).
    """
    sections = []
    descriptors = []
    attrs = getattr(owner, "attributes", None)
    if attrs is None:
        return sections, descriptors

    for attr in attrs:
        name = attr.name
        if name.startswith(".") or name in attr_mod.SKIP_NAMES or name in skip:
            continue
        type_name = attr.data_type
        if type_name not in attr_mod.WIRE_TYPES:
            continue
        index = index0 + len(descriptors)
        attribute_sections, descriptor = _emit_attribute(
            group, name, attr.domain, type_name, _attribute_values(attr), index,
            prefix=prefix, definition=definition, part=part,
        )
        sections += attribute_sections
        descriptors.append(descriptor)
    return sections, descriptors


def _native_skip(owner):
    """The colour attribute name the native channel already carries."""
    color = _active_color(owner)
    return [] if color is None else [color.name]


def mesh_attributes(mesh, as_subd=False, index0=0, prefix="", definition=None,
                    part=None):
    """The generic attributes of a mesh (or SubD cage). The active colour
    attribute is excluded only when the native ``mesh.colors`` channel carries
    it, so a SubD cage's colours travel as an ordinary attribute."""
    skip = [CREASE_ATTRIBUTE]
    if not as_subd:
        skip += _native_skip(mesh)
    return read_attributes(
        mesh, "subd" if as_subd else "mesh", index0=index0, skip=skip,
        prefix=prefix, definition=definition, part=part,
    )


def points_attributes(cloud, index0=0, prefix="", definition=None, part=None,
                      notes=None):
    """The generic attributes of a point cloud. The native ``pts.colors``
    channel carries the active colour attribute; everything else travels."""
    return read_attributes(
        cloud, "pts", index0=index0, skip=_native_skip(cloud),
        prefix=prefix, definition=definition, part=part,
    )


def wire_attributes(mesh, loose, edge_verts, isolated, index0=0, prefix="", definition=None,
                    part=None, notes=None):
    """Reindex a mesh's attributes onto its emitted curves and points.

    EDGE attributes become one value per curve (domain ``CURVE``). POINT
    attributes become two values per curve, in edge order ``(a, b)``, and one
    value per isolated vertex in the ``pts`` group. FACE and CORNER attributes
    have no wire/point target and are skipped.
    """
    sections = []
    descriptors = []
    if not len(loose) and not len(isolated):
        return sections, descriptors

    curve_point_indices = edge_verts[loose].reshape(-1) if len(loose) else None
    unsupported_type = 0
    unsupported_domain = 0
    for attr in mesh.attributes:
        name = attr.name
        if name.startswith(".") or name in attr_mod.SKIP_NAMES or name == CREASE_ATTRIBUTE:
            continue
        type_name = attr.data_type
        if type_name not in attr_mod.WIRE_TYPES:
            unsupported_type += 1
            continue
        values = _attribute_values(attr)
        comps = attr_mod.components(type_name)

        if attr.domain == "EDGE" and len(loose):
            _emit_mapped(
                sections, descriptors, index0, "crv", name, "CURVE", type_name,
                values, loose, comps, prefix=prefix, definition=definition, part=part,
            )
            continue

        if attr.domain != "POINT":
            unsupported_domain += 1
            continue

        if len(loose):
            _emit_mapped(
                sections, descriptors, index0, "crv", name, "POINT", type_name,
                values, curve_point_indices, comps,
                prefix=prefix, definition=definition, part=part,
            )
        if len(isolated):
            _emit_mapped(
                sections, descriptors, index0, "pts", name, "POINT", type_name,
                values, isolated, comps, prefix=prefix, definition=definition, part=part,
            )

    _count_note(notes, unsupported_domain,
                "wire/point attribute had a domain with no wire target and was skipped",
                "wire/point attributes had a domain with no wire target and were skipped")
    _count_note(notes, unsupported_type,
                "wire/point attribute had an unsupported type and was skipped",
                "wire/point attributes had an unsupported type and were skipped")
    return sections, descriptors


def attributes_match(owner, entries):
    """Whether ``owner`` currently holds exactly the generic attributes
    ``entries`` would write.

    The check is structural (names, domains, types and element counts); values
    are not read, so a same-hash repair check stays cheap. Native channels and
    Blender's internal attributes are not part of the generic set.
    """
    expected = {}
    for descriptor, values, offsets in entries:
        name = descriptor.get("name") or "?"
        domain = descriptor.get("domain") or "POINT"
        type_name = descriptor.get("type")
        spec = attr_mod.WIRE_TYPES.get(type_name)
        if spec is None:
            continue
        target = _domain_length(owner, domain)
        if target is None:
            continue
        if type_name == "STRING":
            if offsets is None:
                raw_len = validation.element_count(values)
                if raw_len:
                    continue
                count = 0
            else:
                count = validation.element_count(offsets)
            if count != target:
                continue
        else:
            if validation.element_count(values) // spec[1] != target:
                continue
        expected[name] = (domain, type_name, target)

    actual = {}
    attrs = getattr(owner, "attributes", None)
    if attrs is not None:
        for attr in attrs:
            name = attr.name
            if is_stage_attribute(name):
                actual[name] = attr
    if set(actual) != set(expected):
        return False
    for name, (domain, type_name, count) in expected.items():
        attr = actual[name]
        if (
            attr.domain != domain
            or attr.data_type != type_name
            or len(attr.data) != count
        ):
            return False
    return True


def write_attributes(owner, entries, prune=False):
    """Create or update attributes from decoded wire sections.

    ``entries`` is ``(descriptor, values, offsets)`` per attribute, straight
    from a decoded frame. Descriptor fields, wire dtype, components, count,
    target domain length and STRING offsets are validated here through the
    shared semantic validator; a malformed entry is noted and skipped (never
    written), matching C# ``AttributeStore.Attach``.

    Validation and value conversion run as one preparation pass before any
    attribute is created, written or pruned, so a conversion error cannot leave
    half of an attribute group updated.

    ``prune`` removes stage-owned generic attributes the frame no longer
    carries. The native colour channel and the crease attribute are managed by
    their own paths and are never removed here; leading-dot names are Blender's
    internals.
    """
    notes = []
    actions = []
    for descriptor, values, offsets in entries:
        if not isinstance(descriptor, dict):
            notes.append("attribute descriptor is not an object")
            continue
        name = descriptor.get("name")
        if not isinstance(name, str) or not name:
            notes.append("attribute %s: name must be a non-empty string" % _label(descriptor))
            continue
        group = descriptor.get("group")
        if group not in validation.ATTRIBUTE_DOMAINS:
            notes.append("attribute %r: unknown group %r" % (name, group))
            continue
        type_name = descriptor.get("type")
        spec = attr_mod.WIRE_TYPES.get(type_name)
        if spec is None:
            notes.append("attribute %r: unknown type %r" % (name, type_name))
            continue
        domain = descriptor.get("domain")
        if not isinstance(domain, str) or not domain:
            notes.append("attribute %r: domain must be a non-empty string" % (name,))
            continue
        if domain not in validation.ATTRIBUTE_DOMAINS[group]:
            notes.append(
                "attribute %r: %s has no %s domain"
                % (name, describe(owner), domain)
            )
            continue
        components = descriptor.get("components")
        if components is not None:
            if (isinstance(components, bool) or not isinstance(components, int)
                    or components <= 0):
                notes.append(
                    "attribute %r: components must be a positive integer" % (name,)
                )
                continue
            if components != spec[1]:
                notes.append(
                    "attribute %r: components must be %d, not %d"
                    % (name, spec[1], components)
                )
                continue
        declared_count = descriptor.get("count")
        if declared_count is not None:
            if (isinstance(declared_count, bool)
                    or not isinstance(declared_count, int)
                    or declared_count < 0):
                notes.append(
                    "attribute %r: count must be a non-negative integer" % (name,)
                )
                continue
        section_name = descriptor.get("section")
        if section_name is not None and (
            not isinstance(section_name, str) or not section_name
        ):
            notes.append(
                "attribute %r: section must be a non-empty string" % (name,)
            )
            continue
        offsets_name = descriptor.get("offsets")
        if offsets_name is not None and (
            not isinstance(offsets_name, str) or not offsets_name
        ):
            notes.append(
                "attribute %r: offsets must be a non-empty string" % (name,)
            )
            continue

        expected_dtype = spec[0]
        actual_dtype = validation.value_dtype(values)
        if (actual_dtype is not validation.UNTYPED
                and actual_dtype != expected_dtype):
            notes.append(
                "attribute %r: %s values must be %s, not %s"
                % (name, type_name, expected_dtype, actual_dtype)
            )
            continue
        if offsets is not None:
            offset_dtype = validation.value_dtype(offsets)
            if (offset_dtype is not validation.UNTYPED
                    and offset_dtype != "u32"):
                notes.append(
                    "attribute %r: offsets must be u32, not %s"
                    % (name, offset_dtype)
                )
                continue

        target = _domain_length(owner, domain)
        if target is None:
            notes.append("attribute %r: %s has no %s domain" % (name, describe(owner), domain))
            continue

        if type_name == "STRING":
            strings, problem = validation.decode_strings(values, offsets)
            if problem is not None:
                notes.append("attribute %r: %s" % (name, problem))
                continue
            count = len(strings)
            if declared_count is not None and declared_count != count:
                notes.append(
                    "attribute %r: count %d does not match %d strings"
                    % (name, declared_count, count)
                )
                continue
            if count != target:
                notes.append(
                    "attribute %r: %d strings for %d %s elements"
                    % (name, count, target, domain.lower())
                )
                continue
            actions.append(("string", name, domain, type_name, strings))
            continue

        prop, _read_dtype, write_dtype = _FOREACH[type_name]
        comps = spec[1]
        arr = np.asarray(values)
        total = int(arr.size)
        if total % comps != 0:
            notes.append(
                "attribute %r: %d values are not a multiple of %d components"
                % (name, total, comps)
            )
            continue
        count = total // comps
        if declared_count is not None and declared_count != count:
            notes.append(
                "attribute %r: count %d does not match %d values (%d per element)"
                % (name, declared_count, count, comps)
            )
            continue
        if count != target:
            notes.append(
                "attribute %r: %d values for %d %s elements"
                % (name, count, target, domain.lower())
            )
            continue
        out = (
            arr.astype(np.float32) / 255.0
            if type_name == "BYTE_COLOR"
            else arr.reshape(-1).astype(write_dtype)
        )
        actions.append(("array", name, domain, type_name, prop, out))

    written = set()
    for action in actions:
        if action[0] == "string":
            _kind, name, domain, type_name, strings = action
            attr = _attribute_for(owner, name, domain, type_name)
            for i, raw in enumerate(strings):
                attr.data[i].value = raw
            written.add(name)
        else:
            _kind, name, domain, type_name, prop, out = action
            attr = _attribute_for(owner, name, domain, type_name)
            attr.data.foreach_set(prop, out)
            written.add(name)

    if prune:
        keep = written
        for attr in list(owner.attributes):
            name = attr.name
            if name in keep or not is_stage_attribute(name):
                continue
            try:
                owner.attributes.remove(attr)
            except RuntimeError:
                # Blender marks some channels required (for example a point
                # cloud's position). They are internal and cannot be removed.
                pass
    return notes

def _label(descriptor):
    """A short diagnostic label for a descriptor without a valid name."""
    if isinstance(descriptor, dict):
        name = descriptor.get("name")
        if isinstance(name, str) and name:
            return repr(name)
    return "(unnamed)"


def describe(owner):
    """A short name for an attribute owner, for notes."""
    if hasattr(owner, "vertices"):
        return "mesh"
    if hasattr(owner, "points"):
        return "point cloud"
    return "geometry"


def _attribute_for(owner, name, domain, type_name):
    """One attribute of the owner, created or replaced when its shape changed."""
    attr = owner.attributes.get(name)
    if attr is not None and (attr.domain != domain or attr.data_type != type_name):
        owner.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = owner.attributes.new(name, type_name, domain)
    return attr


def _domain_length(owner, domain):
    """Element count of one domain, or None when the owner has no such domain."""
    if hasattr(owner, "vertices"):
        counts = {
            "POINT": len(owner.vertices),
            "EDGE": len(owner.edges),
            "FACE": len(owner.polygons),
            "CORNER": len(owner.loops),
        }
        return counts.get(domain)
    if hasattr(owner, "points"):
        return len(owner.points) if domain == "POINT" else None
    return None


