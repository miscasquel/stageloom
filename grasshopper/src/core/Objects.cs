// Protocol v1 `objects/1` metadata tables (objects, collections, materials)
// and optional per-element material index descriptors. Pure CLR values, no
// RhinoCommon/Grasshopper: the C# twin of blender/stageloom/core/objects.py.

using System;
using System.Collections.Generic;

namespace Stageloom.Core
{
    public static class ObjectMetadata
    {
        public const string Objects1Capability = "objects/1";
        public const string PlatformBlender = "blender";
        public const string PlatformRhino = "rhino";

        private static readonly Dictionary<string, string> MaterialDomains =
            new Dictionary<string, string>(StringComparer.Ordinal)
            {
                { "mesh", "FACE" },
                { "subd", "FACE" },
                { "crv", "CURVE" },
                { "pts", "POINT" },
            };

        public static bool HasMetadata(Dictionary<string, object> header)
        {
            if (header == null) return false;
            return header.ContainsKey("objects") || header.ContainsKey("collections")
                || header.ContainsKey("materials");
        }

        private static List<object> ListOf(Dictionary<string, object> header, string key,
                                           bool required)
        {
            object value;
            if (!header.TryGetValue(key, out value) || value == null)
            {
                if (required) throw new FrameException("bad_frame", key + " table is missing");
                return null;
            }
            var list = value as List<object>;
            if (list == null)
                throw new FrameException("bad_frame", key + " table must be an array");
            return list;
        }

        private static bool IsIndex(object value, int limit)
        {
            if (value is long)
            {
                long v = (long)value;
                return v >= 0 && v < limit;
            }
            return false;
        }

        private static int RequiredIndex(object value, int limit, string where)
        {
            if (!IsIndex(value, limit))
                throw new FrameException("bad_frame",
                    where + " references index " + Convert.ToString(value)
                    + " outside 0.." + (limit - 1));
            return (int)(long)value;
        }

        private static void IndexList(Dictionary<string, object> record, string key,
                                      int limit, string where)
        {
            object raw;
            List<object> list = record.TryGetValue(key, out raw) ? raw as List<object> : null;
            if (list == null) throw new FrameException("bad_frame", where + "." + key + " must be a list");
            for (int i = 0; i < list.Count; i++)
                RequiredIndex(list[i], limit, where + "." + key);
        }

        private static void CheckIds(object value, string where)
        {
            if (value == null) return;
            var map = value as Dictionary<string, object>;
            if (map == null) throw new FrameException("bad_frame", where + " must be an object");
            foreach (KeyValuePair<string, object> entry in map)
            {
                if (string.IsNullOrEmpty(entry.Key) || !(entry.Value is string)
                    || string.IsNullOrEmpty((string)entry.Value))
                    throw new FrameException("bad_frame",
                        where + " must map non-empty strings to non-empty strings");
            }
        }

        private static void CheckCycles(List<object> collections)
        {
            var visiting = new HashSet<int>();
            var done = new HashSet<int>();
            for (int i = 0; i < collections.Count; i++) Visit(i, collections, visiting, done);
        }

        private static void Visit(int index, List<object> collections,
                                  HashSet<int> visiting, HashSet<int> done)
        {
            if (visiting.Contains(index))
                throw new FrameException("bad_frame", "collection cycle at collection " + index);
            if (done.Contains(index)) return;
            visiting.Add(index);
            var record = collections[index] as Dictionary<string, object>;
            object raw;
            List<object> children = record.TryGetValue("children", out raw)
                ? raw as List<object> : null;
            if (children != null)
                foreach (object child in children) Visit((int)(long)child, collections, visiting, done);
            visiting.Remove(index);
            done.Add(index);
        }

        private static void CheckColor(object value, string where)
        {
            var list = value as List<object>;
            if (list == null || list.Count != 4)
                throw new FrameException("bad_frame", where + " must be four finite numbers");
            foreach (object item in list)
            {
                if (!(item is double) && !(item is long))
                    throw new FrameException("bad_frame", where + " must be four finite numbers");
                if (item is double && (double.IsNaN((double)item) || double.IsInfinity((double)item)))
                    throw new FrameException("bad_frame", where + " must be four finite numbers");
            }
        }

        private static void CheckTransform(object value, string where)
        {
            var list = value as List<object>;
            if (list == null || list.Count != 16)
                throw new FrameException("bad_frame",
                    where + " must be a list of 16 finite numbers");
            foreach (object item in list)
            {
                if (!(item is double) && !(item is long))
                    throw new FrameException("bad_frame",
                        where + " must be a list of 16 finite numbers");
                if (item is double && (double.IsNaN((double)item) || double.IsInfinity((double)item)))
                    throw new FrameException("bad_frame",
                        where + " must be a list of 16 finite numbers");
            }
        }

        /// <summary>Validate the optional metadata tables; returns parsed
        /// collections/objects/materials and the valid material descriptors.
        /// Malformed individual material descriptors are noted and skipped;
        /// structural problems are bad_frame.</summary>
        public static void Validate(Dictionary<string, object> header,
                                    List<object> definitions,
                                    Action<string> note,
                                    out List<Dictionary<string, object>> objects,
                                    out List<Dictionary<string, object>> collections,
                                    out List<Dictionary<string, object>> materials,
                                    out List<Dictionary<string, object>> materialIndices)
        {
            objects = new List<Dictionary<string, object>>();
            collections = new List<Dictionary<string, object>>();
            materials = new List<Dictionary<string, object>>();
            materialIndices = new List<Dictionary<string, object>>();
            List<object> rawObjects = ListOf(header, "objects", false);
            List<object> rawCollections = ListOf(header, "collections", false);
            List<object> rawMaterials = ListOf(header, "materials", false);
            if (rawObjects == null && rawCollections == null && rawMaterials == null) return;
            if (rawObjects == null) rawObjects = new List<object>();
            if (rawCollections == null) rawCollections = new List<object>();
            if (rawMaterials == null) rawMaterials = new List<object>();

            for (int i = 0; i < rawMaterials.Count; i++)
            {
                var record = rawMaterials[i] as Dictionary<string, object>;
                string where = "materials[" + i + "]";
                if (record == null) throw new FrameException("bad_frame", where + " is not an object");
                object ids;
                if (record.TryGetValue("ids", out ids)) CheckIds(ids, where + ".ids");
                string name = Json.GetString(record, "name");
                if (name == null) throw new FrameException("bad_frame", where + ".name must be a string");
                CheckColor(Json.Get(record, "viewport_color"), where + ".viewport_color");
                object baseValue;
                if (record.TryGetValue("base_color", out baseValue) && baseValue != null)
                    CheckColor(baseValue, where + ".base_color");
                object emissionValue;
                if (record.TryGetValue("emission_color", out emissionValue) && emissionValue != null)
                    CheckColor(emissionValue, where + ".emission_color");
                materials.Add(record);
            }

            for (int i = 0; i < rawCollections.Count; i++)
            {
                var record = rawCollections[i] as Dictionary<string, object>;
                string where = "collections[" + i + "]";
                if (record == null) throw new FrameException("bad_frame", where + " is not an object");
                object ids;
                if (record.TryGetValue("ids", out ids)) CheckIds(ids, where + ".ids");
                string name = Json.GetString(record, "name");
                if (string.IsNullOrEmpty(name))
                    throw new FrameException("bad_frame", where + ".name must be a non-empty string");
                IndexList(record, "parents", rawCollections.Count, where);
                IndexList(record, "children", rawCollections.Count, where);
                IndexList(record, "objects", rawObjects.Count, where);
                collections.Add(record);
            }
            CheckCycles(rawCollections);

            for (int i = 0; i < rawObjects.Count; i++)
            {
                var record = rawObjects[i] as Dictionary<string, object>;
                string where = "objects[" + i + "]";
                if (record == null) throw new FrameException("bad_frame", where + " is not an object");
                object ids;
                if (record.TryGetValue("ids", out ids)) CheckIds(ids, where + ".ids");
                object origin;
                if (record.TryGetValue("origin", out origin)) CheckIds(origin, where + ".origin");
                object transform;
                if (record.TryGetValue("transform", out transform) && transform != null)
                    CheckTransform(transform, where + ".transform");
                IndexList(record, "collections", rawCollections.Count, where);
                string kind = Json.GetString(record, "kind");
                if (kind == null) kind = "geometry";
                if (kind != "geometry" && kind != "instance")
                    throw new FrameException("bad_frame", where + ".kind must be geometry or instance");
                object geometry;
                if (kind == "geometry" && record.TryGetValue("geometry", out geometry))
                {
                    var geo = geometry as Dictionary<string, object>;
                    if (geo != null)
                    {
                        object def;
                        if (!geo.TryGetValue("definition", out def) || !(def is long) || (long)def < 0)
                            throw new FrameException("bad_frame",
                                where + ".geometry.definition must be a non-negative integer");
                        if (definitions != null && (long)def >= definitions.Count)
                            throw new FrameException("bad_frame",
                                where + ".geometry.definition is outside the definitions table");
                        object part;
                        if (geo.TryGetValue("part", out part)
                            && (!(part is long) || (long)part < 0))
                            throw new FrameException("bad_frame",
                                where + ".geometry.part must be a non-negative integer");
                    }
                    else if (!(geometry is string) || (string)geometry != "base")
                        throw new FrameException("bad_frame",
                            where + ".geometry must be 'base' or an object");
                }
                if (kind == "instance")
                {
                    var instance = Json.Get(record, "instance") as Dictionary<string, object>;
                    object def;
                    if (instance == null || !instance.TryGetValue("definition", out def)
                        || !(def is long) || (long)def < 0)
                        throw new FrameException("bad_frame",
                            where + ".instance must carry a definition index");
                    if (definitions != null && (long)def >= definitions.Count)
                        throw new FrameException("bad_frame",
                            where + ".instance.definition is outside the definitions table");
                }
                object rawSlots;
                if (record.TryGetValue("slots", out rawSlots))
                {
                    var slots = rawSlots as List<object>;
                    if (slots == null)
                        throw new FrameException("bad_frame", where + ".slots must be a list");
                    foreach (object slot in slots)
                    {
                        if (slot == null) continue;
                        RequiredIndex(slot, materials.Count, where + ".slots");
                    }
                }
                objects.Add(record);
            }

            ValidateMaterialIndices(header, definitions, note, materialIndices);
        }

        private static void ValidateMaterialIndices(Dictionary<string, object> header,
                                                    List<object> definitions,
                                                    Action<string> note,
                                                    List<Dictionary<string, object>> materialIndices)
        {
            object raw;
            if (!header.TryGetValue("material_indices", out raw) || raw == null) return;
            var list = raw as List<object>;
            if (list == null)
                throw new FrameException("bad_frame", "material_indices must be an array");
            for (int position = 0; position < list.Count; position++)
            {
                var descriptor = list[position] as Dictionary<string, object>;
                if (descriptor == null)
                    throw new FrameException("bad_frame",
                        "material_indices[" + position + "] is not an object");
                string section = Json.GetString(descriptor, "section");
                if (string.IsNullOrEmpty(section))
                    throw new FrameException("bad_frame",
                        "material_indices[" + position + "].section must be a non-empty string");
                object defObj;
                bool hasDef = descriptor.TryGetValue("definition", out defObj) && defObj != null;
                int definition = -1;
                if (hasDef)
                {
                    if (!(defObj is long) || (long)defObj < 0)
                        throw new FrameException("bad_frame",
                            "material_indices[" + position + "].definition must be a non-negative integer");
                    definition = (int)(long)defObj;
                    if (definitions != null && definition >= definitions.Count)
                        throw new FrameException("bad_frame",
                            "material_indices[" + position + "].definition is outside the definitions table");
                }
                object partObj;
                bool hasPart = descriptor.TryGetValue("part", out partObj) && partObj != null;
                int part = -1;
                if (hasPart)
                {
                    if (!(partObj is long) || (long)partObj < 0)
                        throw new FrameException("bad_frame",
                            "material_indices[" + position + "].part must be a non-negative integer");
                    part = (int)(long)partObj;
                }
                string prefix = "";
                if (definition >= 0)
                {
                    int parts = 1;
                    if (definitions != null && definition < definitions.Count)
                    {
                        var entry = definitions[definition] as Dictionary<string, object>;
                        object partsObj;
                        if (entry != null && entry.TryGetValue("parts", out partsObj)
                            && partsObj is long) parts = (int)(long)partsObj;
                    }
                    if (parts > 1)
                    {
                        if (!hasPart || part >= parts)
                            throw new FrameException("bad_frame",
                                "material_indices[" + position + "].part is outside definition " + definition);
                        prefix = "idef." + definition + "." + part + ".";
                    }
                    else
                    {
                        if (hasPart)
                            throw new FrameException("bad_frame",
                                "material_indices[" + position + "] names a part on single-part definition " + definition);
                        prefix = "idef." + definition + ".";
                    }
                }
                else if (hasPart)
                {
                    throw new FrameException("bad_frame",
                        "material_indices[" + position + "] has a part without a definition");
                }
                if (!section.StartsWith(prefix, StringComparison.Ordinal))
                    throw new FrameException("bad_frame",
                        "material_indices[" + position + "] section does not match its target prefix");
                string rest = section.Substring(prefix.Length);
                string[] tokens = rest.Split('.');
                if (tokens.Length != 3 || tokens[0] != "mat" || tokens[2] != "indices"
                    || !TryCanonicalIndex(tokens[1]))
                    throw new FrameException("bad_frame",
                        "material_indices[" + position + "] section is not a mat.<j>.indices namespace");
                string group = Json.GetString(descriptor, "group");
                string domain = Json.GetString(descriptor, "domain");
                string expectedDomain;
                if (group == null || !MaterialDomains.TryGetValue(group, out expectedDomain))
                {
                    if (note != null)
                        note("material index descriptor " + position + " has unknown group; skipped");
                    continue;
                }
                if (domain != expectedDomain)
                {
                    if (note != null)
                        note("material index descriptor " + position + " has wrong domain; skipped");
                    continue;
                }
                object countObj;
                if (!descriptor.TryGetValue("count", out countObj) || !(countObj is long)
                    || (long)countObj < 0)
                {
                    if (note != null)
                        note("material index descriptor " + position + " has invalid count; skipped");
                    continue;
                }
                materialIndices.Add(descriptor);
            }
        }

        private static bool TryCanonicalIndex(string token)
        {
            if (string.IsNullOrEmpty(token)) return false;
            if (token.Length > 1 && token[0] == '0') return false;
            for (int i = 0; i < token.Length; i++)
                if (token[i] < '0' || token[i] > '9') return false;
            int value;
            return int.TryParse(token, System.Globalization.NumberStyles.None,
                System.Globalization.CultureInfo.InvariantCulture, out value) && value >= 0;
        }

        /// <summary>Canonical JSON strings to fold into the geometry/output
        /// hashes, in output-hash append order. Null entries are absent.</summary>
        public static void HashJson(Dictionary<string, object> header,
                                    out string objectsJson, out string collectionsJson,
                                    out string materialsJson, out string materialIndicesJson)
        {
            objectsJson = JsonValue(header, "objects");
            collectionsJson = JsonValue(header, "collections");
            materialsJson = JsonValue(header, "materials");
            materialIndicesJson = JsonValue(header, "material_indices");
        }

        private static string JsonValue(Dictionary<string, object> header, string key)
        {
            if (header == null) return null;
            object value;
            if (!header.TryGetValue(key, out value) || value == null) return null;
            return Json.WriteCanonical(value);
        }
    }
}
