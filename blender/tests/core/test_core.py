import array
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from blender.stageloom.core import codec, hashing, params  # noqa: E402


class CanonicalJsonTests(unittest.TestCase):
    def test_sorted_keys_and_tight_separators(self):
        raw = codec.canonical_json({"b": 1, "a": [1, 2, {"d": 4, "c": 3}]})
        self.assertEqual(raw, '{"a":[1,2,{"c":3,"d":4}],"b":1}')

    def test_version_defaults_to_current(self):
        head = json.loads(codec.canonical_json({"type": "ping", "v": 2}))
        self.assertEqual(head["v"], 2)

    def test_non_finite_numbers_are_not_json(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    codec.canonical_json({"t": value})
                with self.assertRaises(codec.HeaderError):
                    codec.encode_frame({"type": "ping", "t": value})


class FrameRoundTripTests(unittest.TestCase):
    def test_round_trip_without_sections(self):
        frame = codec.encode_frame({"type": "ping", "t": 12.5})
        header, sections = codec.decode_frame(frame)
        self.assertEqual(header["type"], "ping")
        self.assertEqual(header["t"], 12.5)
        self.assertEqual(sections, {})
        self.assertNotIn("sections", header)

    def test_round_trip_with_sections(self):
        frame = codec.encode_frame(
            {"type": "request", "stage": "panelize-3f9a"},
            [
                ("mesh.verts", "f32", (0.0, 1.0, 2.0, 3.0)),
                ("mesh.face_counts", "u32", (3, 4)),
            ],
        )
        header, sections = codec.decode_frame(frame)
        self.assertEqual(header["type"], "request")
        self.assertEqual(list(sections["mesh.verts"]), [0.0, 1.0, 2.0, 3.0])
        self.assertEqual(list(sections["mesh.face_counts"]), [3, 4])
        self.assertIsInstance(sections["mesh.verts"], array.array)
        self.assertIsInstance(sections["mesh.face_counts"], array.array)
        # The header declares sizes that match the bytes.
        by_name = {s["name"]: s for s in header["sections"]}
        self.assertEqual(by_name["mesh.verts"]["bytes"], 16)
        self.assertEqual(by_name["mesh.verts"]["shape"][0], 4)
        self.assertEqual(by_name["mesh.face_counts"]["bytes"], 8)

    def test_empty_section_list_means_absent(self):
        frame = codec.encode_frame({"type": "hello", "stages": []})
        header, _ = codec.decode_frame(frame)
        self.assertNotIn("sections", header)

    def test_zero_point_radii_section_round_trips(self):
        """An all-zero radii array is data, not absence: the codec must keep it."""
        frame = codec.encode_frame(
            {"type": "response", "stage": "s"},
            [
                ("pts.positions", "f32", (0.0, 0.0, 0.0, 1.0, 2.0, 3.0)),
                ("pts.radii", "f32", (0.0, 0.0)),
            ],
        )
        header, sections = codec.decode_frame(frame)
        self.assertEqual(list(sections["pts.radii"]), [0.0, 0.0])
        names = [entry["name"] for entry in header["sections"]]
        self.assertIn("pts.radii", names)

    def test_i32_round_trip(self):
        """i32 exists for Blender's signed INT attribute type; it is four bytes
        per element and round-trips negative values."""
        frame = codec.encode_frame(
            {"type": "response", "stage": "s"},
            [("attr.0.values", "i32", (-3, 0, 7, 2147483647, -2147483648))],
        )
        header, sections = codec.decode_frame(frame)
        entry = header["sections"][0]
        self.assertEqual(entry["dtype"], "i32")
        self.assertEqual(entry["bytes"], 20)
        self.assertEqual(
            list(sections["attr.0.values"]), [-3, 0, 7, 2147483647, -2147483648]
        )

    def test_attribute_descriptors_name_their_sections(self):
        from blender.stageloom.core import attributes as attr_mod

        entry = attr_mod.descriptor("mesh", "panel_id", "FACE", "INT", 2, 3)
        self.assertEqual(entry["section"], "attr.3.values")
        self.assertEqual(entry["components"], 1)
        self.assertNotIn("offsets", entry)
        strings = attr_mod.descriptor("pts", "tag", "POINT", "STRING", 6, 4)
        self.assertEqual(strings["offsets"], "attr.4.offsets")
        self.assertEqual(attr_mod.wire_dtype("FLOAT4X4"), "f32")
        self.assertEqual(attr_mod.components("FLOAT4X4"), 16)

    def test_section_order_is_preserved(self):
        frame = codec.encode_frame(
            {"type": "request"},
            [("crv.counts", "u32", (2,)), ("crv.points", "f32", (0.0, 0.0, 0.0, 1.0))],
        )
        _, sections = codec.decode_frame(frame)
        self.assertEqual(list(sections["crv.counts"]), [2])
        self.assertEqual(len(sections["crv.points"]), 4)

    def test_frame_length_prefix_is_little_endian(self):
        frame = codec.encode_frame({"type": "ping"})
        import struct

        (head_len,) = struct.unpack_from("<I", frame, 0)
        self.assertEqual(head_len + 4 + len(frame[4 + head_len :]), len(frame))

    def test_codec_errors(self):
        with self.assertRaises(codec.HeaderError):
            codec.decode_frame(b"")
        with self.assertRaises(codec.HeaderError):
            codec.decode_frame(b"\x05\x00\x00\x00short")
        # Truncated payload after a valid header.
        head = codec.canonical_json({"type": "x", "v": 2}).encode()
        bad = codec._HEADER_LEN.pack(len(head)) + head + b"\x00"
        with self.assertRaises(codec.HeaderError):
            codec.decode_frame(bad)

    def test_proto_mismatch(self):
        frame = codec.encode_frame({"type": "x"})
        frame = frame.replace(b'"v":2', b'"v":3', 1)
        with self.assertRaises(codec.CodecError) as ctx:
            codec.decode_frame(frame)
        self.assertEqual(ctx.exception.code, "proto_mismatch")

    def test_unknown_dtype_rejected(self):
        with self.assertRaises(codec.SectionError):
            codec.section_bytes("mesh.verts", "f64", (0.0,))

    def test_header_requires_a_type(self):
        with self.assertRaises(codec.HeaderError):
            codec.encode_frame({"t": 1})


class GeometryHashTests(unittest.TestCase):
    def test_same_bytes_same_hash(self):
        a = hashing.geometry_hash({"mesh.verts": b"\x00\x01\x02\x03"})
        b = hashing.geometry_hash({"mesh.verts": b"\x00\x01\x02\x03"})
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("sha256:"))

    def test_different_bytes_different_hash(self):
        a = hashing.geometry_hash({"mesh.verts": b"\x00"})
        b = hashing.geometry_hash({"mesh.verts": b"\x01"})
        self.assertNotEqual(a, b)

    def test_name_matters(self):
        a = hashing.geometry_hash({"mesh.verts": b"\x00"})
        b = hashing.geometry_hash({"subd.verts": b"\x00"})
        self.assertNotEqual(a, b)

    def test_order_is_independent_of_insertion(self):
        a = hashing.geometry_hash({"mesh.verts": b"ab", "mesh.face_counts": b"cd"})
        b = hashing.geometry_hash({"mesh.face_counts": b"cd", "mesh.verts": b"ab"})
        self.assertEqual(a, b)

    def test_absent_sections_are_skipped(self):
        only_mesh = hashing.geometry_hash({"mesh.verts": b"ab"})
        explicit_gaps = hashing.geometry_hash(
            {"mesh.verts": b"ab", "pts.positions": b""}
        )
        self.assertNotEqual(only_mesh, explicit_gaps)

    def test_definition_sections_are_order_independent(self):
        a = hashing.geometry_hash({"idef.1.mesh.verts": b"ab", "idef.0.mesh.verts": b"cd"})
        b = hashing.geometry_hash({"idef.0.mesh.verts": b"cd", "idef.1.mesh.verts": b"ab"})
        self.assertEqual(a, b)

    def test_definition_index_order_is_numeric_not_lexicographic(self):
        names = hashing.ordered_names(
            ["idef.10.mesh.verts", "idef.2.mesh.verts", "mesh.verts"]
        )
        self.assertEqual(
            names, ["mesh.verts", "idef.2.mesh.verts", "idef.10.mesh.verts"]
        )

    def test_single_part_definition_order_is_unchanged(self):
        # The pre-multi-part order: §5 order inside one definition, then the
        # definition-level attribute name (an unknown name) sorted last.
        names = hashing.ordered_names(
            [
                "idef.0.inst.transforms",
                "idef.0.mesh.face_counts",
                "idef.0.mesh.verts",
                "idef.0.attr.0.values",
            ]
        )
        self.assertEqual(
            names,
            [
                "idef.0.mesh.verts",
                "idef.0.mesh.face_counts",
                "idef.0.inst.transforms",
                "idef.0.attr.0.values",
            ],
        )

    def test_definition_part_order_is_numeric_not_lexicographic(self):
        names = hashing.ordered_names(
            [
                "idef.0.10.mesh.verts",
                "idef.0.2.crv.points",
                "idef.0.2.mesh.face_counts",
                "idef.0.2.mesh.verts",
                "idef.0.inst.ref_def",
                "idef.0.inst.transforms",
                "idef.0.10.crv.points",
            ]
        )
        self.assertEqual(
            names,
            [
                "idef.0.2.mesh.verts",
                "idef.0.2.mesh.face_counts",
                "idef.0.2.crv.points",
                "idef.0.10.mesh.verts",
                "idef.0.10.crv.points",
                "idef.0.inst.ref_def",
                "idef.0.inst.transforms",
            ],
        )

    def test_multipart_definition_order_is_definition_then_part(self):
        names = hashing.ordered_names(
            [
                "idef.10.0.mesh.verts",
                "idef.2.1.mesh.verts",
                "idef.2.0.mesh.verts",
            ]
        )
        self.assertEqual(
            names,
            [
                "idef.2.0.mesh.verts",
                "idef.2.1.mesh.verts",
                "idef.10.0.mesh.verts",
            ],
        )

    def test_multipart_hash_is_insertion_order_independent(self):
        a = hashing.geometry_hash(
            {"idef.0.10.mesh.verts": b"ab", "idef.0.2.mesh.verts": b"cd"}
        )
        b = hashing.geometry_hash(
            {"idef.0.2.mesh.verts": b"cd", "idef.0.10.mesh.verts": b"ab"}
        )
        self.assertEqual(a, b)

    def test_canonical_index_tokens_include_zero_and_multi_digit(self):
        self.assertEqual(hashing._parse_index("0"), 0)
        self.assertEqual(hashing._parse_index("10"), 10)
        self.assertEqual(hashing._parse_index("2147483647"), 2147483647)
        names = hashing.ordered_names(
            ["idef.10.mesh.verts", "idef.0.mesh.verts", "mesh.verts"]
        )
        self.assertEqual(
            names,
            ["mesh.verts", "idef.0.mesh.verts", "idef.10.mesh.verts"],
        )

    def test_noncanonical_index_tokens_are_not_parsed_or_normalized(self):
        for token in ("00", "01", "000", "2147483648", "", "1a", "\u0661"):
            with self.subTest(token=token):
                self.assertIsNone(hashing._parse_index(token))

        names = hashing.ordered_names(
            [
                "idef.0.mesh.verts",
                "idef.00.mesh.verts",
                "idef.0.1.mesh.verts",
                "idef.0.01.mesh.verts",
            ]
        )
        self.assertEqual(
            names,
            [
                "idef.0.1.mesh.verts",
                "idef.0.mesh.verts",
                "idef.0.01.mesh.verts",
                "idef.00.mesh.verts",
            ],
        )

    def test_geometry_hash_preserves_noncanonical_definition_names(self):
        canonical = hashing.geometry_hash({"idef.0.mesh.verts": b"ab"})
        noncanonical = hashing.geometry_hash({"idef.00.mesh.verts": b"ab"})
        self.assertNotEqual(canonical, noncanonical)
        both = hashing.geometry_hash(
            {
                "idef.0.mesh.verts": b"ab",
                "idef.00.mesh.verts": b"ab",
            }
        )
        self.assertNotEqual(both, canonical)
        self.assertNotEqual(both, noncanonical)

    def test_output_hash_uses_header_order(self):
        a = hashing.output_hash([("mesh.verts", b"ab"), ("crv.counts", b"cd")])
        b = hashing.output_hash([("crv.counts", b"cd"), ("mesh.verts", b"ab")])
        self.assertNotEqual(a, b)

    def test_request_id_is_stable_and_input_sensitive(self):
        base = hashing.request_id(
            "panelize-3f9a", '{"a":1}', "sha256:dead", "m", "stack-local", 0
        )
        again = hashing.request_id(
            "panelize-3f9a", '{"a":1}', "sha256:dead", "m", "stack-local", 0
        )
        self.assertEqual(base, again)
        self.assertNotEqual(
            base,
            hashing.request_id(
                "panelize-3f9a", '{"a":1}', "sha256:dead", "m", "stack-local", 1
            ),
        )
        self.assertNotEqual(
            base,
            hashing.request_id(
                "panelize-3f9b", '{"a":1}', "sha256:dead", "m", "stack-local", 0
            ),
        )
        self.assertNotEqual(
            base,
            hashing.request_id(
                "panelize-3f9a", '{"a":2}', "sha256:dead", "m", "stack-local", 0
            ),
        )


class ParamsTests(unittest.TestCase):
    def _schema(self):
        return [
            {"id": "aaa", "label": "Radius", "type": "float", "default": 2.0, "min": 0.0, "max": 10.0},
            {"id": "bbb", "label": "Count", "type": "int", "default": 3},
            {"id": "ccc", "label": "On", "type": "bool", "default": False},
            {"id": "ddd", "label": "Pos", "type": "vector3"},
            {"id": "eee", "label": "Which", "type": "value_list", "values": ["a", "b"], "default": 1},
            {"id": "fff", "label": "Note", "type": "text", "default": "hi"},
        ]

    def test_cast_types(self):
        self.assertEqual(params.cast("float", 3), 3.0)
        self.assertEqual(params.cast("int", 3.6), 4)
        self.assertIs(params.cast("bool", 0), False)
        self.assertIs(params.cast("bool", 1), True)
        self.assertEqual(params.cast("vector3", [1, 2, 3]), (1.0, 2.0, 3.0))
        self.assertEqual(params.cast("value_list", 2), 2)
        self.assertEqual(params.cast("text", 5), "5")

    def test_text_matches_python_str(self):
        # The C# ParamValues text path follows Python's str(): repr for
        # floats, integral text for ints and Python's capitalised bools.
        self.assertEqual(params.cast("text", 2.0), "2.0")
        self.assertEqual(params.cast("text", -0.0), "-0.0")
        self.assertEqual(params.cast("text", 1e15), "1000000000000000.0")
        self.assertEqual(params.cast("text", 1e16), "1e+16")
        self.assertEqual(params.cast("text", 2), "2")
        self.assertEqual(params.cast("text", True), "True")
        self.assertEqual(params.cast("text", False), "False")
        self.assertEqual(params.cast("text", float("nan")), "nan")
        self.assertEqual(params.cast("text", float("inf")), "inf")
        self.assertEqual(params.cast("text", float("-inf")), "-inf")

    def test_cast_rejects_short_vectors(self):
        with self.assertRaises(params.SchemaError):
            params.cast("vector3", (1, 2))

    def test_cast_rejects_non_finite_numbers(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                for param_type in ("float", "int", "value_list"):
                    with self.assertRaises(params.SchemaError):
                        params.cast(param_type, value)
                with self.assertRaises(params.SchemaError):
                    params.cast("vector3", (0.0, value, 0.0))
                with self.assertRaises(params.SchemaError):
                    params.cast("color", (0.0, 0.0, value))

    def test_canonical_param_json_rejects_non_finite(self):
        with self.assertRaises(params.SchemaError):
            params.canonical_param_json(self._schema(), {"aaa": float("nan")})

    def test_cast_params_uses_defaults(self):
        schema = self._schema()
        out = params.cast_params(schema, {})
        self.assertEqual(out["aaa"], 2.0)
        self.assertEqual(out["ddd"], (0.0, 0.0, 0.0))
        self.assertEqual(out["fff"], "hi")

    def test_canonical_json_is_sorted_and_tight(self):
        schema = self._schema()
        out = params.canonical_param_json(schema, {"aaa": 5.5, "bbb": 2.9})
        self.assertIn('"aaa":5.5', out)
        self.assertIn('"bbb":3', out)
        self.assertEqual(out.index('"aaa"'), out.index('"aaa"'))
        self.assertNotIn(", ", out)

    def test_default_for_unknown_type(self):
        with self.assertRaises(params.SchemaError):
            params.default_for("nonsense")


if __name__ == "__main__":
    unittest.main()
