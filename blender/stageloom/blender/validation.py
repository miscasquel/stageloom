"""Semantic protocol validation: the one boundary before geometry is mutated.

The codec validates framing (header, section table, declared byte counts and
dtypes).  This module validates what those sections *mean*: the fixed geometry
group dtypes and shapes, curve/point rules, instance row pairing and the
attribute descriptor grammar.  It mirrors the C# conversion/attribute/instance
validators and is shared by the response apply path and the geometry writers,
so a malformed peer frame is rejected (or, for the attribute notes the C#
side skips, reported and skipped) before any Blender datablock is touched.

This is the Blender-side semantic boundary: no bpy dependency, stdlib only
except for a lazy optional numpy import when ``vectorized=True``.
Containers may be stdlib ``array.array`` values (what the codec decodes),
numpy-like arrays (the tests and internal callers pass these) or plain Python
sequences.  A typed container must carry the wire dtype; it is never coerced.
"""

import array
import math

from ..core._protocol_tables import DTYPE_FORMATS as DTYPE_FORMATS
from ..core._protocol_tables import NUMPY_DTYPES as NUMPY_DTYPES
from ..core._protocol_tables import WIRE_TYPES as WIRE_TYPES
from ..core.hashing import parse_index_token


class ValidationError(Exception):
    """A frame section/descriptor/row violates the protocol (``bad_frame``)."""

    code = "bad_frame"

    def __init__(self, message, code="bad_frame"):
        self.code = code
        super().__init__(message)


# Sentinel for a plain Python sequence with no container dtype of its own.
# It is accepted only by internal/direct callers; a typed container is always
# checked against the protocol's expected dtype.
UNTYPED = object()

_INT_MAX = 2 ** 31 - 1
_UINT_MAX = 2 ** 32 - 1

# Fixed protocol section groups (protocol §5, §5.1, §5.2).  Attribute section
# names are deliberately absent: their dtype follows the descriptor's type.
SECTION_DTYPES = {
    "mesh.verts": "f32",
    "mesh.face_counts": "u32",
    "mesh.face_indices": "u32",
    "mesh.colors": "u8",
    "mesh.crease_edges": "u32",
    "mesh.crease_values": "f32",
    "subd.verts": "f32",
    "subd.face_counts": "u32",
    "subd.face_indices": "u32",
    "subd.crease_edges": "u32",
    "subd.crease_values": "f32",
    "crv.points": "f32",
    "crv.counts": "u32",
    "crv.types": "u8",
    "crv.orders": "u8",
    "crv.knots_mode": "u8",
    "crv.cyclic": "u8",
    "pts.positions": "f32",
    "pts.radii": "f32",
    "pts.colors": "u8",
    "inst.ref_def": "u32",
    "inst.transforms": "f32",
    "inst.object": "u32",
}

# Attribute group -> allowed domains (protocol §5.1 / C# AttributeStore).
ATTRIBUTE_DOMAINS = {
    "mesh": frozenset(("POINT", "EDGE", "FACE", "CORNER")),
    "subd": frozenset(("POINT", "EDGE", "FACE", "CORNER")),
    "pts": frozenset(("POINT",)),
    "crv": frozenset(("CURVE", "EDGE", "POINT", "CURVE_POINT")),
}

_DOMAIN_DESCRIPTION = {
    "mesh": "mesh",
    "subd": "subd",
    "pts": "point-cloud",
    "crv": "curve",
}

_MESH_KEYS = ("verts", "face_counts", "face_indices", "colors",
              "crease_edges", "crease_values")
_SUBD_KEYS = ("verts", "face_counts", "face_indices",
              "crease_edges", "crease_values")
_CRV_KEYS = ("points", "counts", "types", "orders", "knots_mode", "cyclic")
_PTS_KEYS = ("positions", "radii", "colors")

_ARRAY_TO_DTYPE = {
    ("f", 4): "f32",
    ("i", 4): "i32",
    ("I", 4): "u32",
    ("B", 1): "u8",
}

_DTYPE_BY_KIND = {
    ("f", 4): "f32",
    ("i", 4): "i32",
    ("u", 4): "u32",
    ("u", 1): "u8",
}


# --------------------------------------------------------------- containers

def element_count(values):
    """Total element count of a flat or shaped sequence, without copying."""
    if values is None:
        raise ValidationError("section has no values")
    if isinstance(values, (bytes, bytearray, memoryview)):
        return len(values)
    size = getattr(values, "size", None)
    if size is not None:
        try:
            return int(size)
        except (TypeError, ValueError):
            pass
    shape = getattr(values, "shape", None)
    if shape is not None:
        total = 1
        for dim in shape:
            total *= int(dim)
        return total
    if isinstance(values, (list, tuple)):
        # Plain nested sequences (legacy direct callers) count recursively.
        total = 0
        stack = [values]
        while stack:
            item = stack.pop()
            if isinstance(item, (list, tuple)):
                stack.extend(item)
            else:
                total += 1
        return total
    return len(values)


def flat_values(values):
    """Elements of a flat or shaped sequence as a plain Python list."""
    if values is None:
        raise ValidationError("section has no values")
    if hasattr(values, "reshape"):
        try:
            values = values.reshape(-1)
        except Exception:
            pass
    if hasattr(values, "tolist"):
        try:
            listed = values.tolist()
        except Exception:
            listed = None
        if listed is not None:
            if isinstance(listed, list) and not any(
                isinstance(item, (list, tuple)) for item in listed
            ):
                return listed
            values = listed
    if isinstance(values, (bytes, bytearray, memoryview)):
        return list(values)
    if isinstance(values, (list, tuple)):
        out = []

        def walk(item):
            if isinstance(item, (list, tuple)):
                for child in item:
                    walk(child)
            else:
                out.append(item)
        walk(values)
        return out
    return list(values)


def value_dtype(values):
    """The wire dtype a typed container carries, or ``UNTYPED``.

    ``array.array`` values come straight from the codec; numpy-like arrays can
    be passed by tests and internal callers.  Unknown/unsupported dtypes return
    a diagnostic string (so it can never compare equal to a protocol dtype).
    """
    if isinstance(values, array.array):
        key = (values.typecode, values.itemsize)
        return _ARRAY_TO_DTYPE.get(key, "array(%r, %d bytes)"
                                   % (values.typecode, values.itemsize))
    if isinstance(values, (bytes, bytearray, memoryview)):
        return "u8"
    dtype = getattr(values, "dtype", None)
    if dtype is not None:
        kind = getattr(dtype, "kind", None)
        itemsize = getattr(dtype, "itemsize", None)
        try:
            itemsize = int(itemsize)
        except (TypeError, ValueError):
            return "dtype(%s)" % (dtype,)
        return _DTYPE_BY_KIND.get((kind, itemsize), "dtype(%s)" % (dtype,))
    return UNTYPED


def split_definition_name(name):
    """``(index, part, rest)`` for an ``idef.`` section, else ``(None, None, name)``.

    Mirrors the apply-side splitter: ``idef.<i>.mesh.verts`` has part None and
    ``idef.<i>.<p>.mesh.verts`` has the integer part.  A malformed or
    non-canonical token returns the base tuple so callers reject it instead of
    guessing a namespace.  Definition and part indices use the one canonical
    decimal grammar (ASCII digits, no leading zero except ``0``, signed 32-bit
    range) shared with the hashing helpers and C#.
    """
    if not isinstance(name, str) or not name.startswith("idef."):
        return None, None, name
    parts = name.split(".", 2)
    if len(parts) != 3:
        return None, None, name
    index = parse_index_token(parts[1])
    if index is None:
        return None, None, name
    rest = parts[2]
    head, separator, inner = rest.partition(".")
    if not head or not ("a" <= head[0] <= "z"):
        # The component after the definition index is either a definition-
        # level group head (lowercase ASCII letters) or a part index.  A
        # digit/punctuation head must be a canonical part token followed by
        # the part's lowercase section fragment.
        part = parse_index_token(head)
        if (part is None or not separator or not inner
                or not ("a" <= inner[0] <= "z")):
            return None, None, name
        return index, part, inner
    return index, None, rest


def section_dtype(name):
    """Expected wire dtype for a known geometry/row section name, or None."""
    if not isinstance(name, str):
        return None
    if name.startswith("idef."):
        index, _part, rest = split_definition_name(name)
        if index is None:
            return None
        return SECTION_DTYPES.get(rest)
    return SECTION_DTYPES.get(name)


def _dtype_problem(label, declared, values, expected):
    if declared is not None and declared != expected:
        return "%s must be %s, not %s" % (
            label, expected, declared if declared else "(missing)"
        )
    actual = value_dtype(values)
    if actual is not UNTYPED and actual != expected:
        return "%s must be %s, not %s" % (label, expected, actual)
    return None


def dtype_problem(label, values, expected, declared=None):
    """Public dtype check: ``None`` when valid, else the classified message."""
    return _dtype_problem(label, declared, values, expected)


def _require_dtype(label, declared, values, expected):
    problem = _dtype_problem(label, declared, values, expected)
    if problem is not None:
        raise ValidationError(problem)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


# ------------------------------------------------------------- numpy fast path

_NUMPY_UNSET = object()
_NUMPY_BACKEND = _NUMPY_UNSET


def numpy_backend():
    """Lazily import numpy for Blender's vectorized apply/geometry paths.

    Core tests and non-Blender callers never trigger the import; the pure
    Python validators remain the reference/fallback for plain sequences.
    """
    global _NUMPY_BACKEND
    if _NUMPY_BACKEND is _NUMPY_UNSET:
        try:
            import numpy as module
        except Exception:
            module = None
        _NUMPY_BACKEND = module
    return _NUMPY_BACKEND


def _fast_view(raw, expected_dtype, np):
    """A flat numpy view of a typed container already checked for dtype.

    ``array.array`` is wrapped with ``np.frombuffer`` without a Python list;
    numpy input keeps its own view. Untyped plain sequences return ``None`` and
    the pure-Python validator handles them.
    """
    if isinstance(raw, np.ndarray):
        try:
            return raw.reshape(-1)
        except Exception:
            return None
    if isinstance(raw, array.array):
        if value_dtype(raw) != expected_dtype:
            return None
        scalar = {
            "f32": np.float32,
            "i32": np.int32,
            "u32": np.uint32,
            "u8": np.uint8,
        }[expected_dtype]
        try:
            return np.frombuffer(raw, dtype=scalar)
        except Exception:
            return None
    if isinstance(raw, (bytes, bytearray, memoryview)):
        if expected_dtype != "u8":
            return None
        try:
            return np.frombuffer(raw, dtype=np.uint8)
        except Exception:
            try:
                return np.asarray(raw, dtype=np.uint8).reshape(-1)
            except Exception:
                return None
    return None


def _fast_section(info, expected_dtype, label, np):
    """Validate a section's dtype on the original container, then view it."""
    if info is None:
        return None
    declared, raw = info
    if _dtype_problem(label, declared, raw, expected_dtype) is not None:
        return None
    return _fast_view(raw, expected_dtype, np)


# One-entry cache of the last validated mesh topology. A hit still compares
# the actual incoming arrays byte-for-byte against the cached copies (after
# their dtype was checked), so mutating or replacing a container revalidates;
# only the repeated valid topology check skips its six face comparisons.
_TOPOLOGY_CACHE = None
_TOPOLOGY_CACHE_MAX_ELEMENTS = 400_000


def _mesh_indices_unique_fast(counts, indices, np):
    """Vectorized equivalent of the mesh repeated-vertex check."""
    face_count = int(counts.size)
    if face_count == 0:
        return True
    first_size = int(counts[0])
    if first_size >= 2 and bool(np.all(counts == first_size)):
        if indices.size != face_count * first_size:
            return False
        faces = indices.reshape(face_count, first_size)
        if first_size == 3:
            return not bool(
                ((faces[:, 0] == faces[:, 1])
                 | (faces[:, 0] == faces[:, 2])
                 | (faces[:, 1] == faces[:, 2])).any()
            )
        if first_size == 4:
            return not bool(
                ((faces[:, 0] == faces[:, 1])
                 | (faces[:, 0] == faces[:, 2])
                 | (faces[:, 0] == faces[:, 3])
                 | (faces[:, 1] == faces[:, 2])
                 | (faces[:, 1] == faces[:, 3])
                 | (faces[:, 2] == faces[:, 3])).any()
            )
        ordered = np.sort(faces, axis=1)
        return not bool(np.any(ordered[:, 1:] == ordered[:, :-1]))

    try:
        offsets = np.empty(face_count + 1, dtype=np.int64)
        offsets[0] = 0
        offsets[1:] = np.cumsum(counts, dtype=np.int64)
    except Exception:
        return False
    if int(offsets[-1]) != int(indices.size):
        return False
    duplicates = np.zeros(face_count, dtype=bool)
    try:
        sizes = np.unique(counts)
    except Exception:
        return False
    for raw_size in sizes:
        size = int(raw_size)
        if size <= 0:
            return False
        faces = np.flatnonzero(counts == raw_size)
        if faces.size == 0:
            continue
        starts = offsets[faces]
        positions = starts[:, None] + np.arange(size, dtype=np.int64)
        try:
            values = indices[positions]
        except Exception:
            return False
        if size <= 4:
            bad = np.zeros(faces.size, dtype=bool)
            for a in range(size):
                for b in range(a + 1, size):
                    bad |= (values[:, a] == values[:, b])
        else:
            ordered = np.sort(values, axis=1)
            bad = np.any(ordered[:, 1:] == ordered[:, :-1], axis=1)
        duplicates[faces[bad]] = True
    return not bool(duplicates.any())


def _mesh_topology_fast_ok(counts, indices, vertex_count, np):
    """Whether counts/indices describe a valid topology (same rules as pure).

    A repeated identical topology (the token fast path sends the same
    counts/indices every frame) is verified by an exact array comparison
    against the last validated copies instead of recomputing the checks; any
    value change falls through to the full vectorized validation.
    """
    global _TOPOLOGY_CACHE
    cached = _TOPOLOGY_CACHE
    if (
        cached is not None
        and cached[0] == vertex_count
        and cached[1].shape == counts.shape
        and cached[2].shape == indices.shape
        and np.array_equal(cached[1], counts)
        and np.array_equal(cached[2], indices)
    ):
        return True
    if counts.size:
        if bool(((counts < 3) | (counts > _INT_MAX)).any()):
            return False
        try:
            total = int(counts.sum(dtype=np.uint64))
        except Exception:
            return False
    else:
        total = 0
    if total != int(indices.size):
        return False
    if indices.size and bool((indices >= vertex_count).any()):
        return False
    if not _mesh_indices_unique_fast(counts, indices, np):
        return False
    if int(counts.size) + int(indices.size) <= _TOPOLOGY_CACHE_MAX_ELEMENTS:
        _TOPOLOGY_CACHE = (
            vertex_count,
            np.array(counts, copy=True),
            np.array(indices, copy=True),
        )
    return True


def _mesh_group_fast_ok(scope, key, group, np):
    """Whether a mesh/subd group is definitely valid (same rules as pure).

    Returns False for any unhandled container, structural mismatch or failed
    check so the pure-Python validator raises the exact reference error.
    """
    prefix = group + "."
    keys = _MESH_KEYS if group == "mesh" else _SUBD_KEYS
    present = {}
    for name in keys:
        info = _take(scope, key, prefix + name)
        if info is not None:
            present[name] = info
    if not present:
        return True
    for name in ("verts", "face_counts", "face_indices"):
        if name not in present:
            return False

    verts = _fast_section(present["verts"], "f32",
                          _full_name(key, prefix + "verts"), np)
    counts = _fast_section(present["face_counts"], "u32",
                           _full_name(key, prefix + "face_counts"), np)
    indices = _fast_section(present["face_indices"], "u32",
                            _full_name(key, prefix + "face_indices"), np)
    if verts is None or counts is None or indices is None:
        return False
    if verts.size % 3 != 0:
        return False
    vertex_count = int(verts.size) // 3
    if not _mesh_topology_fast_ok(counts, indices, vertex_count, np):
        return False

    if group == "mesh" and "colors" in present:
        colors_name = _full_name(key, prefix + "colors")
        colors = _fast_section(present["colors"], "u8", colors_name, np)
        if colors is None:
            return False
        if colors.size % 4 != 0 or colors.size // 4 != vertex_count:
            return False

    edges_info = present.get("crease_edges")
    values_info = present.get("crease_values")
    if (edges_info is None) != (values_info is None):
        return False
    if edges_info is not None:
        edges = _fast_section(edges_info, "u32",
                              _full_name(key, prefix + "crease_edges"), np)
        values = _fast_section(values_info, "f32",
                               _full_name(key, prefix + "crease_values"), np)
        if edges is None or values is None:
            return False
        if edges.size % 2 != 0 or values.size != edges.size // 2:
            return False
    return True


# ------------------------------------------------------------- frame tables

def _normalize_sections(sections, section_table=None):
    """Yield ``(name, declared_dtype, values)`` from mappings or triples."""
    table_dtypes = {}
    if isinstance(section_table, dict):
        for name, dtype in section_table.items():
            table_dtypes[name] = dtype
    elif isinstance(section_table, (list, tuple)):
        for entry in section_table:
            if isinstance(entry, dict):
                name = entry.get("name")
                dtype = entry.get("dtype")
                if isinstance(name, str):
                    table_dtypes[name] = dtype
    if hasattr(sections, "items"):
        for name, values in sections.items():
            if not isinstance(name, str) or not name:
                raise ValidationError("section name must be a non-empty string")
            if values is None:
                raise ValidationError("section %r has no values" % (name,))
            declared = table_dtypes.get(name)
            yield name, declared, values
        return
    if not isinstance(sections, (list, tuple)):
        raise ValidationError("sections must be a mapping or a list of triples")
    seen = set()
    for index, item in enumerate(sections):
        if isinstance(item, dict):
            name, dtype, values = item.get("name"), item.get("dtype"), item.get("values")
        elif isinstance(item, (tuple, list)) and len(item) == 3:
            name, dtype, values = item
        else:
            raise ValidationError(
                "section %d must be a (name, dtype, array) triple" % (index,)
            )
        if not isinstance(name, str) or not name:
            raise ValidationError(
                "section %d name must be a non-empty string" % (index,)
            )
        if not isinstance(dtype, str) or dtype not in DTYPE_FORMATS:
            raise ValidationError(
                "section %r has unknown dtype %r" % (name, dtype)
            )
        if name in seen:
            raise ValidationError("duplicate section name %r" % (name,))
        seen.add(name)
        if values is None:
            raise ValidationError("section %r has no values" % (name,))
        yield name, dtype, values


def validate_header_sections(header, sections):
    """Check a decoded header's section table against the protocol schema.

    The codec already checked the table's structure and payload extents; this
    checks that a known section's declared dtype is the protocol-required one.
    Attribute sections are checked when their descriptor is validated.
    """
    if not isinstance(header, dict):
        return
    table = header.get("sections")
    if not isinstance(table, (list, tuple)):
        return
    for entry in table:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        relative = name
        if isinstance(name, str) and name.startswith("idef."):
            index, _part, rest = split_definition_name(name)
            if index is None:
                raise ValidationError(
                    "section %r does not parse as a definition section" % (name,)
                )
            relative = rest
        expected = section_dtype(name)
        if expected is None:
            continue
        # Row pairs are all-or-nothing by design: a wrong dtype is reported
        # and drops every row (validate_row_pair), not a frame-wide error.
        if isinstance(relative, str) and relative.startswith("inst."):
            continue
        dtype = entry.get("dtype")
        if dtype != expected:
            raise ValidationError(
                "%s must be %s, not %s"
                % (name, expected, dtype if dtype else "(missing)")
            )


# ----------------------------------------------------------- geometry group

def _scope_of(name):
    if isinstance(name, str) and name.startswith("idef."):
        index, part, rest = split_definition_name(name)
        if index is None:
            raise ValidationError(
                "section %r does not parse as a definition section" % (name,)
            )
        return (index, part), rest
    return (None, None), name


def _scope_label(key):
    index, part = key
    if index is None:
        return ""
    if part is None:
        return "idef.%d." % index
    return "idef.%d.%d." % (index, part)


def _full_name(key, relative):
    label = _scope_label(key)
    return label + relative


def _take(scope, key, relative):
    # ``scope`` is already the relative-name map for one definition/part or
    # the base scope; the full name is only used for diagnostics.
    return scope.get(relative)


def _validate_mesh_group(scope, key, group):
    prefix = group + "."
    keys = _MESH_KEYS if group == "mesh" else _SUBD_KEYS
    present = [
        name for name in keys
        if _take(scope, key, prefix + name) is not None
    ]
    if not present:
        return
    required = ("verts", "face_counts", "face_indices")
    missing = [prefix + name for name in required
               if _take(scope, key, prefix + name) is None]
    if missing:
        raise ValidationError(
            "%s group is incomplete: %s missing"
            % (group, ", ".join(_full_name(key, name) for name in missing))
        )

    verts_name = _full_name(key, prefix + "verts")
    counts_name = _full_name(key, prefix + "face_counts")
    indices_name = _full_name(key, prefix + "face_indices")

    verts_decl, verts = _take(scope, key, prefix + "verts")
    _require_dtype(verts_name, verts_decl, verts, "f32")
    verts_len = element_count(verts)
    if verts_len % 3 != 0:
        raise ValidationError(
            "%s has %d floats; positions are xyz triples" % (verts_name, verts_len)
        )
    vertex_count = verts_len // 3

    counts_decl, counts_raw = _take(scope, key, prefix + "face_counts")
    _require_dtype(counts_name, counts_decl, counts_raw, "u32")
    counts = flat_values(counts_raw)
    sizes = []
    total = 0
    for face, raw in enumerate(counts):
        if not _is_int(raw) or raw < 0 or raw > _UINT_MAX:
            raise ValidationError(
                "%s[%d] is not a non-negative 32-bit integer: %r"
                % (counts_name, face, raw)
            )
        if raw < 3:
            raise ValidationError(
                "%s[%d] is %d; faces need at least 3 vertices"
                % (counts_name, face, raw)
            )
        if raw > _INT_MAX:
            raise ValidationError(
                "%s[%d] is %d, above the supported vertex count"
                % (counts_name, face, raw)
            )
        sizes.append(int(raw))
        total += int(raw)

    indices_decl, indices_raw = _take(scope, key, prefix + "face_indices")
    _require_dtype(indices_name, indices_decl, indices_raw, "u32")
    indices = flat_values(indices_raw)
    if total != len(indices):
        raise ValidationError(
            "%s sums to %d vertex references but %s carries %d"
            % (counts_name, total, indices_name, len(indices))
        )
    for position, raw in enumerate(indices):
        if not _is_int(raw) or raw < 0 or raw > _UINT_MAX:
            raise ValidationError(
                "%s[%d] is not a non-negative 32-bit integer: %r"
                % (indices_name, position, raw)
            )
        if raw >= vertex_count:
            raise ValidationError(
                "%s[%d] is %d but the mesh has %d vertices"
                % (indices_name, position, raw, vertex_count)
            )
    # A face that names one vertex twice is degenerate; C# rejects it here so
    # construction never has to catch a native exception.
    face_start = 0
    for face, size in enumerate(sizes):
        if size <= 4:
            for a in range(size):
                va = indices[face_start + a]
                for b in range(a + 1, size):
                    if va == indices[face_start + b]:
                        raise ValidationError(
                            "%s[%d] repeats vertex %d" % (counts_name, face, va)
                        )
        else:
            seen = set()
            for k in range(size):
                value = indices[face_start + k]
                if value in seen:
                    raise ValidationError(
                        "%s[%d] repeats vertex %d" % (counts_name, face, value)
                    )
                seen.add(value)
        face_start += size

    if group == "mesh":
        colors_info = _take(scope, key, prefix + "colors")
        if colors_info is not None:
            colors_decl, colors = colors_info
            colors_name = _full_name(key, prefix + "colors")
            _require_dtype(colors_name, colors_decl, colors, "u8")
            colors_len = element_count(colors)
            if colors_len % 4 != 0:
                raise ValidationError(
                    "%s length %d is not a whole number of RGBA entries"
                    % (colors_name, colors_len)
                )
            if colors_len // 4 != vertex_count:
                raise ValidationError(
                    "%s has %d entries for %d vertices"
                    % (colors_name, colors_len // 4, vertex_count)
                )

    edges_info = _take(scope, key, prefix + "crease_edges")
    values_info = _take(scope, key, prefix + "crease_values")
    if (edges_info is None) != (values_info is None):
        missing = (prefix + "crease_edges") if edges_info is None else (prefix + "crease_values")
        raise ValidationError(
            "%s and %s must be sent together"
            % (_full_name(key, prefix + "crease_edges"),
               _full_name(key, prefix + "crease_values"))
        )
    if edges_info is not None:
        edges_name = _full_name(key, prefix + "crease_edges")
        values_name = _full_name(key, prefix + "crease_values")
        edges_decl, edges = edges_info
        values_decl, values = values_info
        _require_dtype(edges_name, edges_decl, edges, "u32")
        _require_dtype(values_name, values_decl, values, "f32")
        edge_len = element_count(edges)
        if edge_len % 2 != 0:
            raise ValidationError(
                "%s length %d is not a whole number of vertex pairs"
                % (edges_name, edge_len)
            )
        pair_count = edge_len // 2
        value_count = element_count(values)
        if value_count != pair_count:
            raise ValidationError(
                "%s has %d entries for %d edges"
                % (values_name, value_count, pair_count)
            )


def _validate_curves_group(scope, key):
    prefix = "crv."
    if not any(_take(scope, key, prefix + name) is not None for name in _CRV_KEYS):
        return
    points_info = _take(scope, key, prefix + "points")
    counts_info = _take(scope, key, prefix + "counts")
    if points_info is None or counts_info is None:
        missing = prefix + ("points" if points_info is None else "counts")
        raise ValidationError(
            "curve group is incomplete: %s is missing" % _full_name(key, missing)
        )
    points_name = _full_name(key, prefix + "points")
    counts_name = _full_name(key, prefix + "counts")
    points_decl, points_raw = points_info
    counts_decl, counts_raw = counts_info
    _require_dtype(points_name, points_decl, points_raw, "f32")
    points_len = element_count(points_raw)
    if points_len % 4 != 0:
        raise ValidationError(
            "%s has %d floats; each curve point is xyz plus weight"
            % (points_name, points_len)
        )
    point_count = points_len // 4
    _require_dtype(counts_name, counts_decl, counts_raw, "u32")
    counts = flat_values(counts_raw)
    for position, raw in enumerate(counts):
        if not _is_int(raw) or raw < 0 or raw > _UINT_MAX:
            raise ValidationError(
                "%s[%d] is not a non-negative 32-bit integer: %r"
                % (counts_name, position, raw)
            )
    n_curves = len(counts)

    arrays = {}
    for name in ("types", "orders", "knots_mode", "cyclic"):
        info = _take(scope, key, prefix + name)
        full = _full_name(key, prefix + name)
        if info is None:
            if n_curves == 0:
                arrays[name] = []
                continue
            raise ValidationError(
                "%s is missing for %d curves" % (full, n_curves)
            )
        declared, raw = info
        _require_dtype(full, declared, raw, "u8")
        values = flat_values(raw)
        if len(values) != n_curves:
            raise ValidationError(
                "%s has %d entries for %d curves" % (full, len(values), n_curves)
            )
        arrays[name] = values

    total = 0
    for raw in counts:
        total += int(raw)
    if total != point_count:
        raise ValidationError(
            "%s sums to %d points but %s carries %d"
            % (counts_name, total, points_name, point_count)
        )

    points = flat_values(points_raw)
    types = arrays["types"]
    orders = arrays["orders"]
    modes = arrays["knots_mode"]
    cyclic = arrays["cyclic"]
    at = 0
    for index, raw_count in enumerate(counts):
        count = int(raw_count)
        if count < 2:
            raise ValidationError(
                "curve %d has %d points; at least 2 are required" % (index, count)
            )
        if count > _INT_MAX:
            raise ValidationError(
                "curve %d has %d points, above the supported count" % (index, count)
            )
        type_value = int(types[index])
        mode = int(modes[index])
        order = int(orders[index])
        cyc = int(cyclic[index])
        if type_value > 2:
            raise ValidationError("curve %d has type %d" % (index, type_value))
        if mode > 2:
            raise ValidationError("curve %d has knot mode %d" % (index, mode))
        if cyc > 1:
            raise ValidationError("curve %d cyclic flag is %d" % (index, cyc))
        bezier = type_value == 1 or (type_value == 2 and mode == 2)
        if bezier:
            if count < 4 or (count - 1) % 3 != 0:
                raise ValidationError(
                    "curve %d is a Bezier net with %d points; expected 3k+1"
                    % (index, count)
                )
        elif type_value == 2:
            if order < 2 or order > 6:
                raise ValidationError(
                    "curve %d NURBS order is %d; expected 2..6"
                    % (index, order)
                )
            if order > count:
                raise ValidationError(
                    "curve %d NURBS order %d exceeds its %d control points"
                    % (index, order, count)
                )
        for k in range(count):
            weight = points[(at + k) * 4 + 3]
            if not isinstance(weight, (int, float)) or not math.isfinite(weight) or not weight > 0.0:
                raise ValidationError(
                    "curve %d point %d has weight %r; weights must be finite and positive"
                    % (index, k, weight)
                )
        at += count


def _validate_points_group(scope, key):
    prefix = "pts."
    if not any(_take(scope, key, prefix + name) is not None for name in _PTS_KEYS):
        return
    positions_info = _take(scope, key, prefix + "positions")
    positions_name = _full_name(key, prefix + "positions")
    if positions_info is None:
        raise ValidationError(
            "point group is incomplete: %s is missing" % positions_name
        )
    positions_decl, positions = positions_info
    _require_dtype(positions_name, positions_decl, positions, "f32")
    positions_len = element_count(positions)
    if positions_len % 3 != 0:
        raise ValidationError("%s must be N x 3 floats" % positions_name)
    point_count = positions_len // 3

    radii_info = _take(scope, key, prefix + "radii")
    if radii_info is not None:
        radii_name = _full_name(key, prefix + "radii")
        radii_decl, radii = radii_info
        _require_dtype(radii_name, radii_decl, radii, "f32")
        radius_count = element_count(radii)
        if radius_count != point_count:
            raise ValidationError(
                "%s has %d entries for %d points"
                % (radii_name, radius_count, point_count)
            )

    colors_info = _take(scope, key, prefix + "colors")
    if colors_info is not None:
        colors_name = _full_name(key, prefix + "colors")
        colors_decl, colors = colors_info
        _require_dtype(colors_name, colors_decl, colors, "u8")
        colors_len = element_count(colors)
        if colors_len % 4 != 0:
            raise ValidationError(
                "%s length %d is not a whole number of RGBA entries"
                % (colors_name, colors_len)
            )
        if colors_len // 4 != point_count:
            raise ValidationError(
                "%s has %d entries for %d points"
                % (colors_name, colors_len // 4, point_count)
            )


def validate_sections(sections, section_table=None, vectorized=False):
    """Validate every recognized geometry section; return ``name -> values``.

    ``sections`` is either a mapping (decoded frame or internal dict) or a list
    of ``(name, dtype, values)`` triples.  Known sections must carry their
    protocol dtype and satisfy their group's shape/count rules; unknown
    additive section names are ignored.  Instance row sections are validated by
    :func:`validate_row_pair` (a bad pair drops all rows rather than rejecting
    the unrelated geometry), and attribute sections by the descriptor checks.

    With ``vectorized=True`` (Blender's apply/geometry paths), mesh/subd
    sections on typed numpy or ``array.array`` containers take a bulk numpy
    predicate; any failure or plain sequence falls through to the reference
    pure-Python validator so error selection and messages are identical. The
    smaller curve and point groups always use the reference validator.
    """
    scopes = {}
    by_name = {}
    for name, declared, values in _normalize_sections(sections, section_table):
        by_name[name] = values
        key, relative = _scope_of(name)
        scopes.setdefault(key, {})[relative] = (declared, values)
    np = numpy_backend() if vectorized else None
    for key, scope in scopes.items():
        for group in ("mesh", "subd"):
            if np is None or not _mesh_group_fast_ok(scope, key, group, np):
                _validate_mesh_group(scope, key, group)
        _validate_curves_group(scope, key)
        _validate_points_group(scope, key)
    return by_name


def index_sections(sections):
    """Index already-validated sections by name without re-validating them."""
    if hasattr(sections, "items"):
        return dict(sections)
    return {entry[0]: entry[2] for entry in sections}


# ------------------------------------------------------------- instance rows

def validate_row_pair(refs, mats, ref_name="inst.ref_def",
                      mat_name="inst.transforms",
                      ref_dtype=None, mat_dtype=None):
    """Validate one instance row pair.  Returns ``(count, problem)``.

    Both halves are all-or-nothing: a dtype/shape/length mismatch returns a
    problem (the caller reports it and drops *every* row).  A matching empty
    pair returns ``(0, None)``.
    """
    if refs is None:
        return 0, "%s is missing" % ref_name
    if mats is None:
        return 0, "%s is missing" % mat_name
    problem = _dtype_problem(ref_name, ref_dtype, refs, "u32")
    if problem is not None:
        return 0, problem
    problem = _dtype_problem(mat_name, mat_dtype, mats, "f32")
    if problem is not None:
        return 0, problem
    mats_count = element_count(mats)
    if mats_count % 16 != 0:
        return 0, (
            "%s holds %d entries; each row is 16 f32 values"
            % (mat_name, mats_count)
        )
    rows = mats_count // 16
    ref_count = element_count(refs)
    if ref_count != rows:
        return 0, (
            "%d definition indices for %d transform row(s)"
            % (ref_count, rows)
        )
    return rows, None


# ------------------------------------------------------------ attributes

def descriptor_fields(descriptor):
    """Read one attribute descriptor; returns ``(fields, problem)``.

    Mirrors C# ``AttributeStore.ReadDescriptor`` / ``SelectDescriptor`` and
    ``DefinitionBuilder.ValidateDescriptors`` field rules.  ``problem`` is a
    note for a malformed descriptor (the caller skips it, matching C#).
    """
    if not isinstance(descriptor, dict):
        return None, "descriptor is not an object"
    fields = {"descriptor": descriptor}
    problem = _required_string(descriptor, "group", fields, "group")
    if problem is not None:
        return None, problem
    group = fields["group"]

    definition = -1
    raw_definition = descriptor.get("definition")
    if raw_definition is not None:
        if not _is_int(raw_definition) or raw_definition < 0:
            return None, "definition must be a non-negative integer"
        definition = raw_definition
    fields["definition"] = definition

    has_part = "part" in descriptor
    part = -1
    if has_part:
        raw_part = descriptor.get("part")
        if not _is_int(raw_part) or raw_part < 0:
            return None, "part must be a non-negative integer"
        part = raw_part
    fields["has_part"] = has_part
    fields["part"] = part
    if has_part and definition < 0:
        return None, "part %d has no definition" % part

    problem = _required_string(descriptor, "name", fields, "name")
    if problem is not None:
        return None, problem
    problem = _required_string(descriptor, "type", fields, "type")
    if problem is not None:
        return None, problem
    if fields["type"] not in WIRE_TYPES:
        return None, "unknown attribute type " + fields["type"]
    problem = _required_string(descriptor, "domain", fields, "domain")
    if problem is not None:
        return None, problem
    problem = _required_string(descriptor, "section", fields, "section")
    if problem is not None:
        return None, problem

    offsets = None
    if "offsets" in descriptor and descriptor.get("offsets") is not None:
        raw_offsets = descriptor.get("offsets")
        if not isinstance(raw_offsets, str) or not raw_offsets:
            return None, "offsets must be a non-empty string"
        offsets = raw_offsets
    fields["offsets"] = offsets

    raw_count = descriptor.get("count")
    if "count" not in descriptor or raw_count is None:
        return None, "count is missing"
    if not _is_int(raw_count) or raw_count < 0:
        return None, "count must be a non-negative integer"
    fields["count"] = raw_count

    components = WIRE_TYPES[fields["type"]][1]
    has_components = False
    if "components" in descriptor and descriptor.get("components") is not None:
        raw_components = descriptor.get("components")
        if (not _is_int(raw_components) or raw_components <= 0
                or raw_components > _INT_MAX):
            return None, "components must be a positive integer"
        components = raw_components
        has_components = True
    fields["components"] = components
    fields["has_components"] = has_components

    domains = ATTRIBUTE_DOMAINS.get(group)
    if domains is None:
        return None, "unsupported attribute group " + group
    if fields["domain"] not in domains:
        return None, "\"%s\" is not a %s attribute domain" % (
            fields["domain"], _DOMAIN_DESCRIPTION[group]
        )
    expected_components = WIRE_TYPES[fields["type"]][1]
    if has_components and fields["components"] != expected_components:
        fields["components"] = expected_components
        return None, "components must be %d, not %d" % (
            expected_components, descriptor.get("components")
        )
    fields["components"] = expected_components
    return fields, None


def _required_string(descriptor, key, fields, field_name):
    raw = descriptor.get(key)
    if raw is None:
        return "%s is missing" % key
    if not isinstance(raw, str) or not raw:
        return "%s must be a non-empty string" % key
    fields[field_name] = raw
    return None


def _raw_bytes(values):
    if isinstance(values, (bytes, bytearray, memoryview)):
        return bytes(values)
    data = flat_values(values)
    out = bytearray(len(data))
    for index, value in enumerate(data):
        if not _is_int(value) or value < 0 or value > 255:
            raise ValidationError("value %r at index %d is not a u8 byte"
                                  % (value, index))
        out[index] = value
    return bytes(out)


def decode_strings(values, offsets):
    """Split concatenated UTF-8 bytes by u32 lengths; returns ``(strings, problem)``.

    ``strings`` are bytes (Blender stores bytes in STRING attributes); the
    decode is strict UTF-8 so invalid bytes are rejected like C#.  ``offsets``
    of ``None`` is legal only for empty values.
    """
    problem_dtype = _dtype_problem("STRING values", None, values, "u8")
    if problem_dtype is not None:
        return None, problem_dtype
    try:
        raw = _raw_bytes(values)
    except ValidationError as exc:
        return None, str(exc)
    if offsets is None:
        return None, "STRING values have no offsets section"
    problem_offsets = _dtype_problem("STRING offsets", None, offsets, "u32")
    if problem_offsets is not None:
        return None, problem_offsets
    lengths = flat_values(offsets)
    strings = []
    at = 0
    for index, length in enumerate(lengths):
        if not _is_int(length) or length < 0:
            return None, "length %r at offset %d is not a non-negative integer" % (
                length, at
            )
        if length > _INT_MAX:
            return None, "length %d at offset %d exceeds int.MaxValue" % (
                length, at
            )
        if length > len(raw) - at:
            return None, (
                "length %d at offset %d runs past the %d value bytes"
                % (length, at, len(raw))
            )
        chunk = raw[at:at + length]
        try:
            chunk.decode("utf-8")
        except UnicodeDecodeError:
            return None, "string %d at offset %d is not valid UTF-8" % (index, at)
        strings.append(chunk)
        at += length
    if at != len(raw):
        return None, "offsets cover %d of %d value bytes" % (at, len(raw))
    return strings, None


def check_attribute_values(fields, values, offsets, declared=None,
                           offsets_declared=None, target_length=None,
                           target_label=None):
    """Validate one descriptor's section values against its fields.

    Returns ``(problem, count)`` where ``count`` is the decoded element count
    when valid.  Mirrors C# ``AttributeStore.DecodeValues``: dtype, component
    count, section length and STRING offsets/lengths/UTF-8.
    """
    if values is None:
        return "section %s is missing" % fields["section"], None
    expected_dtype = WIRE_TYPES[fields["type"]][0]
    components = WIRE_TYPES[fields["type"]][1]
    if fields["has_components"] and fields["components"] != components:
        return "components must be %d, not %d" % (
            components, fields["components"]
        ), None

    if fields["type"] == "STRING":
        problem = _dtype_problem(fields["section"], declared, values, "u8")
        if problem is not None:
            return problem, None
        if not fields.get("offsets"):
            return "STRING values have no offsets section", None
        if offsets is None:
            return "offsets section %s is missing" % fields["offsets"], None
        problem = _dtype_problem(fields["offsets"], offsets_declared,
                                 offsets, "u32")
        if problem is not None:
            return problem, None
        strings, problem = decode_strings(values, offsets)
        if problem is not None:
            return problem, None
        if fields["count"] != len(strings):
            return "count %d does not match %d strings" % (
                fields["count"], len(strings)
            ), None
        if target_length is not None and len(strings) != target_length:
            label = target_label or "target"
            return "%d strings for %d %s elements" % (
                len(strings), target_length, label
            ), None
        return None, len(strings)

    problem = _dtype_problem(fields["section"], declared, values,
                             expected_dtype)
    if problem is not None:
        return problem, None
    length = element_count(values)
    expected = fields["count"] * components
    if length != expected:
        return "count %d does not match %d values (%d per element)" % (
            fields["count"], length, components
        ), None
    if target_length is not None and fields["count"] != target_length:
        label = target_label or "target"
        return "%d values for %d %s elements" % (
            fields["count"], target_length, label
        ), None
    return None, fields["count"]


def descriptor_target_problem(descriptor, position, table):
    """Structural definition/part/section/offsets target validation.

    Raises :class:`ValidationError` (a bad frame) for a descriptor whose
    definition or part does not resolve, or whose section/offsets namespace
    does not match that definition/part.  This is the frame-level rule in
    protocol §5.2; malformed *fields* inside a correctly targeted descriptor
    are skipped with a note instead (matching C#).
    """
    if not isinstance(descriptor, dict):
        raise ValidationError(
            "attribute descriptor %d is not an object" % position
        )
    definition = descriptor.get("definition")
    part = descriptor.get("part")
    if definition is None:
        if part is not None:
            raise ValidationError(
                "attribute descriptor %d has a part but no definition" % position
            )
        section = descriptor.get("section")
        if isinstance(section, str) and section.startswith("idef."):
            raise ValidationError(
                "attribute descriptor %d names definition section %r without "
                "a definition index" % (position, section)
            )
        offsets = descriptor.get("offsets")
        if isinstance(offsets, str) and offsets.startswith("idef."):
            raise ValidationError(
                "attribute descriptor %d names definition offsets %r without "
                "a definition index" % (position, offsets)
            )
        return None
    if (
        isinstance(definition, bool)
        or not isinstance(definition, int)
        or definition not in table
    ):
        raise ValidationError(
            "attribute descriptor %d names definition %r outside the table"
            % (position, definition)
        )
    parts = table[definition]
    if parts == 1:
        if part is not None:
            raise ValidationError(
                "attribute descriptor %d has a part on single-part definition %d"
                % (position, definition)
            )
    elif (
        isinstance(part, bool)
        or not isinstance(part, int)
        or part < 0
        or part >= parts
    ):
        raise ValidationError(
            "attribute descriptor %d names part %r outside 0..%d"
            % (position, part, parts - 1)
        )
    section = descriptor.get("section")
    if not isinstance(section, str):
        raise ValidationError(
            "attribute descriptor %d has no section name" % position
        )
    index, section_part, rest = split_definition_name(section)
    expected_part = None if parts == 1 else part
    head = rest.split(".", 1)[0] if isinstance(rest, str) else ""
    if (index != definition or section_part != expected_part
            or head != "attr"):
        raise ValidationError(
            "attribute descriptor %d section %r does not match definition %d part %r"
            % (position, section, definition, expected_part)
        )
    offsets = descriptor.get("offsets")
    if offsets is not None:
        offset_index, offset_part, offset_rest = split_definition_name(offsets)
        offset_head = (
            offset_rest.split(".", 1)[0] if isinstance(offset_rest, str) else ""
        )
        if (offset_index != definition or offset_part != expected_part
                or offset_head != "attr"):
            raise ValidationError(
                "attribute descriptor %d offsets %r do not match its definition/part"
                % (position, offsets)
            )
    return None


def _scope_prefix_for_descriptor(definition, part, table):
    if definition is None:
        return ""
    parts = table.get(definition, 1)
    if parts == 1:
        return "idef.%d." % definition
    return "idef.%d.%d." % (definition, part)


def _mesh_edge_count_numpy(counts_raw, indices_raw, np):
    """Unique undirected edges of a uniform-face mesh, or None for fallback."""
    if value_dtype(counts_raw) != "u32" or value_dtype(indices_raw) != "u32":
        return None
    counts = _fast_view(counts_raw, "u32", np)
    indices = _fast_view(indices_raw, "u32", np)
    if counts is None or indices is None:
        return None
    face_count = int(counts.size)
    if face_count == 0:
        return 0
    size = int(counts[0])
    if size < 2 or not bool(np.all(counts == size)):
        return None
    if int(indices.size) != face_count * size:
        return None
    faces = indices.reshape(face_count, size)
    parts = []
    for column in range(size):
        left = faces[:, column]
        right = faces[:, (column + 1) % size]
        low = np.minimum(left, right).astype(np.uint64)
        high = np.maximum(left, right).astype(np.uint64)
        parts.append((low << np.uint64(32)) | high)
    keys = parts[0] if len(parts) == 1 else np.concatenate(parts)
    return int(np.unique(keys).size)


def _mesh_domain_length(by_name, prefix, group, domain):
    verts = by_name.get(prefix + group + ".verts")
    counts_raw = by_name.get(prefix + group + ".face_counts")
    indices_raw = by_name.get(prefix + group + ".face_indices")
    if verts is None or counts_raw is None or indices_raw is None:
        return 0
    if domain == "POINT":
        return element_count(verts) // 3
    if domain == "FACE":
        return element_count(counts_raw)
    if domain == "CORNER":
        return element_count(indices_raw)
    if domain == "EDGE":
        np = numpy_backend()
        if np is not None:
            count = _mesh_edge_count_numpy(counts_raw, indices_raw, np)
            if count is not None:
                return count
        counts = flat_values(counts_raw)
        indices = flat_values(indices_raw)
        edges = set()
        at = 0
        for raw_count in counts:
            size = int(raw_count)
            if size >= 2:
                first = indices[at]
                previous = first
                for k in range(1, size):
                    current = indices[at + k]
                    edges.add(
                        (previous, current)
                        if previous <= current
                        else (current, previous)
                    )
                    previous = current
                edges.add(
                    (previous, first)
                    if previous <= first
                    else (first, previous)
                )
            at += size
        return len(edges)
    return 0


def attribute_target_length(group, domain, definition, part, table, by_name):
    """Element count of a descriptor's target domain, or 0 when absent."""
    prefix = _scope_prefix_for_descriptor(definition, part, table)
    by_scope = {}
    for name, values in by_name.items():
        if not name.startswith(prefix):
            continue
        rest = name[len(prefix):]
        if "." in rest and rest.split(".", 1)[0].isdigit():
            continue
        by_scope[rest] = values
    if group in ("mesh", "subd"):
        # Match the documented selection: a complete mesh wins over subd, but
        # the descriptor names its own group explicitly; validate that group's
        # lengths when present.
        return _mesh_domain_length(by_scope, "", group, domain)
    if group == "pts":
        positions = by_scope.get("pts.positions")
        if domain != "POINT" or positions is None:
            return 0
        return element_count(positions) // 3
    if group == "crv":
        counts_raw = by_scope.get("crv.counts")
        if counts_raw is None:
            return 0
        if domain in ("CURVE", "EDGE"):
            return element_count(counts_raw)
        if domain in ("POINT", "CURVE_POINT"):
            return sum(int(value) for value in flat_values(counts_raw))
        return 0
    return 0


def validate_frame_descriptors(attributes, table, sections,
                               section_table=None, note=None):
    """Validate a frame's attribute descriptors.

    Structural definition/part/section target errors raise
    :class:`ValidationError` (bad_frame).  Malformed descriptor fields or data
    are reported through ``note`` and skipped (matching C#'s note-and-skip
    policy), while every valid descriptor is returned for the apply plan.
    """
    if attributes is None:
        return []
    if not isinstance(attributes, list):
        raise ValidationError("attributes is not an array")
    by_name = {}
    declared = {}
    for name, dtype, values in _normalize_sections(sections, section_table):
        by_name[name] = values
        declared[name] = dtype
    target_cache = {}
    valid = []
    for position, descriptor in enumerate(attributes):
        descriptor_target_problem(descriptor, position, table)
        fields, problem = descriptor_fields(descriptor)
        if problem is not None:
            if note is not None:
                note("attribute %s: %s" % (_descriptor_label(descriptor), problem))
            continue
        section_name = fields["section"]
        values = by_name.get(section_name)
        offsets_name = fields.get("offsets")
        offsets = by_name.get(offsets_name) if offsets_name else None
        if values is None:
            problem = "section %s is missing" % section_name
        else:
            definition = fields["definition"] if fields["definition"] >= 0 else None
            part = fields["part"] if fields["has_part"] else None
            target_key = (fields["group"], fields["domain"], definition, part)
            if target_key not in target_cache:
                target_cache[target_key] = attribute_target_length(
                    fields["group"], fields["domain"], definition, part,
                    table, by_name,
                )
            target = target_cache[target_key]
            problem, _count = check_attribute_values(
                fields, values, offsets,
                declared=declared.get(section_name),
                offsets_declared=declared.get(offsets_name) if offsets_name else None,
                target_length=target,
                target_label=(fields["domain"] or "").lower(),
            )
        if problem is not None:
            if note is not None:
                note("attribute %s: %s" % (fields["name"], problem))
            continue
        valid.append(descriptor)
    return valid


def validate_material_indices(descriptors, table, sections,
                              section_table=None, note=None):
    """Validate a frame's ``material_indices`` descriptor list (protocol §5.3).

    Structural namespace/target problems raise :class:`ValidationError`.
    Malformed individual descriptors or data are noted and skipped, matching
    :func:`validate_frame_descriptors`.
    """
    if descriptors is None:
        return []
    if not isinstance(descriptors, list):
        raise ValidationError("material_indices is not an array")
    from ..core.objects import MetadataError, validate_material_indices as _validate

    definition_list = [{"parts": table.get(index, 1)} for index in range(
        (max(table) + 1) if table else 0
    )]
    try:
        valid = _validate(descriptors, definitions=definition_list, note=note)
    except MetadataError as exc:
        raise ValidationError(str(exc))
    by_name = {}
    declared = {}
    for name, dtype, values in _normalize_sections(sections, section_table):
        by_name[name] = values
        declared[name] = dtype
    result = []
    for descriptor in valid:
        section_name = descriptor.get("section")
        values = by_name.get(section_name)
        if values is None:
            if note is not None:
                note("material index descriptor %s is missing" % section_name)
            continue
        problem = _dtype_problem(
            section_name, declared.get(section_name), values, "u32"
        )
        if problem is None:
            count = descriptor.get("count")
            if element_count(values) != count:
                problem = "count %d does not match %d values" % (
                    count, element_count(values)
                )
        if problem is None:
            definition = descriptor.get("definition")
            part = descriptor.get("part")
            target = attribute_target_length(
                descriptor.get("group"), descriptor.get("domain"),
                definition, part, table, by_name,
            )
            if element_count(values) != target:
                problem = "%d values for %d %s elements" % (
                    element_count(values), target,
                    (descriptor.get("domain") or "").lower(),
                )
        if problem is not None:
            if note is not None:
                note("material index descriptor %s: %s" % (section_name, problem))
            continue
        result.append(descriptor)
    return result


def validate_row_objects(refs, objects, object_count, ref_name="inst.ref_def",
                         object_name="inst.object"):
    """Validate an optional placement-object row section against its row pair.

    Returns ``(rows, problem)``; a malformed section drops every placement
    object (the row pair itself still applies) with a classified note.
    """
    if objects is None:
        return None, None
    problem = _dtype_problem(object_name, None, objects, "u32")
    if problem is not None:
        return None, problem
    count = element_count(objects)
    if refs is not None:
        ref_count = element_count(refs)
        if count != ref_count:
            return None, "%d object indices for %d row(s)" % (count, ref_count)
    if count > 0 and object_count is not None:
        for value in flat_values(objects):
            value = int(value)
            if value == 0xFFFFFFFF:
                continue  # explicit "no object record" sentinel (protocol §5.3)
            if value >= object_count:
                return None, (
                    "%s references object %d outside the objects table"
                    % (object_name, value)
                )
    return count, None


def _descriptor_label(descriptor):
    if isinstance(descriptor, dict):
        name = descriptor.get("name")
        if isinstance(name, str) and name:
            return name
    return "(unnamed)"
