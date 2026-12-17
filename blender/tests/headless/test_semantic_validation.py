"""Layer B: semantic validation at the response boundary (issue #13).

Every malformed section/descriptor/row pair is rejected or reported and
skipped before Blender datablocks are mutated; geometry dtypes are never
coerced through NumPy; instance row pairs are all-or-nothing (never
truncated).
"""

import array
import json
import os
import unittest

import bpy
import numpy as np

from stageloom.blender import geometry_io, helpers, validation
from stageloom.blender.engine import apply as engine_apply
from stageloom.core import attributes as attr_mod
from stageloom.core import codec


class SemanticValidationTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.preferences.addon_enable(module="stageloom")

    def _stage(self):
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        obj = bpy.context.object
        obj.name = "Validated"
        bpy.ops.stageloom.add_stage(label="Validated")
        return obj, obj.gh_stack.stages[0]

    @staticmethod
    def _quad(prefix=""):
        verts = np.array(
            [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], dtype=np.float32
        ).reshape(-1)
        return {
            prefix + "mesh.verts": verts,
            prefix + "mesh.face_counts": np.array([4], dtype=np.uint32),
            prefix + "mesh.face_indices": np.array([0, 1, 2, 3], dtype=np.uint32),
        }

    @staticmethod
    def _identity(translation=(0.0, 0.0, 0.0)):
        matrix = np.eye(4, dtype=np.float32)
        matrix[0, 3], matrix[1, 3], matrix[2, 3] = translation
        return matrix.reshape(-1)

    @staticmethod
    def _frame(header, sections):
        encoded = []
        for name, dtype, values in sections:
            encoded.append((name, dtype, values))
        frame = codec.encode_frame(header, encoded)
        return codec.decode_frame(frame)

    def _helper_mesh(self, obj, stage):
        helper = helpers.helper_for(obj, stage.key, "mesh")
        return None if helper is None else helper.data

    def _snapshot(self, obj, stage):
        mesh = self._helper_mesh(obj, stage)
        if mesh is None:
            return None
        co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", co)
        loops = np.empty(len(mesh.loops), dtype=np.uint32)
        mesh.loops.foreach_get("vertex_index", loops)
        return (len(mesh.vertices), len(mesh.polygons), co.tobytes(), loops.tobytes())

    def test_wrong_dtypes_and_shapes_reject_before_any_mutation(self):
        obj, stage = self._stage()
        valid = self._quad()
        engine_apply._apply(obj, stage, valid, None)
        before = self._snapshot(obj, stage)

        quad = self._quad()
        wrong = {
            "verts dtype": {
                "mesh.verts": quad["mesh.verts"].astype(np.int32),
                "mesh.face_counts": quad["mesh.face_counts"],
                "mesh.face_indices": quad["mesh.face_indices"],
            },
            "counts dtype": {
                "mesh.verts": quad["mesh.verts"],
                "mesh.face_counts": quad["mesh.face_counts"].astype(np.float32),
                "mesh.face_indices": quad["mesh.face_indices"],
            },
            "indices dtype": {
                "mesh.verts": quad["mesh.verts"],
                "mesh.face_counts": quad["mesh.face_counts"],
                "mesh.face_indices": quad["mesh.face_indices"].astype(np.uint8),
            },
            "colors dtype": dict(
                quad,
                **{"mesh.colors": np.zeros(16, dtype=np.float32)},
            ),
            "shape": {
                "mesh.verts": np.asarray([0, 0, 0, 1], dtype=np.float32),
                "mesh.face_counts": quad["mesh.face_counts"],
                "mesh.face_indices": quad["mesh.face_indices"],
            },
            "face sum": dict(
                quad,
                **{"mesh.face_indices": np.asarray([0, 1, 2], dtype=np.uint32)},
            ),
            "repeat vertex": dict(
                quad,
                **{"mesh.face_indices": np.asarray([0, 0, 1, 2], dtype=np.uint32)},
            ),
            "curve dtype": {
                "crv.points": np.asarray([0, 0, 0, 1, 1, 0, 0, 1], dtype=np.int32),
                "crv.counts": np.asarray([2], dtype=np.uint32),
                "crv.types": np.asarray([0], dtype=np.uint8),
                "crv.orders": np.asarray([0], dtype=np.uint8),
                "crv.knots_mode": np.asarray([0], dtype=np.uint8),
                "crv.cyclic": np.asarray([0], dtype=np.uint8),
            },
            "point dtype": {"pts.positions": np.asarray([0, 0, 0], dtype=np.uint32)},
            "point radii": {
                "pts.positions": np.asarray([0, 0, 0, 1, 2, 3], dtype=np.float32),
                "pts.radii": np.asarray([0.01], dtype=np.float32),
            },
            "crease dtype": dict(
                quad,
                **{
                    "mesh.crease_edges": np.asarray([[0, 1]], dtype=np.uint32),
                    "mesh.crease_values": np.asarray([1], dtype=np.int32),
                },
            ),
        }
        for label, sections in wrong.items():
            with self.subTest(case=label):
                with self.assertRaises(geometry_io.GeometryIOError):
                    engine_apply._apply(obj, stage, sections, None)
                self.assertEqual(
                    self._snapshot(obj, stage), before,
                    "a rejected frame mutated the existing helper",
                )

    def test_decoded_wire_dtype_mismatch_is_rejected_not_coerced(self):
        obj, stage = self._stage()
        header, decoded = self._frame(
            {"type": "response", "stage": stage.key, "rid": "r",
             "status": "ok", "out_hash": "h"},
            [
                ("mesh.verts", "i32", [0, 0, 0, 1, 0, 0, 0, 1, 0]),
                ("mesh.face_counts", "u32", [3]),
                ("mesh.face_indices", "u32", [0, 1, 2]),
            ],
        )
        definitions = header.get("definitions")
        if definitions is None:
            definitions = engine_apply._LEGACY_DEFINITIONS
        with self.assertRaises(geometry_io.GeometryIOError) as ctx:
            engine_apply._apply(
                obj, stage, decoded, header.get("attributes"), definitions,
            )
        self.assertEqual(ctx.exception.code, "bad_frame")
        self.assertIn("mesh.verts must be f32", str(ctx.exception))
        mesh = self._helper_mesh(obj, stage)
        if mesh is not None:
            self.assertEqual((len(mesh.vertices), len(mesh.polygons)), (0, 0))

    def test_geometry_writer_rejects_declared_dtype_and_coerced_container(self):
        mesh = bpy.data.meshes.new("target")
        with self.assertRaises(geometry_io.GeometryIOError):
            geometry_io.sections_to_mesh(mesh, [
                ("mesh.verts", "i32",
                 np.asarray([0, 0, 0, 1, 0, 0, 0, 1, 0], dtype=np.int32)),
                ("mesh.face_counts", "u32", np.asarray([3], dtype=np.uint32)),
                ("mesh.face_indices", "u32", np.asarray([0, 1, 2], dtype=np.uint32)),
            ])
        with self.assertRaises(geometry_io.GeometryIOError):
            geometry_io.sections_to_mesh(mesh, [
                ("mesh.verts", "f32",
                 np.asarray([0, 0, 0, 1, 0, 0, 0, 1, 0], dtype=np.int32)),
                ("mesh.face_counts", "u32", np.asarray([3], dtype=np.uint32)),
                ("mesh.face_indices", "u32", np.asarray([0, 1, 2], dtype=np.uint32)),
            ])

    def test_malformed_descriptors_are_skipped_not_written(self):
        obj, stage = self._stage()
        sections = dict(self._quad())
        sections["attr.0.values"] = np.asarray([1.0, 2.0, 3.0, 4.0], dtype=np.float32)
        sections["attr.1.values"] = np.asarray([1.0, 2.0, 3.0, 4.0], dtype=np.float32)
        sections["attr.2.values"] = np.asarray([1, 2, 3, 4], dtype=np.int32)
        sections["attr.3.values"] = np.asarray(
            [1.0, 2.0, 3.0, 4.0, 5.0], dtype=np.float32
        )
        attributes = [
            {
                "group": "mesh", "name": "wrong_components", "domain": "POINT",
                "type": "FLOAT_VECTOR", "components": 1, "count": 1,
                "section": "attr.0.values",
            },
            {
                "group": "mesh", "name": "wrong_count", "domain": "POINT",
                "type": "FLOAT", "components": 1, "count": 3,
                "section": "attr.0.values",
            },
            {
                "group": "mesh", "name": "wrong_target", "domain": "POINT",
                "type": "FLOAT", "components": 1, "count": 5,
                "section": "attr.3.values",
            },
            {
                "group": "mesh", "name": "wrong_values_dtype", "domain": "POINT",
                "type": "FLOAT", "components": 1, "count": 4,
                "section": "attr.2.values",
            },
            {
                "group": "mesh", "name": "missing_section", "domain": "POINT",
                "type": "FLOAT", "components": 1, "count": 4,
                "section": "attr.9.values",
            },
            {
                "group": "mesh", "name": "unknown_type", "domain": "POINT",
                "type": "MYSTERY", "components": 1, "count": 4,
                "section": "attr.0.values",
            },
            {
                "group": "mesh", "name": "unknown_domain", "domain": "INSTANCE",
                "type": "FLOAT", "components": 1, "count": 4,
                "section": "attr.0.values",
            },
            {
                "group": "mesh", "name": "good", "domain": "POINT",
                "type": "FLOAT", "components": 1, "count": 4,
                "section": "attr.1.values",
            },
        ]
        engine_apply._apply(obj, stage, sections, attributes)
        mesh = self._helper_mesh(obj, stage)
        self.assertIsNotNone(mesh)
        self.assertIsNotNone(mesh.attributes.get("good"))
        for name in (
            "wrong_components", "wrong_count", "wrong_target",
            "wrong_values_dtype", "missing_section", "unknown_type",
            "unknown_domain",
        ):
            self.assertIsNone(mesh.attributes.get(name), name)

    def test_malformed_string_descriptor_is_skipped_and_good_neighbour_written(self):
        obj, stage = self._stage()
        sections = dict(self._quad())
        sections["attr.0.values"] = np.frombuffer(b"abc", dtype=np.uint8)
        sections["attr.0.offsets"] = np.asarray([4], dtype=np.uint32)
        sections["attr.1.values"] = np.fromiter(b"hihihihi", dtype=np.uint8)
        sections["attr.1.offsets"] = np.asarray([2, 2, 2, 2], dtype=np.uint32)
        attributes = [
            attr_mod.descriptor("mesh", "bad", "POINT", "STRING", 1, 0),
            attr_mod.descriptor("mesh", "good", "POINT", "STRING", 4, 1),
        ]
        engine_apply._apply(obj, stage, sections, attributes)
        mesh = self._helper_mesh(obj, stage)
        self.assertIsNone(mesh.attributes.get("bad"))
        self.assertIsNotNone(mesh.attributes.get("good"))

    def test_noncanonical_definition_names_are_rejected_before_any_mutation(self):
        obj, stage = self._stage()
        engine_apply._apply(obj, stage, self._quad(), None)
        before = self._snapshot(obj, stage)

        cases = (
            ("definition index 00", [{"name": "Bad"}], self._quad("idef.00.")),
            ("definition index 01", [{"name": "Bad"}], self._quad("idef.01.")),
            (
                "part index 00",
                [{"name": "Bad", "parts": 2}],
                self._quad("idef.0.00."),
            ),
        )
        for label, definitions, sections in cases:
            with self.subTest(case=label):
                with self.assertRaises(geometry_io.GeometryIOError) as ctx:
                    engine_apply._apply(obj, stage, sections, None, definitions)
                self.assertEqual(ctx.exception.code, "bad_frame")
                self.assertIn(
                    "does not parse as a definition section", str(ctx.exception)
                )
                self.assertEqual(self._snapshot(obj, stage), before)
                self.assertEqual(helpers.definition_collections(obj, stage.key), {})
                self.assertEqual(helpers.instance_clouds(obj, stage.key), {})
                self.assertEqual(helpers.nested_clouds(obj, stage.key), {})

    def test_definition_target_mismatch_still_rejects_before_mutation(self):
        obj, stage = self._stage()
        sections = self._quad("idef.0.0.")
        sections["idef.0.0.attr.0.values"] = np.asarray(
            [1.0, 2.0, 3.0, 4.0], dtype=np.float32
        )
        attributes = [{
            "group": "mesh", "name": "load", "domain": "POINT", "type": "FLOAT",
            "components": 1, "count": 4, "section": "idef.0.0.attr.0.values",
            "definition": 0, "part": 1,
        }]
        with self.assertRaises(geometry_io.GeometryIOError):
            engine_apply._apply(
                obj, stage, sections, attributes, [{"name": "Parts", "parts": 2}]
            )
        self.assertEqual(helpers.definition_collections(obj, stage.key), {})

    def test_mismatched_instance_row_pairs_drop_all_rows_not_truncated(self):
        obj, stage = self._stage()
        definitions = [{"name": "Block"}]
        quad = self._quad("idef.0.")
        trans = self._identity()
        valid = dict(quad)
        valid["inst.ref_def"] = np.asarray([0, 0], dtype=np.uint32)
        valid["inst.transforms"] = np.concatenate([trans, self._identity((3, 0, 0))])
        engine_apply._apply(obj, stage, valid, None, definitions)
        clouds = helpers.instance_clouds(obj, stage.key)
        self.assertEqual(len(clouds[0].data.points), 2)

        cases = {
            "more refs": {
                "inst.ref_def": np.asarray([0, 0], dtype=np.uint32),
                "inst.transforms": trans,
            },
            "more transforms": {
                "inst.ref_def": np.asarray([0], dtype=np.uint32),
                "inst.transforms": np.concatenate([trans, trans]),
            },
            "short transforms": {
                "inst.ref_def": np.asarray([0], dtype=np.uint32),
                "inst.transforms": trans[:15],
            },
            "ref dtype": {
                "inst.ref_def": np.asarray([0.0], dtype=np.float32),
                "inst.transforms": trans,
            },
            "transform dtype": {
                "inst.ref_def": np.asarray([0], dtype=np.uint32),
                "inst.transforms": np.asarray([0] * 16, dtype=np.uint32),
            },
        }
        for label, rows in cases.items():
            with self.subTest(case=label):
                sections = dict(quad)
                sections.update(rows)
                engine_apply._apply(obj, stage, sections, None, definitions)
                self.assertEqual(
                    helpers.instance_clouds(obj, stage.key), {},
                    "a malformed row pair left a truncated cloud",
                )

    def test_malformed_nested_row_pair_drops_all_nested_rows(self):
        obj, stage = self._stage()
        definitions = [{"name": "Parent"}, {"name": "Child"}]
        quad = self._quad("idef.0.")
        quad.update(self._quad("idef.1."))
        quad["inst.ref_def"] = np.asarray([0], dtype=np.uint32)
        quad["inst.transforms"] = self._identity()
        quad["idef.0.inst.ref_def"] = np.asarray([1, 1], dtype=np.uint32)
        quad["idef.0.inst.transforms"] = self._identity()
        engine_apply._apply(obj, stage, quad, None, definitions)
        self.assertEqual(helpers.nested_clouds(obj, stage.key), {})

    def test_vectorized_validator_matches_reference_on_shared_vectors(self):
        root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "..",
                         "protocol", "validation-cases.json")
        )
        with open(root, encoding="utf-8") as stream:
            document = json.load(stream)
        typecode = {"f32": "f", "i32": "i", "u32": "I", "u8": "B"}
        for case in document["cases"]:
            if case["kind"] != "geometry":
                continue
            sections = {}
            for entry in case["sections"]:
                dtype = entry["dtype"]
                values = (
                    [float(value) for value in entry["values"]]
                    if dtype == "f32"
                    else [int(value) for value in entry["values"]]
                )
                data = array.array(typecode[dtype])
                data.fromlist(values)
                sections[entry["name"]] = data
            with self.subTest(case=case["name"]):
                outcomes = []
                for vectorized in (False, True):
                    try:
                        validation.validate_sections(
                            sections, vectorized=vectorized
                        )
                    except validation.ValidationError as exc:
                        outcomes.append(("error", str(exc)))
                    else:
                        outcomes.append(("ok", None))
                self.assertEqual(outcomes[0], outcomes[1])

    def test_vectorized_validator_handles_mixed_faces_and_edge_attributes(self):
        verts = np.asarray(
            [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0, 0), (2, 1, 0)],
            dtype=np.float32,
        ).reshape(-1)
        counts = np.asarray([3, 4, 5], dtype=np.uint32)
        indices = np.asarray([0, 1, 2, 0, 2, 3, 1, 0, 2, 4, 5, 3], dtype=np.uint32)
        sections = {
            "mesh.verts": verts,
            "mesh.face_counts": counts,
            "mesh.face_indices": indices,
        }
        validation.validate_sections(sections, vectorized=True)

        # A duplicate only inside the trailing n-gon is still found.
        bad = dict(sections)
        bad["mesh.face_indices"] = np.asarray(
            [0, 1, 2, 0, 2, 3, 1, 0, 2, 4, 4, 3], dtype=np.uint32
        )
        with self.assertRaises(validation.ValidationError) as pure:
            validation.validate_sections(bad, vectorized=False)
        with self.assertRaises(validation.ValidationError) as fast:
            validation.validate_sections(bad, vectorized=True)
        self.assertEqual(str(pure.exception), str(fast.exception))

        obj, stage = self._stage()
        attribute_sections = dict(sections)
        attribute_sections["attr.0.values"] = np.asarray(
            [0.5] * 9, dtype=np.float32
        )
        descriptor = attr_mod.descriptor("mesh", "edge_load", "EDGE", "FLOAT", 9, 0)
        engine_apply._apply(
            obj, stage, attribute_sections, [descriptor]
        )
        mesh = self._helper_mesh(obj, stage)
        self.assertEqual(len(mesh.edges), 9)
        stored = np.empty(9, dtype=np.float32)
        mesh.attributes["edge_load"].data.foreach_get("value", stored)
        np.testing.assert_allclose(stored, 0.5)

    def test_request_frames_pass_the_same_semantic_boundary(self):
        root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "..",
                         "protocol", "fixtures")
        )
        for name in ("request-mesh", "request-subd", "request-instances",
                     "request-instances-multipart"):
            path = os.path.join(root, name, "frame.bin")
            with open(path, "rb") as stream:
                header, sections = codec.decode_frame(stream.read())
            with self.subTest(fixture=name):
                validation.validate_header_sections(header, sections)
                validation.validate_sections(sections, header.get("sections"))

        obj, stage = self._stage()
        sections, attributes = geometry_io.object_to_sections(obj)
        validation.validate_sections(sections)
        # A reversed/wrong request direction frame is rejected identically.
        header, decoded = self._frame(
            {"type": "request", "stage": stage.key},
            [
                ("mesh.verts", "i32", [0, 0, 0, 1, 0, 0, 0, 1, 0]),
                ("mesh.face_counts", "u32", [3]),
                ("mesh.face_indices", "u32", [0, 1, 2]),
            ],
        )
        with self.assertRaises(validation.ValidationError):
            validation.validate_sections(decoded, header.get("sections"))


if __name__ == "__main__":
    unittest.main()
