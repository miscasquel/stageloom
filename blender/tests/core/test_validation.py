"""Layer A: the shared semantic validation boundary (issue #13).

Pure-Python tests for ``blender/validation.py``: the declarative section schema,
dtype/shape/group checks, attribute descriptor grammar (C# note-and-skip
parity), instance row all-or-nothing pairing, and the shared malformed vectors
in ``protocol/validation-cases.json``. No Blender, no numpy.
"""

import array
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from blender.stageloom.blender import validation  # noqa: E402
from blender.stageloom.core import codec  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
VECTORS = os.path.join(ROOT, "protocol", "validation-cases.json")
FIXTURES = os.path.join(ROOT, "protocol", "fixtures")

_ARRAY_TYPECODE = {"f32": "f", "i32": "i", "u32": "I", "u8": "B"}


def typed_values(dtype, values):
    if dtype == "f32":
        values = [float(value) for value in values]
    elif dtype in ("i32", "u32", "u8"):
        values = [int(value) for value in values]
    result = array.array(_ARRAY_TYPECODE[dtype])
    result.fromlist(values)
    return result


def case_sections(case):
    result = {}
    for entry in case["sections"]:
        result[entry["name"]] = typed_values(entry["dtype"], entry["values"])
    return result


def case_table(case):
    table = {}
    for index, entry in enumerate(case.get("header", {}).get("definitions", [])):
        table[index] = entry.get("parts", 1)
    return table


class SharedValidationVectorTests(unittest.TestCase):
    """The malformed/valid vectors are consumed by both Python and C# tests."""

    @classmethod
    def setUpClass(cls):
        with open(VECTORS, encoding="utf-8") as stream:
            cls.document = json.load(stream)

    def test_vector_file_has_every_kind(self):
        kinds = {case["kind"] for case in self.document["cases"]}
        self.assertEqual(kinds, {"geometry", "rows", "descriptor", "metadata"})
        self.assertGreaterEqual(len(self.document["cases"]), 40)

    def test_geometry_vectors(self):
        for case in self.document["cases"]:
            if case["kind"] != "geometry":
                continue
            with self.subTest(case=case["name"]):
                sections = case_sections(case)
                if case["expect"]["reject"]:
                    with self.assertRaises(validation.ValidationError):
                        validation.validate_sections(sections)
                else:
                    validation.validate_sections(sections)

    def test_row_vectors(self):
        for case in self.document["cases"]:
            if case["kind"] != "rows":
                continue
            with self.subTest(case=case["name"]):
                sections = case_sections(case)
                count, problem = validation.validate_row_pair(
                    sections["inst.ref_def"], sections["inst.transforms"]
                )
                usable = problem is None and count > 0
                expect = case["expect"]
                if expect["ok"]:
                    self.assertTrue(usable, problem)
                    self.assertEqual(count, expect["rows"])
                else:
                    # A malformed pair is reported as a problem (or is an empty
                    # pair) and never surfaces as a truncated list of rows.
                    self.assertTrue(problem is not None or count == 0)

    def test_metadata_vectors(self):
        from blender.stageloom.core import objects as core_objects

        for case in self.document["cases"]:
            if case["kind"] != "metadata":
                continue
            with self.subTest(case=case["name"]):
                defs = case.get("definitions")
                defs_list = [{"parts": entry.get("parts", 1)} for entry in defs] if defs else None
                if case["expect"]["reject"]:
                    with self.assertRaises(core_objects.MetadataError):
                        core_objects.validate_metadata(case["header"], definitions=defs_list)
                else:
                    core_objects.validate_metadata(case["header"], definitions=defs_list)

    def test_descriptor_vectors(self):
        for case in self.document["cases"]:
            if case["kind"] != "descriptor":
                continue
            with self.subTest(case=case["name"]):
                sections = case_sections(case)
                notes = []
                valid = validation.validate_frame_descriptors(
                    case.get("descriptors"),
                    case_table(case),
                    sections,
                    note=notes.append,
                )
                attached = [
                    descriptor["name"]
                    for descriptor in valid
                    if isinstance(descriptor.get("name"), str)
                ]
                self.assertEqual(attached, case["expect"]["attached"])
                for name in case["expect"]["skipped"]:
                    self.assertNotIn(name, attached)
                if case["expect"]["skipped"]:
                    self.assertTrue(notes, "a malformed descriptor was silent")


class GoldenFixtureValidationTests(unittest.TestCase):
    """Every golden contract frame decodes and passes the semantic boundary."""

    def test_every_fixture_passes_semantic_validation(self):
        for name in sorted(os.listdir(FIXTURES)):
            frame_path = os.path.join(FIXTURES, name, "frame.bin")
            if not os.path.isfile(frame_path):
                continue
            with self.subTest(fixture=name):
                with open(frame_path, "rb") as stream:
                    header, sections = codec.decode_frame(stream.read())
                validation.validate_header_sections(header, sections)
                validation.validate_sections(sections, header.get("sections"))
                if header.get("status") == "ok":
                    table = {}
                    for index, entry in enumerate(header.get("definitions") or []):
                        if isinstance(entry, dict):
                            table[index] = entry.get("parts", 1)
                    notes = []
                    validation.validate_frame_descriptors(
                        header.get("attributes"), table, sections,
                        header.get("sections"), note=notes.append,
                    )
                    self.assertEqual(notes, [], name)


class GeometryValidationTests(unittest.TestCase):
    def assert_reject(self, sections, fragment=None):
        with self.assertRaises(validation.ValidationError) as ctx:
            validation.validate_sections(sections)
        if fragment is not None:
            self.assertIn(fragment, str(ctx.exception))

    def test_wrong_section_dtype_is_rejected_not_coerced(self):
        good_verts = typed_values("f32", [0, 0, 0, 1, 0, 0, 0, 1, 0])
        counts = typed_values("u32", [3])
        indices = typed_values("u32", [0, 1, 2])
        cases = {
            "verts": {"mesh.verts": typed_values("i32", [0, 0, 0, 1, 0, 0, 0, 1, 0]),
                      "mesh.face_counts": counts, "mesh.face_indices": indices},
            "counts": {"mesh.verts": good_verts,
                       "mesh.face_counts": typed_values("f32", [3]),
                       "mesh.face_indices": indices},
            "indices": {"mesh.verts": good_verts, "mesh.face_counts": counts,
                        "mesh.face_indices": typed_values("u8", [0, 1, 2])},
            "colors": {"mesh.verts": good_verts, "mesh.face_counts": counts,
                       "mesh.face_indices": indices,
                       "mesh.colors": typed_values("f32", [255] * 12)},
            "points": {"pts.positions": typed_values("u32", [0, 0, 0, 1, 2, 3])},
            "curve": {"crv.points": typed_values("i32", [0, 0, 0, 1, 1, 0, 0, 1]),
                      "crv.counts": typed_values("u32", [2]),
                      "crv.types": typed_values("u8", [0]),
                      "crv.orders": typed_values("u8", [0]),
                      "crv.knots_mode": typed_values("u8", [0]),
                      "crv.cyclic": typed_values("u8", [0])},
        }
        for label, sections in cases.items():
            with self.subTest(kind=label):
                self.assert_reject(sections, "must be")

    def test_declared_dtype_must_match_expected_and_container(self):
        verts = typed_values("i32", [0, 0, 0, 1, 0, 0, 0, 1, 0])
        counts = typed_values("u32", [3])
        indices = typed_values("u32", [0, 1, 2])
        with self.assertRaises(validation.ValidationError):
            validation.validate_sections([
                ("mesh.verts", "f32", verts),
                ("mesh.face_counts", "u32", counts),
                ("mesh.face_indices", "u32", indices),
            ])
        with self.assertRaises(validation.ValidationError):
            validation.validate_header_sections(
                {"sections": [{"name": "mesh.verts", "dtype": "i32"}]}, {}
            )

    def test_group_shape_and_topology_rules(self):
        verts = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
        base = lambda counts, indices: {  # noqa: E731
            "mesh.verts": typed_values("f32", verts),
            "mesh.face_counts": typed_values("u32", counts),
            "mesh.face_indices": typed_values("u32", indices),
        }
        self.assert_reject(
            {
                "mesh.verts": typed_values("f32", [0.0, 0.0, 0.0, 1.0]),
                "mesh.face_counts": typed_values("u32", [3]),
                "mesh.face_indices": typed_values("u32", [0, 1, 2]),
            },
            "positions are xyz triples",
        )
        self.assert_reject(base([3], [0, 1]), "vertex references")
        self.assert_reject(base([3], [0, 1, 2, 0]), "vertex references")
        self.assert_reject(base([2], [0, 1]), "at least 3")
        self.assert_reject(base([3], [0, 1, 3]), "vertices")
        self.assert_reject(base([3], [0, 0, 1]), "repeats vertex")
        self.assert_reject(
            dict(base([3], [0, 1, 2]),
                 **{"mesh.colors": typed_values("u8", [255, 0, 0, 255])}),
            "entries",
        )
        self.assert_reject(
            {"mesh.verts": typed_values("f32", verts)}, "incomplete"
        )

    def test_curve_and_point_rules(self):
        def curve(**overrides):
            sections = {
                "crv.points": typed_values("f32", [0, 0, 0, 1, 1, 0, 0, 1]),
                "crv.counts": typed_values("u32", [2]),
                "crv.types": typed_values("u8", [0]),
                "crv.orders": typed_values("u8", [0]),
                "crv.knots_mode": typed_values("u8", [0]),
                "crv.cyclic": typed_values("u8", [0]),
            }
            sections.update(overrides)
            return sections

        validation.validate_sections(curve())
        self.assert_reject(curve(**{"crv.types": typed_values("u8", [3])}))
        self.assert_reject(curve(**{"crv.cyclic": typed_values("u8", [2])}))
        self.assert_reject(curve(**{"crv.counts": typed_values("u32", [3])}))
        self.assert_reject(curve(**{
            "crv.points": typed_values("f32", [0, 0, 0, 1, 1, 0, 0, 0]),
        }), "weights")
        self.assert_reject(curve(**{
            "crv.types": typed_values("u8", [2]),
            "crv.orders": typed_values("u8", [7]),
            "crv.knots_mode": typed_values("u8", [1]),
        }), "order")
        self.assert_reject({"pts.positions": typed_values("f32", [0, 0, 0, 1])})
        self.assert_reject({
            "pts.positions": typed_values("f32", [0, 0, 0, 1, 2, 3]),
            "pts.radii": typed_values("f32", [0.01]),
        }, "entries")
        self.assert_reject({"pts.radii": typed_values("f32", [0.01])}, "incomplete")

    def test_definition_scoped_sections_are_validated(self):
        sections = {
            "idef.0.mesh.verts": typed_values("f32", [0, 0, 0, 1, 0, 0, 0, 1, 0]),
            "idef.0.mesh.face_counts": typed_values("u32", [3]),
            "idef.0.mesh.face_indices": typed_values("u32", [0, 1, 2]),
        }
        validation.validate_sections(sections)
        sections["idef.0.mesh.face_counts"] = typed_values("i32", [3])
        with self.assertRaises(validation.ValidationError) as ctx:
            validation.validate_sections(sections)
        self.assertIn("idef.0.mesh.face_counts must be u32", str(ctx.exception))

    def test_definition_name_parser_uses_canonical_decimal_tokens(self):
        self.assertEqual(
            validation.split_definition_name("idef.0.mesh.verts"),
            (0, None, "mesh.verts"),
        )
        self.assertEqual(
            validation.split_definition_name("idef.10.mesh.verts"),
            (10, None, "mesh.verts"),
        )
        self.assertEqual(
            validation.split_definition_name("idef.0.0.mesh.verts"),
            (0, 0, "mesh.verts"),
        )
        self.assertEqual(
            validation.split_definition_name("idef.10.20.crv.points"),
            (10, 20, "crv.points"),
        )
        self.assertEqual(
            validation.split_definition_name("mesh.verts"),
            (None, None, "mesh.verts"),
        )

    def test_noncanonical_definition_name_tokens_are_rejected(self):
        for name in (
            "idef.00.mesh.verts",
            "idef.01.mesh.verts",
            "idef.0.00.mesh.verts",
            "idef.0.01.mesh.verts",
            "idef.00.0.mesh.verts",
            "idef.2147483648.mesh.verts",
            "idef.0.\u0661.mesh.verts",
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    validation.split_definition_name(name), (None, None, name)
                )

        for prefix in ("idef.00.", "idef.01.", "idef.0.00.", "idef.0.01."):
            with self.subTest(prefix=prefix):
                sections = {
                    prefix + "mesh.verts": typed_values(
                        "f32", [0, 0, 0, 1, 0, 0, 0, 1, 0]
                    ),
                    prefix + "mesh.face_counts": typed_values("u32", [3]),
                    prefix + "mesh.face_indices": typed_values("u32", [0, 1, 2]),
                }
                with self.assertRaises(validation.ValidationError) as ctx:
                    validation.validate_sections(sections)
                self.assertIn(
                    "does not parse as a definition section", str(ctx.exception)
                )

    def test_header_rejects_noncanonical_definition_section_names(self):
        header = {"sections": [{"name": "idef.00.mesh.verts", "dtype": "f32"}]}
        with self.assertRaises(validation.ValidationError) as ctx:
            validation.validate_header_sections(header, {})
        self.assertIn("does not parse as a definition section", str(ctx.exception))

    def test_duplicate_section_names_in_a_triple_list_are_rejected(self):
        verts = typed_values("f32", [0, 0, 0])
        with self.assertRaises(validation.ValidationError) as ctx:
            validation.validate_sections([
                ("mesh.verts", "f32", verts),
                ("mesh.verts", "f32", verts),
            ])
        self.assertIn("duplicate section name", str(ctx.exception))


class RowPairTests(unittest.TestCase):
    def test_pair_lengths_must_match_all_or_nothing(self):
        refs = typed_values("u32", [0, 0])
        mats = typed_values("f32", [0.0] * 16)
        count, problem = validation.validate_row_pair(refs, mats)
        self.assertIsNotNone(problem)
        self.assertEqual(count, 0)
        self.assertIn("2 definition indices for 1 transform row", problem)

        count, problem = validation.validate_row_pair(
            typed_values("u32", [0]),
            typed_values("f32", [0.0] * 32),
        )
        self.assertEqual(count, 0)
        self.assertIn("1 definition indices for 2 transform row", problem)

    def test_row_dtype_and_alignment_are_validated(self):
        identity = [1.0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        bad_cases = (
            (typed_values("f32", [0.0]), typed_values("f32", identity)),
            (typed_values("u32", [0]), typed_values("u32", [0] * 16)),
            (typed_values("u32", [0]), typed_values("f32", identity[:15])),
        )
        for refs, mats in bad_cases:
            with self.subTest(refs=type(refs).__name__, mats=type(mats).__name__):
                self.assertIsNotNone(validation.validate_row_pair(refs, mats)[1])
        count, problem = validation.validate_row_pair(
            typed_values("u32", [0]), typed_values("f32", identity)
        )
        self.assertEqual((count, problem), (1, None))
        self.assertEqual(
            validation.validate_row_pair(
                typed_values("u32", []), typed_values("f32", [])
            ),
            (0, None),
        )


class DescriptorValidationTests(unittest.TestCase):
    def base_sections(self, extra=()):
        sections = {
            "mesh.verts": typed_values("f32", [0, 0, 0, 1, 0, 0, 0, 1, 0]),
            "mesh.face_counts": typed_values("u32", [3]),
            "mesh.face_indices": typed_values("u32", [0, 1, 2]),
        }
        sections.update(extra)
        return sections

    def descriptor(self, **overrides):
        entry = {
            "group": "mesh",
            "name": "load",
            "domain": "POINT",
            "type": "FLOAT",
            "components": 1,
            "count": 3,
            "section": "attr.0.values",
        }
        entry.update(overrides)
        return entry

    def validate(self, sections, descriptors, table=None):
        notes = []
        valid = validation.validate_frame_descriptors(
            descriptors, table or {}, sections, note=notes.append
        )
        return valid, notes

    def test_malformed_field_and_data_descriptors_are_skipped_with_notes(self):
        sections = self.base_sections(
            {"attr.0.values": typed_values("f32", [1.0, 2.0, 3.0])}
        )
        # A section whose own count is consistent (four values, four elements)
        # but does not match the three-vertex mesh target.
        sections["attr.2.values"] = typed_values("f32", [1.0, 2.0, 3.0, 4.0])
        cases = {
            "unknown group": self.descriptor(group="bogus"),
            "unknown domain": self.descriptor(domain="INSTANCE"),
            "unknown type": self.descriptor(type="NOPE"),
            "components": self.descriptor(type="FLOAT_VECTOR",
                                          components=1, count=1),
            "components type": self.descriptor(components="1"),
            "count mismatch": self.descriptor(count=2),
            "count type": self.descriptor(count="3"),
            "missing count": {k: v for k, v in self.descriptor().items()
                              if k != "count"},
            "missing section": self.descriptor(section="attr.9.values"),
            "target mismatch": self.descriptor(
                name="too_many", count=4, section="attr.2.values"
            ),
        }
        for label, descriptor in cases.items():
            with self.subTest(case=label):
                valid, notes = self.validate(sections, [descriptor])
                self.assertEqual(valid, [])
                self.assertTrue(notes, "malformed descriptor was silent")

    def test_valid_descriptor_and_neighbour_survive_a_malformed_one(self):
        sections = self.base_sections(
            {"attr.0.values": typed_values("f32", [1.0, 2.0, 3.0])}
        )
        bad = self.descriptor(name="bad", type="NOPE")
        good = self.descriptor(name="good")
        valid, notes = self.validate(sections, [bad, good])
        self.assertEqual([entry["name"] for entry in valid], ["good"])
        self.assertEqual(len(notes), 1)
        self.assertIn("unknown attribute type", notes[0])

    def test_wrong_value_dtype_and_string_errors_are_skipped(self):
        sections = self.base_sections(
            {"attr.0.values": typed_values("i32", [1, 2, 3])}
        )
        valid, notes = self.validate(sections, [self.descriptor()])
        self.assertEqual(valid, [])
        self.assertIn("must be f32", notes[0])

        string_sections = self.base_sections({
            "attr.1.values": typed_values("u8", [97, 98, 99]),
            "attr.1.offsets": typed_values("u32", [4]),
            "attr.2.values": typed_values("u8", [0xC3, 0x28]),
            "attr.2.offsets": typed_values("u32", [2]),
        })
        bad_offsets = self.descriptor(
            name="bad_offsets", type="STRING", count=1,
            section="attr.1.values", offsets="attr.1.offsets",
        )
        bad_utf8 = self.descriptor(
            name="bad_utf8", type="STRING", count=1,
            section="attr.2.values", offsets="attr.2.offsets",
        )
        valid, notes = self.validate(string_sections, [bad_offsets, bad_utf8])
        self.assertEqual(valid, [])
        self.assertEqual(len(notes), 2)
        self.assertTrue(any("runs past" in note for note in notes))
        self.assertTrue(any("UTF-8" in note for note in notes))

    def test_definition_and_part_target_mismatches_raise_bad_frame(self):
        table = {0: 2}
        sections = {
            "idef.0.0.mesh.verts": typed_values("f32", [0, 0, 0, 1, 0, 0, 0, 1, 0]),
            "idef.0.0.mesh.face_counts": typed_values("u32", [3]),
            "idef.0.0.mesh.face_indices": typed_values("u32", [0, 1, 2]),
            "idef.0.0.attr.0.values": typed_values("f32", [1.0, 2.0, 3.0]),
        }
        bad = self.descriptor(
            definition=0, part=1, count=3,
            section="idef.0.0.attr.0.values",
        )
        with self.assertRaises(validation.ValidationError):
            self.validate(sections, [bad], table)
        good = self.descriptor(
            definition=0, part=0, count=3,
            section="idef.0.0.attr.0.values",
        )
        valid, notes = self.validate(sections, [good], table)
        self.assertEqual(notes, [])
        self.assertEqual(len(valid), 1)

    def test_attributes_header_must_be_an_array(self):
        with self.assertRaises(validation.ValidationError):
            validation.validate_frame_descriptors(
                {"group": "mesh"}, {}, self.base_sections()
            )


if __name__ == "__main__":
    unittest.main()
