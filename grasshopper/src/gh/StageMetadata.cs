// Stage In mapping from wire object records to native ModelObject payload
// scopes.

using System;
using System.Collections.Generic;
using System.Globalization;
using Rhino.Geometry;
using Stageloom.Core;

namespace Stageloom
{
    /// <summary>Maps Stage In frame object records to payload geometry scopes
    /// so every ModelObject carries its own metadata attachment.</summary>
    public sealed class StageMetadataProvider
    {
        private readonly List<Dictionary<string, object>> _objects;
        private readonly List<Dictionary<string, object>> _collections;
        private readonly List<Dictionary<string, object>> _materials;
        private readonly List<string> _attachments = new List<string>();
        private readonly Dictionary<string, List<int>> _definitionObjects =
            new Dictionary<string, List<int>>(StringComparer.Ordinal);
        private readonly List<int> _baseObjects = new List<int>();
        private readonly Dictionary<int, string> _syntheticPlacements =
            new Dictionary<int, string>();
        private readonly Dictionary<int, int> _rowObjects =
            new Dictionary<int, int>();
        private readonly Dictionary<long, Dictionary<int, int>> _nestedRowObjects =
            new Dictionary<long, Dictionary<int, int>>();
        private readonly Dictionary<long, Dictionary<int, string>> _nestedSyntheticPlacements =
            new Dictionary<long, Dictionary<int, string>>();

        public StageMetadataProvider(
            List<Dictionary<string, object>> objects,
            List<Dictionary<string, object>> collections,
            List<Dictionary<string, object>> materials,
            List<Section> sections,
            List<object> definitions = null)
        {
            _objects = objects ?? new List<Dictionary<string, object>>();
            _collections = collections ?? new List<Dictionary<string, object>>();
            _materials = materials ?? new List<Dictionary<string, object>>();
            for (int index = 0; index < _objects.Count; index++)
            {
                _attachments.Add(StageObjectCarrier.CreateAttachment(
                    _objects[index], _collections, _materials));
                Dictionary<string, object> record = _objects[index];
                string kind = Json.GetString(record, "kind") ?? "geometry";
                object geometry = Json.Get(record, "geometry");
                var geometryMap = geometry as Dictionary<string, object>;
                if (kind == "geometry" && geometryMap == null)
                {
                    _baseObjects.Add(index);
                }
                else if (kind == "geometry" && geometryMap != null)
                {
                    long definition = Json.GetLong(geometryMap, "definition");
                    object rawPart;
                    int part = geometryMap.TryGetValue("part", out rawPart) && rawPart is long
                        ? (int)(long)rawPart : 0;
                    string key = Key(definition, part);
                    List<int> list;
                    if (!_definitionObjects.TryGetValue(key, out list))
                    {
                        list = new List<int>();
                        _definitionObjects[key] = list;
                    }
                    list.Add(index);
                }
            }
            ParsePlacementSections(sections, definitions ?? new List<object>());
        }

        private static string Key(long definition, int part)
        {
            return definition.ToString(CultureInfo.InvariantCulture)
                + ":" + part.ToString(CultureInfo.InvariantCulture);
        }

        private static Section FindSection(List<Section> sections, string name)
        {
            if (sections == null) return null;
            foreach (Section section in sections)
                if (section != null && section.Name == name) return section;
            return null;
        }

        private void ParsePlacementSections(List<Section> sections, List<object> definitions)
        {
            if (sections == null) return;
            var topRefs = FindSection(sections, "inst.ref_def");
            var topObjects = FindSection(sections, "inst.object");
            ParseRows(topRefs, topObjects, definitions, null);
            var refsByDefinition = new Dictionary<long, Section>();
            var objectsByDefinition = new Dictionary<long, Section>();
            foreach (Section section in sections)
            {
                if (section == null || section.Dtype != "u32") continue;
                string name = section.Name ?? "";
                string prefix;
                if (TryNestedSuffix(name, "inst.ref_def", out prefix))
                {
                    long definition;
                    if (TryDefinitionIndex(prefix, out definition))
                        refsByDefinition[definition] = section;
                }
                else if (TryNestedSuffix(name, "inst.object", out prefix))
                {
                    long definition;
                    if (TryDefinitionIndex(prefix, out definition))
                        objectsByDefinition[definition] = section;
                }
            }
            var keys = new HashSet<long>(refsByDefinition.Keys);
            keys.UnionWith(objectsByDefinition.Keys);
            foreach (long definition in keys)
            {
                Section refs;
                Section objects;
                refsByDefinition.TryGetValue(definition, out refs);
                objectsByDefinition.TryGetValue(definition, out objects);
                ParseRows(refs, objects, definitions, definition);
            }
        }

        private static bool TryNestedSuffix(string name, string suffix, out string prefix)
        {
            prefix = null;
            if (!name.StartsWith("idef.", StringComparison.Ordinal)) return false;
            if (!name.EndsWith("." + suffix, StringComparison.Ordinal)) return false;
            prefix = name.Substring(0, name.Length - suffix.Length - 1);
            return true;
        }

        private static bool TryDefinitionIndex(string prefix, out long index)
        {
            index = -1;
            string[] parts = prefix.Split('.');
            if (parts.Length != 2 || parts[0] != "idef") return false;
            return long.TryParse(parts[1], NumberStyles.None, CultureInfo.InvariantCulture,
                out index) && index >= 0;
        }

        private void ParseRows(Section refs, Section objects, List<object> definitions,
                               long? ownerDefinition)
        {
            uint[] refValues = refs != null && refs.Dtype == "u32" ? refs.ToU32() : null;
            uint[] objectValues = objects != null && objects.Dtype == "u32"
                ? objects.ToU32() : null;
            int count = refValues != null ? refValues.Length
                : (objectValues != null ? objectValues.Length : 0);
            for (int row = 0; row < count; row++)
            {
                int objectIndex = -1;
                if (objectValues != null && row < objectValues.Length
                    && objectValues[row] != 0xFFFFFFFFu)
                    objectIndex = (int)objectValues[row];
                if (objectIndex >= 0 && objectIndex < _attachments.Count)
                {
                    if (ownerDefinition.HasValue)
                    {
                        Dictionary<int, int> map;
                        if (!_nestedRowObjects.TryGetValue(ownerDefinition.Value, out map))
                        {
                            map = new Dictionary<int, int>();
                            _nestedRowObjects[ownerDefinition.Value] = map;
                        }
                        map[row] = objectIndex;
                    }
                    else
                    {
                        _rowObjects[row] = objectIndex;
                    }
                    continue;
                }
                long definition = refValues != null && row < refValues.Length
                    ? (long)refValues[row] : -1;
                string synthetic = SyntheticPlacement(definition, definitions);
                if (string.IsNullOrEmpty(synthetic)) continue;
                if (ownerDefinition.HasValue)
                {
                    Dictionary<int, string> map;
                    if (!_nestedSyntheticPlacements.TryGetValue(ownerDefinition.Value, out map))
                    {
                        map = new Dictionary<int, string>();
                        _nestedSyntheticPlacements[ownerDefinition.Value] = map;
                    }
                    map[row] = synthetic;
                }
                else
                {
                    _syntheticPlacements[row] = synthetic;
                }
            }
        }

        private List<object> CollectionPath(string definitionName)
        {
            var result = new List<object>();
            if (string.IsNullOrEmpty(definitionName)) return result;
            int found = -1;
            for (int i = 0; i < _collections.Count; i++)
            {
                if (Json.GetString(_collections[i], "name") == definitionName)
                {
                    found = i;
                    break;
                }
            }
            if (found < 0) return result;
            var chain = new List<int>();
            var seen = new HashSet<int>();
            int current = found;
            while (current >= 0 && current < _collections.Count && seen.Add(current))
            {
                chain.Add(current);
                var parents = Json.Get(_collections[current], "parents") as List<object>;
                current = parents != null && parents.Count > 0 && parents[0] is long
                    ? (int)(long)parents[0] : -1;
            }
            chain.Reverse();
            foreach (int index in chain)
            {
                string name = Json.GetString(_collections[index], "name");
                if (!string.IsNullOrEmpty(name)) result.Add(name);
            }
            return result;
        }

        private string SyntheticPlacement(long definition, List<object> definitions)
        {
            if (definition < 0) return "";
            string name = "";
            if (definitions != null && definition < definitions.Count)
            {
                var entry = definitions[(int)definition] as Dictionary<string, object>;
                if (entry != null) name = Json.GetString(entry, "name") ?? "";
            }
            // A bare collection placement has no Blender object identity in the
            // wire protocol (inst.object is NO_OBJECT). Keep a placement-only
            // attachment so the native ModelObject still carries useful custom
            // data and round-trips through Get/Store Attribute without
            // inventing an object-table identity.
            var record = new Dictionary<string, object>();
            record["ids"] = new Dictionary<string, object>();
            record["name"] = name;
            record["kind"] = "instance";
            record["instance"] = new Dictionary<string, object>
            {
                { "definition", (long)definition },
            };
            record["collections"] = new List<object>();
            record["primary_path"] = CollectionPath(name);
            record["slots"] = new List<object>();
            return StageObjectCarrier.CreateAttachment(record,
                new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>(), true);
        }

        private string Attachment(int objectIndex)
        {
            return objectIndex >= 0 && objectIndex < _attachments.Count
                ? _attachments[objectIndex] : "";
        }

        public string BaseAttachment(int ordinal)
        {
            if (_baseObjects.Count == 0) return "";
            if (_baseObjects.Count == 1) return Attachment(_baseObjects[0]);
            if (ordinal < 0 || ordinal >= _baseObjects.Count) return "";
            return Attachment(_baseObjects[ordinal]);
        }

        /// <summary>The base object's world transform for one base geometry
        /// ordinal, converted into document units.</summary>
        public bool BaseTransform(int ordinal, double scale, out Transform transform)
        {
            transform = Transform.Identity;
            if (_baseObjects.Count == 0) return false;
            int index = _baseObjects.Count == 1 ? _baseObjects[0]
                : (ordinal >= 0 && ordinal < _baseObjects.Count ? _baseObjects[ordinal] : -1);
            if (index < 0 || index >= _objects.Count) return false;
            return StageObjectCarrier.TryTransform(_objects[index], scale, out transform);
        }

        /// <summary>The root transform shared by top-level geometry and rows.</summary>
        public bool RootTransform(double scale, out Transform transform)
        {
            return BaseTransform(0, scale, out transform);
        }

        public string DefinitionAttachment(long definition, int part, int ordinal)
        {
            int normalized = part < 0 ? 0 : part;
            List<int> list;
            if (!_definitionObjects.TryGetValue(Key(definition, normalized), out list)
                || list.Count == 0) return "";
            if (list.Count == 1) return Attachment(list[0]);
            if (ordinal < 0 || ordinal >= list.Count) return "";
            return Attachment(list[ordinal]);
        }

        public string PlacementAttachment(int rowIndex)
        {
            int objectIndex;
            if (_rowObjects.TryGetValue(rowIndex, out objectIndex))
                return Attachment(objectIndex);
            string synthetic;
            if (_syntheticPlacements.TryGetValue(rowIndex, out synthetic))
                return synthetic;
            return "";
        }

        public string DefinitionPlacementAttachment(long definition, int rowIndex)
        {
            Dictionary<int, int> objects;
            if (_nestedRowObjects.TryGetValue(definition, out objects))
            {
                int objectIndex;
                if (objects.TryGetValue(rowIndex, out objectIndex))
                    return Attachment(objectIndex);
            }
            Dictionary<int, string> synthetic;
            if (_nestedSyntheticPlacements.TryGetValue(definition, out synthetic))
            {
                string text;
                if (synthetic.TryGetValue(rowIndex, out text)) return text;
            }
            return "";
        }
    }
}
