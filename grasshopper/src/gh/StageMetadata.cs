// Stage In mapping from wire object records to native ModelObject payload
// scopes.

using System.Collections.Generic;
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
            new Dictionary<string, List<int>>(System.StringComparer.Ordinal);
        private readonly List<int> _baseObjects = new List<int>();
        private readonly Dictionary<int, int> _placementRows =
            new Dictionary<int, int>();
        private readonly Dictionary<int, int> _rowObjects =
            new Dictionary<int, int>();

        public StageMetadataProvider(
            List<Dictionary<string, object>> objects,
            List<Dictionary<string, object>> collections,
            List<Dictionary<string, object>> materials,
            List<Section> sections)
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
                    string key = definition.ToString(System.Globalization.CultureInfo.InvariantCulture)
                        + ":" + part.ToString(System.Globalization.CultureInfo.InvariantCulture);
                    List<int> list;
                    if (!_definitionObjects.TryGetValue(key, out list))
                    {
                        list = new List<int>();
                        _definitionObjects[key] = list;
                    }
                    list.Add(index);
                }
            }
            foreach (KeyValuePair<int, int> pair in PlacementRowObjects(sections))
            {
                _placementRows[pair.Key] = pair.Value;
                _rowObjects[pair.Value] = pair.Key;
            }
        }

        private static Dictionary<int, int> PlacementRowObjects(List<Section> sections)
        {
            var result = new Dictionary<int, int>();
            if (sections == null) return result;
            Section objectSection = null;
            foreach (Section section in sections)
            {
                if (section != null && section.Name == "inst.object")
                {
                    objectSection = section;
                    break;
                }
            }
            if (objectSection == null || objectSection.Dtype != "u32") return result;
            uint[] values = objectSection.ToU32();
            for (int row = 0; row < values.Length; row++)
            {
                if (values[row] != 0xFFFFFFFFu)
                    result[(int)values[row]] = row;
            }
            return result;
        }

        private string Attachment(int objectIndex)
        {
            return objectIndex >= 0 && objectIndex < _attachments.Count
                ? _attachments[objectIndex] : "";
        }

        public string BaseAttachment(int ordinal)
        {
            if (ordinal < 0 || ordinal >= _baseObjects.Count) return "";
            return Attachment(_baseObjects[ordinal]);
        }

        public string DefinitionAttachment(long definition, int part, int ordinal)
        {
            int normalized = part < 0 ? 0 : part;
            string key = definition.ToString(System.Globalization.CultureInfo.InvariantCulture)
                + ":" + normalized.ToString(System.Globalization.CultureInfo.InvariantCulture);
            List<int> list;
            if (!_definitionObjects.TryGetValue(key, out list)) return "";
            if (ordinal < 0 || ordinal >= list.Count) return "";
            return Attachment(list[ordinal]);
        }

        public string PlacementAttachment(int rowIndex)
        {
            int objectIndex;
            if (!_rowObjects.TryGetValue(rowIndex, out objectIndex)) return "";
            return Attachment(objectIndex);
        }
    }
}
