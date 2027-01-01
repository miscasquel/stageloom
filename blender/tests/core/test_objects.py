import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from blender.stageloom.core import hashing, objects  # noqa: E402


def sample_header():
    return {
        "objects": [
            {"ids": {"blender": "OBJECT:Chair"}, "name": "Chair",
             "collections": [1], "kind": "geometry",
             "geometry": {"definition": 0}, "slots": [0, None]},
            {"ids": {}, "name": "", "collections": [1], "kind": "instance",
             "instance": {"definition": 0}, "slots": []},
        ],
        "collections": [
            {"ids": {"blender": "COLLECTION:Root"}, "name": "Root",
             "parents": [], "children": [1], "objects": []},
            {"ids": {"blender": "COLLECTION:Chairs"}, "name": "Chairs",
             "parents": [0], "children": [], "objects": [0, 1]},
        ],
        "materials": [
            {"ids": {"blender": "MATERIAL:Wood"}, "name": "Wood",
             "viewport_color": [0.6, 0.4, 0.2, 1.0]},
        ],
        "definitions": [{"name": "Chair"}],
        "material_indices": [
            {"group": "mesh", "domain": "FACE", "count": 1,
             "section": "idef.0.mat.0.indices", "definition": 0},
        ],
    }


class MetadataValidationTests(unittest.TestCase):
    def test_valid_tables_and_primary_path(self):
        header = sample_header()
        objs, colls, mats, indices = objects.validate_metadata(
            header, definitions=header["definitions"]
        )
        self.assertEqual(objs[0]["primary_path"], ["Root", "Chairs"])
        self.assertEqual(objs[0]["geometry"], {"definition": 0, "part": 0})
        self.assertEqual(len(mats), 1)
        self.assertEqual(len(indices), 1)
        self.assertEqual(header["objects"][0].keys() - {"unknown"},
                         objs[0].keys() - {"primary_path"} - {"unknown"})

    def test_unknown_keys_are_preserved(self):
        header = sample_header()
        header["objects"][0]["custom"] = {"x": 1}
        header["materials"][0]["extra"] = [1, 2]
        objs, _colls, mats, _indices = objects.validate_metadata(
            header, definitions=header["definitions"]
        )
        self.assertEqual(objs[0]["custom"], {"x": 1})
        self.assertEqual(mats[0]["extra"], [1, 2])

    def test_bad_indices_and_cycles_are_bad_frame(self):
        header = sample_header()
        header["collections"][0]["children"] = [0]
        with self.assertRaises(objects.MetadataError):
            objects.validate_metadata(header)
        header = sample_header()
        header["objects"][0]["collections"] = [7]
        with self.assertRaises(objects.MetadataError):
            objects.validate_metadata(header)

    def test_bad_material_slot_is_bad_frame(self):
        header = sample_header()
        header["objects"][0]["slots"] = [3]
        with self.assertRaises(objects.MetadataError):
            objects.validate_metadata(header, definitions=header["definitions"])

    def test_material_indices_namespace_and_skip_notes(self):
        header = sample_header()
        header["material_indices"][0]["section"] = "mat.0.indices"
        with self.assertRaises(objects.MetadataError):
            objects.validate_metadata(header, definitions=header["definitions"])
        header = sample_header()
        header["material_indices"].append(
            {"group": "mesh", "domain": "POINT", "count": 1,
             "section": "idef.0.mat.1.indices", "definition": 0}
        )
        notes = []
        _o, _c, _m, valid = objects.validate_metadata(
            header, definitions=header["definitions"], note=notes.append
        )
        self.assertEqual(len(valid), 1)
        self.assertTrue(notes)

    def test_legacy_header_has_no_metadata(self):
        objs, colls, mats, indices = objects.validate_metadata(
            {"type": "request"}, definitions=[]
        )
        self.assertEqual((objs, colls, mats, indices), ([], [], [], []))

    def test_object_transform_is_validated_and_hash_relevant(self):
        header = sample_header()
        transform = [float(v) for v in (
            1, 0, 0, 3,
            0, 1, 0, 4,
            0, 0, 1, 5,
            0, 0, 0, 1,
        )]
        header["objects"][0]["transform"] = transform
        objs, _colls, _mats, _indices = objects.validate_metadata(
            header, definitions=header["definitions"]
        )
        self.assertEqual(objs[0]["transform"], transform)
        before = hashing.geometry_hash(dict(objects.metadata_hash_entries(header)))
        header["objects"][0]["transform"][3] = 6.0
        after = hashing.geometry_hash(dict(objects.metadata_hash_entries(header)))
        self.assertNotEqual(before, after)
        for bad in ([0.0] * 15, [0.0] * 17, ["x"] * 16, [float("nan")] + [0.0] * 15):
            broken = sample_header()
            broken["objects"][0]["transform"] = bad
            with self.assertRaises(objects.MetadataError):
                objects.validate_metadata(
                    broken, definitions=broken["definitions"]
                )


class MetadataHashTests(unittest.TestCase):
    def test_metadata_entries_change_geometry_hash(self):
        header = sample_header()
        entries = objects.metadata_hash_entries(header)
        self.assertEqual(
            [name for name, _raw in entries],
            ["objects", "collections", "materials", "mat.descriptors"],
        )
        base = hashing.geometry_hash(dict(entries))
        header["materials"][0]["viewport_color"] = [0.1, 0.2, 0.3, 1.0]
        changed = hashing.geometry_hash(dict(objects.metadata_hash_entries(header)))
        self.assertNotEqual(base, changed)


if __name__ == "__main__":
    unittest.main()
