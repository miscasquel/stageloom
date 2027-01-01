// Native-object carrier for objects/1: Stage In/Out attach metadata as
// namespaced UserText on native Grasshopper ModelObjects. No custom object goo
// type is exposed to users.

using System;
using System.Collections.Generic;
using Grasshopper.Kernel.Types;
using Grasshopper.Rhinoceros;
using Grasshopper.Rhinoceros.Model;
using Rhino.Geometry;
using Stageloom.Core;

namespace Stageloom
{
    public sealed class StageAttachment
    {
        public Dictionary<string, object> Record;
        public List<Dictionary<string, object>> Collections;
        public List<Dictionary<string, object>> Materials;
        public string MetadataJson;
    }

    public static class StageObjectCarrier
    {
        public const string MetadataKey = "stageloom.metadata";
        public const string MetadataFormat = "stageloom/1";

        public static string CreateAttachment(
            Dictionary<string, object> record,
            List<Dictionary<string, object>> collections,
            List<Dictionary<string, object>> materials)
        {
            if (record == null) return "";
            var packet = new Dictionary<string, object>();
            packet["format"] = MetadataFormat;
            packet["object"] = record;
            packet["collections"] = collections ?? new List<Dictionary<string, object>>();
            packet["materials"] = materials ?? new List<Dictionary<string, object>>();
            return Json.WriteCanonical(packet);
        }

        public static StageAttachment ParseAttachment(string text)
        {
            if (string.IsNullOrEmpty(text)) return null;
            try
            {
                var packet = Json.Parse(text) as Dictionary<string, object>;
                if (packet == null) return null;
                string format = Json.GetString(packet, "format");
                if (format != null && format != MetadataFormat) return null;
                var record = Json.Get(packet, "object") as Dictionary<string, object>;
                if (record == null) return null;
                var attachment = new StageAttachment();
                attachment.MetadataJson = text;
                attachment.Record = record;
                attachment.Collections = RecordList(Json.Get(packet, "collections"));
                attachment.Materials = RecordList(Json.Get(packet, "materials"));
                return attachment;
            }
            catch (JsonException)
            {
                return null;
            }
        }

        private static List<Dictionary<string, object>> RecordList(object raw)
        {
            var result = new List<Dictionary<string, object>>();
            var list = raw as List<object>;
            if (list == null) return result;
            foreach (object item in list)
            {
                var record = item as Dictionary<string, object>;
                if (record != null) result.Add(record);
            }
            return result;
        }

        public static string GetMetadata(IGH_Goo goo)
        {
            var model = goo as ModelObject;
            if (model == null) return "";
            string value;
            if (model.UserText != null && model.UserText.TryGetValue(MetadataKey, out value))
                return value ?? "";
            return "";
        }

        public static IGH_Goo UnwrapGeometry(ModelObject model)
        {
            if (model == null) return null;
            GH_InstanceReference instance;
            if (model.CastTo<GH_InstanceReference>(out instance) && instance != null)
                return instance;
            GH_Mesh mesh;
            if (model.CastTo<GH_Mesh>(out mesh) && mesh != null) return mesh;
            GH_SubD subd;
            if (model.CastTo<GH_SubD>(out subd) && subd != null) return subd;
            GH_Curve curve;
            if (model.CastTo<GH_Curve>(out curve) && curve != null) return curve;
            GH_Brep brep;
            if (model.CastTo<GH_Brep>(out brep) && brep != null) return brep;
            GH_PointCloud cloud;
            if (model.CastTo<GH_PointCloud>(out cloud) && cloud != null) return cloud;
            Mesh rawMesh;
            if (model.CastTo<Mesh>(out rawMesh) && rawMesh != null) return new GH_Mesh(rawMesh);
            SubD rawSubd;
            if (model.CastTo<SubD>(out rawSubd) && rawSubd != null) return new GH_SubD(rawSubd);
            Curve rawCurve;
            if (model.CastTo<Curve>(out rawCurve) && rawCurve != null) return new GH_Curve(rawCurve);
            Brep rawBrep;
            if (model.CastTo<Brep>(out rawBrep) && rawBrep != null) return new GH_Brep(rawBrep);
            PointCloud rawCloud;
            if (model.CastTo<PointCloud>(out rawCloud) && rawCloud != null)
                return new GH_PointCloud(rawCloud);
            return null;
        }

        public static ModelObject Attach(IGH_Goo geometry, string metadata)
        {
            if (geometry == null) return null;
            ModelObject existing = geometry as ModelObject;
            if (existing == null) existing = ModelObject.Cast(geometry);
            if (existing == null) return null;

            var attributes = existing.ToAttributes();
            if (attributes == null) return existing;
            var pairs = new List<KeyValuePair<string, string>>();
            if (existing.UserText != null)
            {
                foreach (KeyValuePair<string, string> pair in existing.UserText)
                {
                    if (pair.Key == MetadataKey) continue;
                    pairs.Add(pair);
                }
            }
            if (!string.IsNullOrEmpty(metadata))
                pairs.Add(new KeyValuePair<string, string>(MetadataKey, metadata));
            attributes.UserText = new ModelUserText(pairs);

            StageAttachment attachment = ParseAttachment(metadata);
            if (attachment != null)
            {
                string name = Json.GetString(attachment.Record, "name");
                if (!string.IsNullOrEmpty(name))
                    attributes.Name = name;
                List<string> path = PrimaryPath(attachment.Record, attachment.Collections);
                if (path.Count > 0)
                {
                    var layerAttributes = new ModelLayer.Attributes();
                    layerAttributes.Name = path[path.Count - 1];
                    layerAttributes.Path = string.Join("::", path.ToArray());
                    attributes.Layer = new ModelLayer(layerAttributes);
                }
            }
            return new ModelObject(attributes);
        }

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
            if (indices != null && collections != null && indices.Count > 0
                && indices[0] is long)
            {
                long index = (long)indices[0];
                if (index >= 0 && index < collections.Count)
                {
                    string name = Json.GetString(collections[(int)index], "name");
                    if (!string.IsNullOrEmpty(name)) result.Add(name);
                }
            }
            return result;
        }

        public static bool IsMaterialIndexSection(string name)
        {
            if (string.IsNullOrEmpty(name)) return false;
            string relative = name;
            if (name.StartsWith("idef.", StringComparison.Ordinal))
            {
                string[] parts = name.Split(new char[] { '.' }, 5);
                if (parts.Length < 4) return false;
                if (parts[2].Length > 0 && parts[2][0] >= '0' && parts[2][0] <= '9')
                    relative = parts.Length >= 5 ? parts[4] : "";
                else relative = parts[3];
            }
            return relative.StartsWith("mat.", StringComparison.Ordinal)
                && relative.EndsWith(".indices", StringComparison.Ordinal);
        }

        public static string MaterialKey(Dictionary<string, object> record)
        {
            object ids = Json.Get(record, "ids");
            if (ids is Dictionary<string, object>
                && ((Dictionary<string, object>)ids).Count > 0)
                return Json.WriteCanonical(ids);
            return "name:" + (Json.GetString(record, "name") ?? "");
        }

        /// <summary>Collect attachments from native inputs (including nested
        /// block definitions) into canonical wire tables.</summary>
        public static void CollectTables(
            IEnumerable<IGH_Goo> inputs,
            out List<Dictionary<string, object>> objectTable,
            out List<Dictionary<string, object>> collectionTable,
            out List<Dictionary<string, object>> materialTable)
        {
            var attachments = new List<StageAttachment>();
            var visited = new HashSet<object>(new ReferenceComparer());
            foreach (IGH_Goo goo in inputs ?? new List<IGH_Goo>())
                CollectGoo(goo, attachments, visited);
            BuildTables(attachments, out objectTable, out collectionTable, out materialTable);
        }

        private sealed class ReferenceComparer : IEqualityComparer<object>
        {
            public new bool Equals(object x, object y) { return object.ReferenceEquals(x, y); }
            public int GetHashCode(object obj)
            {
                return System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(obj);
            }
        }

        private static void CollectGoo(IGH_Goo goo, List<StageAttachment> attachments,
                                       HashSet<object> visited)
        {
            if (goo == null) return;
            object identity = goo;
            if (visited.Contains(identity)) return;
            visited.Add(identity);
            StageAttachment attachment = ParseAttachment(GetMetadata(goo));
            if (attachment != null) attachments.Add(attachment);
            ModelObject model = goo as ModelObject;
            if (model != null)
            {
                GH_InstanceReference reference;
                if (model.CastTo<GH_InstanceReference>(out reference) && reference != null)
                    CollectGoo(reference, attachments, visited);
                return;
            }
            GH_InstanceReference instance = goo as GH_InstanceReference;
            if (instance != null && instance.InstanceDefinition != null
                && instance.InstanceDefinition.Objects != null)
            {
                foreach (ModelObject member in instance.InstanceDefinition.Objects)
                    CollectGoo(member, attachments, visited);
            }
        }

        private static void BuildTables(
            List<StageAttachment> attachments,
            out List<Dictionary<string, object>> objectTable,
            out List<Dictionary<string, object>> collectionTable,
            out List<Dictionary<string, object>> materialTable)
        {
            objectTable = new List<Dictionary<string, object>>();
            collectionTable = new List<Dictionary<string, object>>();
            materialTable = new List<Dictionary<string, object>>();
            var materialIndex = new Dictionary<string, int>(StringComparer.Ordinal);
            foreach (StageAttachment attachment in attachments)
            {
                foreach (Dictionary<string, object> material in attachment.Materials)
                {
                    if (material == null) continue;
                    string key = MaterialKey(material);
                    int existing;
                    if (!materialIndex.TryGetValue(key, out existing))
                    {
                        materialIndex[key] = materialTable.Count;
                        materialTable.Add(Json.Parse(Json.WriteCanonical(material))
                            as Dictionary<string, object>);
                    }
                }
            }
            var collectionIndex = new Dictionary<string, int>(StringComparer.Ordinal);
            foreach (StageAttachment attachment in attachments)
            {
                for (int i = 0; i < attachment.Collections.Count; i++)
                {
                    Dictionary<string, object> record = attachment.Collections[i];
                    if (record == null) continue;
                    string key = Json.WriteCanonical(record);
                    if (!collectionIndex.ContainsKey(key))
                    {
                        collectionIndex[key] = collectionTable.Count;
                        collectionTable.Add(Json.Parse(key) as Dictionary<string, object>);
                    }
                }
            }
            // Remap collection parent/child indices through their canonical
            // records when the attachment's local table is reordered.
            var localCollectionMaps = new Dictionary<StageAttachment, int[]>();
            foreach (StageAttachment attachment in attachments)
            {
                var map = new int[attachment.Collections.Count];
                for (int i = 0; i < map.Length; i++)
                {
                    string key = Json.WriteCanonical(attachment.Collections[i]);
                    map[i] = collectionIndex.ContainsKey(key) ? collectionIndex[key] : -1;
                }
                localCollectionMaps[attachment] = map;
            }
            // Fill collection parent/child/objects relationships using remaps.
            foreach (Dictionary<string, object> coll in collectionTable)
            {
                coll["parents"] = new List<object>();
                coll["children"] = new List<object>();
                coll["objects"] = new List<object>();
            }
            for (int a = 0; a < attachments.Count; a++)
            {
                StageAttachment attachment = attachments[a];
                int[] map = localCollectionMaps[attachment];
                for (int i = 0; i < attachment.Collections.Count; i++)
                {
                    int target = map[i];
                    if (target < 0) continue;
                    Dictionary<string, object> source = attachment.Collections[i];
                    var parents = Json.Get(source, "parents") as List<object>;
                    var targetParents = collectionTable[target]["parents"] as List<object>;
                    if (parents != null)
                    {
                        foreach (object parent in parents)
                        {
                            if (parent is long && (long)parent >= 0 && (long)parent < map.Length)
                            {
                                int p = map[(int)(long)parent];
                                if (p >= 0 && !targetParents.Contains((long)p))
                                {
                                    targetParents.Add((long)p);
                                    var children = collectionTable[p]["children"] as List<object>;
                                    if (!children.Contains((long)target))
                                        children.Add((long)target);
                                }
                            }
                        }
                    }
                }
            }
            for (int a = 0; a < attachments.Count; a++)
            {
                StageAttachment attachment = attachments[a];
                Dictionary<string, object> record =
                    Json.Parse(Json.WriteCanonical(attachment.Record)) as Dictionary<string, object>;
                var slots = Json.Get(record, "slots") as List<object>;
                if (slots != null)
                {
                    var remapped = new List<object>();
                    foreach (object slot in slots)
                    {
                        if (slot is long && (long)slot >= 0
                            && (long)slot < attachment.Materials.Count)
                        {
                            string key = MaterialKey(attachment.Materials[(int)(long)slot]);
                            int target;
                            remapped.Add(materialIndex.TryGetValue(key, out target)
                                ? (long)target : (object)null);
                        }
                        else remapped.Add(null);
                    }
                    record["slots"] = remapped;
                }
                var memberships = Json.Get(record, "collections") as List<object>;
                int[] map2 = localCollectionMaps[attachment];
                if (memberships != null)
                {
                    var remapped = new List<object>();
                    foreach (object item in memberships)
                    {
                        if (item is long && (long)item >= 0 && (long)item < map2.Length
                            && map2[(int)(long)item] >= 0)
                            remapped.Add((long)map2[(int)(long)item]);
                    }
                    record["collections"] = remapped;
                }
                int objectIndex = objectTable.Count;
                objectTable.Add(record);
                var recordCollections = Json.Get(record, "collections") as List<object>;
                if (recordCollections != null)
                {
                    foreach (object item in recordCollections)
                    {
                        if (!(item is long)) continue;
                        long collIndex = (long)item;
                        if (collIndex < 0 || collIndex >= collectionTable.Count) continue;
                        var members = collectionTable[(int)collIndex]["objects"] as List<object>;
                        if (!members.Contains((long)objectIndex))
                            members.Add((long)objectIndex);
                    }
                }
            }
        }
    }
}
