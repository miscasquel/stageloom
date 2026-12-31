// Objects/1 graph-side model: StageObject and StageMaterial goos, tree
// construction for Stage In, and table reconciliation for Stage Out.

using System;
using System.Collections.Generic;
using System.Drawing;
using GH_IO.Serialization;
using Grasshopper.Kernel.Data;
using Grasshopper.Kernel.Types;
using Stageloom.Core;

namespace Stageloom
{
    public static class ObjectRecords
    {
        public static List<string> PrimaryPath(Dictionary<string, object> record,
                                               List<Dictionary<string, object>> collections)
        {
            var result = new List<string>();
            var raw = Json.Get(record, "primary_path") as List<object>;
            if (raw != null)
            {
                foreach (object item in raw)
                {
                    string text = item as string;
                    if (!string.IsNullOrEmpty(text)) result.Add(text);
                }
                if (result.Count > 0) return result;
            }
            var indices = Json.Get(record, "collections") as List<object>;
            if (indices != null && collections != null && indices.Count > 0)
            {
                long index = indices[0] is long ? (long)indices[0] : -1;
                if (index >= 0 && index < collections.Count)
                {
                    string name = Json.GetString(collections[(int)index], "name");
                    if (!string.IsNullOrEmpty(name)) result.Add(name);
                }
            }
            return result;
        }

        public static string PathKey(List<string> path)
        {
            if (path == null || path.Count == 0) return "(root)";
            return string.Join("/", path.ToArray());
        }

        public static string PathKey(Dictionary<string, object> record,
                                     List<Dictionary<string, object>> collections)
        {
            return PathKey(PrimaryPath(record, collections));
        }

        public static List<string> CollectionNames(Dictionary<string, object> record,
                                                   List<Dictionary<string, object>> collections)
        {
            var names = new List<string>();
            var indices = Json.Get(record, "collections") as List<object>;
            if (indices == null || collections == null) return names;
            foreach (object item in indices)
            {
                if (!(item is long)) continue;
                long index = (long)item;
                if (index < 0 || index >= collections.Count) continue;
                string name = Json.GetString(collections[(int)index], "name");
                if (name != null) names.Add(name);
            }
            return names;
        }

        public static string IdText(Dictionary<string, object> ids, string separator)
        {
            if (ids == null) return "";
            var keys = new List<string>(ids.Keys);
            keys.Sort(StringComparer.Ordinal);
            var parts = new List<string>();
            foreach (string key in keys)
                parts.Add(key + ":" + Convert.ToString(ids[key]));
            return string.Join(separator, parts.ToArray());
        }

        public static Dictionary<string, object> CopyRecord(Dictionary<string, object> record)
        {
            if (record == null) return new Dictionary<string, object>();
            return Json.Parse(Json.WriteCanonical(record)) as Dictionary<string, object>;
        }

        public static List<Dictionary<string, object>> RecordList(object parsed)
        {
            var raw = parsed as List<object>;
            var result = new List<Dictionary<string, object>>();
            if (raw != null)
            {
                foreach (object item in raw)
                {
                    var record = item as Dictionary<string, object>;
                    if (record != null) result.Add(record);
                }
                return result;
            }
            var typed = parsed as List<Dictionary<string, object>>;
            if (typed != null) return typed;
            return result;
        }

        public static double Number(Dictionary<string, object> record, string key, double fallback)
        {
            object value = Json.Get(record, key);
            if (value is double) return (double)value;
            if (value is long) return (double)(long)value;
            if (value is int) return (double)(int)value;
            return fallback;
        }

        public static string MaterialKey(Dictionary<string, object> record)
        {
            object ids = Json.Get(record, "ids");
            if (ids is Dictionary<string, object> && ((Dictionary<string, object>)ids).Count > 0)
                return Json.WriteCanonical(ids);
            string name = Json.GetString(record, "name") ?? "";
            return "name:" + name;
        }

        public static List<List<IGH_Goo>> PayloadsForObjects(
            DecodedFrame frame, HeldFrame held,
            List<Dictionary<string, object>> objects, StagePayloads payloads)
        {
            var result = new List<List<IGH_Goo>>();
            if (objects == null) return result;
            Dictionary<int, int> rowObjects = held == null
                ? new Dictionary<int, int>()
                : PlacementRowObjects(held.Sections);
            for (int index = 0; index < objects.Count; index++)
            {
                Dictionary<string, object> record = objects[index];
                var list = new List<IGH_Goo>();
                if (payloads != null)
                {
                    string kind = Json.GetString(record, "kind") ?? "geometry";
                    if (kind == "geometry")
                    {
                        object geometry = Json.Get(record, "geometry");
                        var geometryMap = geometry as Dictionary<string, object>;
                        if (geometryMap == null)
                        {
                            list.AddRange(payloads.BaseGeometry);
                        }
                        else
                        {
                            long definition = Json.GetLong(geometryMap, "definition");
                            int part = geometryMap.ContainsKey("part")
                                ? (int)Json.GetLong(geometryMap, "part") : 0;
                            DefinitionTable.Entry entry;
                            string problem;
                            int key = -1;
                            if (DefinitionTable.TryEntry(frame, definition, out entry, out problem)
                                && entry.Parts > 1)
                                key = part;
                            List<IGH_Goo> partPayloads = payloads.Part(definition, key);
                            if (partPayloads != null) list.AddRange(partPayloads);
                        }
                    }
                    else
                    {
                        int row;
                        if (rowObjects.TryGetValue(index, out row))
                        {
                            GH_InstanceReference reference;
                            if (payloads.TopLevelInstances.TryGetValue(row, out reference)
                                && reference != null)
                                list.Add(reference);
                        }
                    }
                }
                result.Add(list);
            }
            return result;
        }

        public static HashSet<int> TopLevelObjectIndices(
            HeldFrame held, List<Dictionary<string, object>> objects)
        {
            var result = new HashSet<int>();
            if (objects == null || objects.Count == 0) return result;
            if (held != null)
            {
                foreach (int index in PlacementRowObjects(held.Sections).Keys)
                    if (index >= 0 && index < objects.Count) result.Add(index);
            }
            for (int index = 0; index < objects.Count; index++)
            {
                Dictionary<string, object> record = objects[index];
                object geometry = Json.Get(record, "geometry");
                string kind = Json.GetString(record, "kind") ?? "geometry";
                if (kind == "geometry" && geometry is string
                    && (string)geometry == "base")
                    result.Add(index);
            }
            if (result.Count == 0)
                for (int index = 0; index < objects.Count; index++) result.Add(index);
            return result;
        }

        public static void CollectTree(
            GH_Structure<IGH_Goo> tree,
            List<StageObject> objects,
            List<StageMaterial> materials)
        {
            if (tree == null) return;
            foreach (IGH_Goo raw in tree.AllData(true))
            {
                StageObject obj = raw as StageObject;
                if (obj != null) { if (objects != null) objects.Add(obj); continue; }
                StageMaterial mat = raw as StageMaterial;
                if (mat != null && materials != null) materials.Add(mat);
            }
        }

        public static Dictionary<int, int> PlacementRowObjects(List<Section> sections)
        {
            var result = new Dictionary<int, int>();
            if (sections == null) return result;
            Section objectsSection = null;
            foreach (Section section in sections)
            {
                if (section != null && section.Name == "inst.object")
                {
                    objectsSection = section;
                    break;
                }
            }
            if (objectsSection == null || objectsSection.Dtype != "u32") return result;
            uint[] indices = objectsSection.ToU32();
            for (int row = 0; row < indices.Length; row++)
            {
                if (indices[row] != 0xFFFFFFFFu && !result.ContainsKey((int)indices[row]))
                    result[(int)indices[row]] = row;
            }
            return result;
        }

        public static bool IsMaterialIndexSection(string name)
        {
            if (string.IsNullOrEmpty(name)) return false;
            string relative = name;
            if (name.StartsWith("idef.", StringComparison.Ordinal))
            {
                string[] parts = name.Split(new char[] { '.' }, 4);
                if (parts.Length < 4) return false;
                relative = parts[3];
                if (parts[2].Length > 0 && parts[2][0] >= '0' && parts[2][0] <= '9')
                {
                    // multi-part idef.<i>.<p>.<rest>
                    string[] rest = name.Split(new char[] { '.' }, 5);
                    relative = rest.Length >= 5 ? rest[4] : "";
                }
            }
            return relative.StartsWith("mat.", StringComparison.Ordinal)
                && relative.EndsWith(".indices", StringComparison.Ordinal);
        }

        public static int MaterialIndexFor(
            Dictionary<string, object> record, List<Dictionary<string, object>> table)
        {
            string key = MaterialKey(record);
            for (int i = 0; i < table.Count; i++)
                if (MaterialKey(table[i]) == key) return i;
            return -1;
        }

        public static void BuildTrees(
            List<Dictionary<string, object>> objects,
            List<Dictionary<string, object>> collections,
            List<Dictionary<string, object>> materials,
            out GH_Structure<IGH_Goo> objectTree,
            out GH_Structure<IGH_Goo> materialTree)
        {
            BuildTrees(objects, collections, materials, null, null,
                out objectTree, out materialTree);
        }

        public static void BuildTrees(
            List<Dictionary<string, object>> objects,
            List<Dictionary<string, object>> collections,
            List<Dictionary<string, object>> materials,
            List<List<IGH_Goo>> payloads,
            out GH_Structure<IGH_Goo> objectTree,
            out GH_Structure<IGH_Goo> materialTree)
        {
            BuildTrees(objects, collections, materials, payloads, null,
                out objectTree, out materialTree);
        }

        public static void BuildTrees(
            List<Dictionary<string, object>> objects,
            List<Dictionary<string, object>> collections,
            List<Dictionary<string, object>> materials,
            List<List<IGH_Goo>> payloads,
            HashSet<int> topLevelIndices,
            out GH_Structure<IGH_Goo> objectTree,
            out GH_Structure<IGH_Goo> materialTree)
        {
            objectTree = new GH_Structure<IGH_Goo>();
            materialTree = new GH_Structure<IGH_Goo>();
            if (objects == null || objects.Count == 0) return;

            var pathKeys = new List<string>();
            var objectPaths = new List<string>();
            foreach (Dictionary<string, object> record in objects)
            {
                string key = PathKey(record, collections);
                objectPaths.Add(key);
                if (!pathKeys.Contains(key)) pathKeys.Add(key);
            }
            pathKeys.Sort(StringComparer.Ordinal);
            var branchByKey = new Dictionary<string, GH_Path>(StringComparer.Ordinal);
            for (int i = 0; i < pathKeys.Count; i++)
                branchByKey[pathKeys[i]] = new GH_Path(i);

            var materialBranches = new Dictionary<string, HashSet<string>>(StringComparer.Ordinal);
            for (int index = 0; index < objects.Count; index++)
            {
                Dictionary<string, object> record = objects[index];
                string pathKey = objectPaths[index];
                GH_Path path = branchByKey[pathKey];
                var goo = new StageObject(record, collections, materials, pathKey, index);
                if (payloads != null && index < payloads.Count && payloads[index] != null)
                    goo.SetPayloads(payloads[index]);
                if (topLevelIndices != null && !topLevelIndices.Contains(index))
                    goo.TopLevel = false;
                objectTree.Append(goo, path);
                HashSet<string> seen;
                if (!materialBranches.TryGetValue(pathKey, out seen))
                {
                    seen = new HashSet<string>(StringComparer.Ordinal);
                    materialBranches[pathKey] = seen;
                }
                var slots = Json.Get(record, "slots") as List<object>;
                if (slots == null || materials == null) continue;
                foreach (object slot in slots)
                {
                    if (!(slot is long)) continue;
                    long materialIndex = (long)slot;
                    if (materialIndex < 0 || materialIndex >= materials.Count) continue;
                    Dictionary<string, object> material = materials[(int)materialIndex];
                    string key = MaterialKey(material);
                    if (!seen.Add(key)) continue;
                    materialTree.Append(
                        new StageMaterial(material, (int)materialIndex, pathKey, materials),
                        path);
                }
            }
        }

        /// <summary>Reconcile Stage Out inputs into wire tables: de-duplicate
        /// materials by native ID, remap object slot indices, and preserve the
        /// incoming collection table.</summary>
        public static void EmitTables(
            List<StageObject> objects,
            List<StageMaterial> materials,
            out List<Dictionary<string, object>> objectTable,
            out List<Dictionary<string, object>> collectionTable,
            out List<Dictionary<string, object>> materialTable)
        {
            objectTable = new List<Dictionary<string, object>>();
            collectionTable = new List<Dictionary<string, object>>();
            materialTable = new List<Dictionary<string, object>>();
            if (objects == null || objects.Count == 0) return;

            foreach (StageObject goo in objects)
            {
                if (goo != null && goo.CollectionsTable != null && goo.CollectionsTable.Count > 0)
                {
                    collectionTable = goo.CollectionsTable;
                    break;
                }
            }

            foreach (StageMaterial material in materials ?? new List<StageMaterial>())
            {
                if (material == null || material.Record == null) continue;
                if (MaterialIndexFor(material.Record, materialTable) < 0)
                    materialTable.Add(CopyRecord(material.Record));
            }
            // Objects may be wired without the Materials output: recover any
            // referenced material records from the object's embedded table.
            foreach (StageObject goo in objects)
            {
                if (goo == null) continue;
                goo.EnsureMaterialTable(materialTable);
            }
            foreach (StageMaterial material in materials ?? new List<StageMaterial>())
            {
                if (material == null || material.Record == null) continue;
                int existing = MaterialIndexFor(material.Record, materialTable);
                if (existing >= 0) materialTable[existing] = CopyRecord(material.Record);
            }

            foreach (StageObject goo in objects)
            {
                if (goo == null) continue;
                Dictionary<string, object> record = CopyRecord(goo.Record);
                var oldSlots = Json.Get(record, "slots") as List<object>;
                var newSlots = new List<object>();
                if (oldSlots != null)
                {
                    List<Dictionary<string, object>> oldTable = goo.MaterialTable;
                    foreach (object slot in oldSlots)
                    {
                        if (!(slot is long) || oldTable == null
                            || (long)slot < 0 || (long)slot >= oldTable.Count)
                        {
                            newSlots.Add(slot);
                            continue;
                        }
                        Dictionary<string, object> oldMaterial = oldTable[(int)(long)slot];
                        string key = MaterialKey(oldMaterial);
                        int index = MaterialIndexFor(oldMaterial, materialTable);
                        if (index < 0)
                        {
                            materialTable.Add(CopyRecord(oldMaterial));
                            index = materialTable.Count - 1;
                        }
                        newSlots.Add((long)index);
                    }
                }
                record["slots"] = newSlots;
                objectTable.Add(record);
            }
        }
    }


    /// <summary>One authored object record carried through Grasshopper.</summary>
    public class StageObject : GH_Goo<Dictionary<string, object>>
    {
        public List<Dictionary<string, object>> CollectionsTable;
        public List<Dictionary<string, object>> MaterialTable;
        public string PathKey;
        public int Index;
        public IGH_Goo Payload;
        public List<IGH_Goo> Payloads = new List<IGH_Goo>();
        public bool TopLevel = true;

        public StageObject(Dictionary<string, object> record,
                           List<Dictionary<string, object>> collections,
                           List<Dictionary<string, object>> materials,
                           string pathKey, int index)
        {
            Value = record ?? new Dictionary<string, object>();
            CollectionsTable = collections;
            MaterialTable = materials;
            PathKey = pathKey ?? "";
            Index = index;
        }

        public void SetPayloads(IEnumerable<IGH_Goo> payloads)
        {
            Payloads = new List<IGH_Goo>();
            if (payloads != null)
            {
                foreach (IGH_Goo payload in payloads)
                    if (payload != null) Payloads.Add(payload);
            }
            Payload = Payloads.Count > 0 ? Payloads[0] : null;
        }

        public Dictionary<string, object> Record { get { return Value; } }
        public Dictionary<string, object> Ids
        {
            get { return Json.Get(Record, "ids") as Dictionary<string, object> ?? new Dictionary<string, object>(); }
        }
        public string Name { get { return Json.GetString(Record, "name") ?? ""; } }
        public string MaterializedAs { get { return Json.GetString(Record, "materialized_as") ?? ""; } }
        public string Kind { get { return Json.GetString(Record, "kind") ?? "geometry"; } }
        public Dictionary<string, object> Origin
        {
            get { return Json.Get(Record, "origin") as Dictionary<string, object>; }
        }
        public List<string> PrimaryPath
        {
            get { return ObjectRecords.PrimaryPath(Record, CollectionsTable); }
        }
        public List<string> Collections
        {
            get { return ObjectRecords.CollectionNames(Record, CollectionsTable); }
        }
        public List<int?> Slots
        {
            get
            {
                var result = new List<int?>();
                var raw = Json.Get(Record, "slots") as List<object>;
                if (raw == null) return result;
                foreach (object item in raw)
                {
                    if (item is long) result.Add((int)(long)item);
                    else result.Add(null);
                }
                return result;
            }
        }
        public List<Dictionary<string, object>> SlotMaterialIds
        {
            get
            {
                var result = new List<Dictionary<string, object>>();
                foreach (int? index in Slots)
                {
                    if (index.HasValue && MaterialTable != null
                        && index.Value >= 0 && index.Value < MaterialTable.Count)
                    {
                        result.Add(Json.Get(MaterialTable[index.Value], "ids")
                            as Dictionary<string, object>);
                    }
                    else result.Add(null);
                }
                return result;
            }
        }

        public StageObject WithRecord(Dictionary<string, object> record)
        {
            var updated = new StageObject(
                record ?? new Dictionary<string, object>(), CollectionsTable,
                MaterialTable, PathKey, Index);
            updated.Payload = Payload;
            updated.Payloads = new List<IGH_Goo>(Payloads);
            updated.TopLevel = TopLevel;
            return updated;
        }

        public void EnsureMaterialTable(List<Dictionary<string, object>> table)
        {
            if (MaterialTable == null || table == null) return;
            foreach (int? index in Slots)
            {
                if (!index.HasValue || index.Value < 0 || index.Value >= MaterialTable.Count)
                    continue;
                Dictionary<string, object> material = MaterialTable[index.Value];
                if (ObjectRecords.MaterialIndexFor(material, table) < 0)
                    table.Add(ObjectRecords.CopyRecord(material));
            }
        }

        public override IGH_Goo Duplicate()
        {
            var duplicate = new StageObject(
                ObjectRecords.CopyRecord(Record), CollectionsTable, MaterialTable,
                PathKey, Index);
            foreach (IGH_Goo payload in Payloads)
                if (payload != null) duplicate.Payloads.Add(payload.Duplicate());
            duplicate.Payload = duplicate.Payloads.Count > 0 ? duplicate.Payloads[0] : null;
            duplicate.TopLevel = TopLevel;
            return duplicate;
        }

        public override string TypeName { get { return "Stage Object"; } }
        public override string TypeDescription
        {
            get { return "An authored object record with identity, hierarchy and material slots"; }
        }
        public override bool IsValid { get { return Record != null; } }
        public override string ToString()
        {
            return string.IsNullOrEmpty(Name) ? "(unnamed object)" : Name;
        }
        public override object ScriptVariable()
        {
            return ObjectRecords.CopyRecord(Record);
        }
        public override bool CastFrom(object source)
        {
            var other = source as StageObject;
            if (other != null)
            {
                Value = ObjectRecords.CopyRecord(other.Record);
                CollectionsTable = other.CollectionsTable;
                MaterialTable = other.MaterialTable;
                PathKey = other.PathKey;
                Index = other.Index;
                return true;
            }
            var record = source as Dictionary<string, object>;
            if (record != null)
            {
                Value = ObjectRecords.CopyRecord(record);
                return true;
            }
            return false;
        }
        public override bool CastTo<T>(ref T target)
        {
            if (typeof(T) == typeof(StageObject))
            {
                target = (T)(object)this;
                return true;
            }
            if (typeof(T) == typeof(string))
            {
                target = (T)(object)ToString();
                return true;
            }
            foreach (IGH_Goo payload in Payloads)
            {
                if (payload is T)
                {
                    target = (T)(object)payload;
                    return true;
                }
                if (typeof(T) == typeof(Grasshopper.Rhinoceros.Model.ModelObject))
                {
                    var model = Grasshopper.Rhinoceros.Model.ModelObject.Cast(payload);
                    if (model != null)
                    {
                        target = (T)(object)model;
                        return true;
                    }
                }
                T cast;
                if (payload.CastTo<T>(out cast))
                {
                    target = cast;
                    return true;
                }
            }
            return false;
        }

        public override bool Write(GH_IWriter writer)
        {
            writer.SetString("record", Json.WriteCanonical(Record));
            writer.SetString("path", PathKey ?? "");
            writer.SetInt32("index", Index);
            if (CollectionsTable != null)
                writer.SetString("collections", Json.WriteCanonical(CollectionsTable));
            if (MaterialTable != null)
                writer.SetString("materials", Json.WriteCanonical(MaterialTable));
            return true;
        }

        public override bool Read(GH_IReader reader)
        {
            string text = "";
            if (reader.TryGetString("record", ref text))
            {
                Value = Json.Parse(text) as Dictionary<string, object>;
                if (Value == null) Value = new Dictionary<string, object>();
            }
            string path = "";
            if (reader.TryGetString("path", ref path)) PathKey = path;
            int index = 0;
            if (reader.TryGetInt32("index", ref index)) Index = index;
            if (reader.TryGetString("collections", ref text))
                CollectionsTable = ObjectRecords.RecordList(Json.Parse(text));
            if (reader.TryGetString("materials", ref text))
                MaterialTable = ObjectRecords.RecordList(Json.Parse(text));
            return Value != null;
        }
    }

    /// <summary>One canonical material record carried through Grasshopper.</summary>
    public class StageMaterial : GH_Goo<Dictionary<string, object>>
    {
        public int Index;
        public string PathKey;
        public List<Dictionary<string, object>> MaterialTable;

        public StageMaterial(Dictionary<string, object> record, int index,
                             string pathKey, List<Dictionary<string, object>> table)
        {
            Value = record ?? new Dictionary<string, object>();
            Index = index;
            PathKey = pathKey ?? "";
            MaterialTable = table;
        }

        public Dictionary<string, object> Record { get { return Value; } }
        public Dictionary<string, object> Ids
        {
            get { return Json.Get(Record, "ids") as Dictionary<string, object> ?? new Dictionary<string, object>(); }
        }
        public string Name { get { return Json.GetString(Record, "name") ?? ""; } }
        public double[] ViewportColorLinear
        {
            get { return NumberList(Json.Get(Record, "viewport_color")); }
        }
        public Color ViewportColor
        {
            get { return ColorSpace.FromLinear(ViewportColorLinear); }
        }
        public double[] BaseColor
        {
            get { return NumberList(Json.Get(Record, "base_color")); }
        }
        public double[] EmissionColor
        {
            get { return NumberList(Json.Get(Record, "emission_color")); }
        }
        public double Metallic { get { return ObjectRecords.Number(Record, "metallic", 0.0); } }
        public double Roughness { get { return ObjectRecords.Number(Record, "roughness", 0.5); } }
        public double Alpha { get { return ObjectRecords.Number(Record, "alpha", 1.0); } }
        public double EmissionStrength
        {
            get { return ObjectRecords.Number(Record, "emission_strength", 0.0); }
        }

        public static double[] NumberList(object raw)
        {
            var list = raw as List<object>;
            if (list == null) return new double[0];
            var result = new double[list.Count];
            for (int i = 0; i < list.Count; i++)
            {
                if (list[i] is double) result[i] = (double)list[i];
                else if (list[i] is long) result[i] = (double)(long)list[i];
            }
            return result;
        }

        public static List<object> JsonNumbers(IList<double> values)
        {
            var result = new List<object>();
            if (values == null) return result;
            foreach (double value in values) result.Add(value);
            return result;
        }

        public StageMaterial WithRecord(Dictionary<string, object> record)
        {
            return new StageMaterial(record ?? new Dictionary<string, object>(),
                Index, PathKey, MaterialTable);
        }

        public override IGH_Goo Duplicate()
        {
            return new StageMaterial(ObjectRecords.CopyRecord(Record), Index,
                PathKey, MaterialTable);
        }

        public override string TypeName { get { return "Stage Material"; } }
        public override string TypeDescription
        {
            get { return "A Stageloom material record (viewport colour and PBR subset)"; }
        }
        public override bool IsValid { get { return Record != null; } }
        public override string ToString()
        {
            return string.IsNullOrEmpty(Name) ? "(unnamed material)" : Name;
        }
        public override object ScriptVariable()
        {
            return ObjectRecords.CopyRecord(Record);
        }
        public override bool CastFrom(object source)
        {
            var other = source as StageMaterial;
            if (other != null)
            {
                Value = ObjectRecords.CopyRecord(other.Record);
                Index = other.Index;
                PathKey = other.PathKey;
                MaterialTable = other.MaterialTable;
                return true;
            }
            var record = source as Dictionary<string, object>;
            if (record != null)
            {
                Value = ObjectRecords.CopyRecord(record);
                return true;
            }
            return false;
        }
        public override bool CastTo<T>(ref T target)
        {
            if (typeof(T) == typeof(StageMaterial))
            {
                target = (T)(object)this;
                return true;
            }
            if (typeof(T) == typeof(string))
            {
                target = (T)(object)ToString();
                return true;
            }
            if (typeof(T) == typeof(GH_Colour))
            {
                target = (T)(object)new GH_Colour(ViewportColor);
                return true;
            }
            return false;
        }

        public override bool Write(GH_IWriter writer)
        {
            writer.SetString("record", Json.WriteCanonical(Record));
            writer.SetInt32("index", Index);
            writer.SetString("path", PathKey ?? "");
            if (MaterialTable != null)
                writer.SetString("table", Json.WriteCanonical(MaterialTable));
            return true;
        }

        public override bool Read(GH_IReader reader)
        {
            string text = "";
            if (reader.TryGetString("record", ref text))
            {
                Value = Json.Parse(text) as Dictionary<string, object>;
                if (Value == null) Value = new Dictionary<string, object>();
            }
            int index = 0;
            if (reader.TryGetInt32("index", ref index)) Index = index;
            string path = "";
            if (reader.TryGetString("path", ref path)) PathKey = path;
            if (reader.TryGetString("table", ref text))
                MaterialTable = ObjectRecords.RecordList(Json.Parse(text));
            return Value != null;
        }
    }
}
