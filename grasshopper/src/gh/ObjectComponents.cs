// Grasshopper components for objects/1: object info, style get/set, material
// field get/set and object record unpack/assemble. All declarations migrate
// older archives through MigratingComponentBase (ADR 0030).

using System;
using System.Collections.Generic;
using Grasshopper.Kernel;
using Grasshopper.Kernel.Types;
using Stageloom.Core;

namespace Stageloom
{
    internal static class ObjectComponentValues
    {
        public static StageObject ObjectFrom(IGH_Goo goo)
        {
            var obj = goo as StageObject;
            if (obj != null) return obj;
            if (goo == null) return null;
            StageObject cast;
            return goo.CastTo<StageObject>(out cast) ? cast : null;
        }

        public static StageMaterial MaterialFrom(IGH_Goo goo)
        {
            var mat = goo as StageMaterial;
            if (mat != null) return mat;
            if (goo == null) return null;
            StageMaterial cast;
            return goo.CastTo<StageMaterial>(out cast) ? cast : null;
        }

        public static Dictionary<string, object> IdsFromText(IEnumerable<string> lines)
        {
            var ids = new Dictionary<string, object>();
            if (lines == null) return ids;
            foreach (string line in lines)
            {
                if (string.IsNullOrEmpty(line)) continue;
                int at = line.IndexOf(':');
                if (at <= 0 || at == line.Length - 1) continue;
                ids[line.Substring(0, at)] = line.Substring(at + 1);
            }
            return ids;
        }

        public static List<object> StringList(IEnumerable<string> values)
        {
            var list = new List<object>();
            if (values == null) return list;
            foreach (string value in values)
                if (!string.IsNullOrEmpty(value)) list.Add(value);
            return list;
        }

        public static int EnsureCollectionPath(List<Dictionary<string, object>> table,
                                               string path)
        {
            if (table == null) return -1;
            string[] parts = (path ?? "").Split(new char[] { '/' },
                StringSplitOptions.RemoveEmptyEntries);
            if (parts.Length == 0) parts = new string[] { "(root)" };
            int parent = -1;
            for (int p = 0; p < parts.Length; p++)
            {
                int found = -1;
                for (int i = 0; i < table.Count; i++)
                {
                    string name = Json.GetString(table[i], "name") ?? "";
                    var parents = Json.Get(table[i], "parents") as List<object>;
                    bool parentMatches = parent < 0
                        ? (parents == null || parents.Count == 0)
                        : (parents != null && parents.Count == 1
                           && parents[0] is long && (long)parents[0] == parent);
                    if (name == parts[p] && parentMatches) { found = i; break; }
                }
                if (found < 0)
                {
                    found = table.Count;
                    var record = new Dictionary<string, object>();
                    record["ids"] = new Dictionary<string, object>();
                    record["name"] = parts[p];
                    record["parents"] = parent >= 0
                        ? new List<object> { (long)parent } : new List<object>();
                    record["children"] = new List<object>();
                    record["objects"] = new List<object>();
                    table.Add(record);
                    if (parent >= 0)
                    {
                        var children = Json.Get(table[parent], "children") as List<object>;
                        if (children != null) children.Add((long)found);
                    }
                }
                parent = found;
            }
            return parent;
        }

        public static void RefreshCollectionObjects(List<Dictionary<string, object>> table,
                                                    List<Dictionary<string, object>> objects)
        {
            if (table == null) return;
            foreach (Dictionary<string, object> coll in table) coll["objects"] = new List<object>();
            if (objects == null) return;
            for (int i = 0; i < objects.Count; i++)
            {
                var memberships = Json.Get(objects[i], "collections") as List<object>;
                if (memberships == null) continue;
                foreach (object item in memberships)
                {
                    if (!(item is long)) continue;
                    long index = (long)item;
                    if (index < 0 || index >= table.Count) continue;
                    var members = Json.Get(table[(int)index], "objects") as List<object>;
                    if (members != null) members.Add((long)i);
                }
            }
        }
    }

    public class ObjectInfoComponent : MigratingComponentBase
    {
        public ObjectInfoComponent()
            : base("Object Info", "Obj Info",
                   "Reads identity, hierarchy and material slots from a Stage Object.",
                   "Stageloom", "Objects")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c01"); }
        }
        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("spreadsheet"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Object", "O", "A Stage Object record", GH_ParamAccess.item);
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddTextParameter("Name", "N", "Display name", GH_ParamAccess.item);
            p.AddTextParameter("Materialized As", "M", "Actual Blender datablock name", GH_ParamAccess.item);
            p.AddTextParameter("Native IDs", "I", "Native identities as platform:id", GH_ParamAccess.list);
            p.AddTextParameter("Origin", "Or", "Provenance identity as platform:id", GH_ParamAccess.list);
            p.AddTextParameter("Primary Path", "P", "Primary collection path", GH_ParamAccess.item);
            p.AddTextParameter("Collections", "C", "All collection memberships", GH_ParamAccess.list);
            p.AddTextParameter("Material Slots", "S", "Ordered slot material IDs", GH_ParamAccess.list);
            p.AddTextParameter("Kind", "K", "geometry or instance", GH_ParamAccess.item);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            IGH_Goo goo = null;
            da.GetData("Object", ref goo);
            StageObject obj = ObjectComponentValues.ObjectFrom(goo);
            if (obj == null)
            {
                da.SetData("Name", "");
                da.SetData("Materialized As", "");
                da.SetDataList("Native IDs", new List<string>());
                da.SetDataList("Origin", new List<string>());
                da.SetData("Primary Path", "");
                da.SetDataList("Collections", new List<string>());
                da.SetDataList("Material Slots", new List<string>());
                da.SetData("Kind", "");
                return;
            }
            da.SetData("Name", obj.Name);
            da.SetData("Materialized As", obj.MaterializedAs);
            da.SetDataList("Native IDs",
                ObjectRecords.IdText(obj.Ids, "\n").Split(new char[] { '\n' },
                    StringSplitOptions.RemoveEmptyEntries));
            da.SetDataList("Origin", obj.Origin == null ? new List<string>() :
                ObjectRecords.IdText(obj.Origin, "\n").Split(new char[] { '\n' },
                    StringSplitOptions.RemoveEmptyEntries));
            da.SetData("Primary Path", string.Join("/", obj.PrimaryPath.ToArray()));
            da.SetDataList("Collections", obj.Collections);
            var slots = new List<string>();
            foreach (Dictionary<string, object> ids in obj.SlotMaterialIds)
                slots.Add(ids == null ? "" : ObjectRecords.IdText(ids, ","));
            da.SetDataList("Material Slots", slots);
            da.SetData("Kind", obj.Kind);
        }
    }

    public class ObjectStyleComponent : MigratingComponentBase
    {
        public ObjectStyleComponent()
            : base("Object Style", "Obj Style",
                   "Gets or sets an object's name, collection memberships and material slots.",
                   "Stageloom", "Objects")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c02"); }
        }
        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("mod_data_transfer"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Object", "O", "A Stage Object record", GH_ParamAccess.item);
            p.AddTextParameter("Name", "N", "New display name (optional)", GH_ParamAccess.item);
            p.AddTextParameter("Collections", "C", "Collection paths (optional)", GH_ParamAccess.list);
            p.AddGenericParameter("Materials", "M", "Material slot records or material IDs (optional)", GH_ParamAccess.list);
            p[1].Optional = true;
            p[2].Optional = true;
            p[3].Optional = true;
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddGenericParameter("Object", "O", "The updated Stage Object", GH_ParamAccess.item);
            p.AddTextParameter("Name", "N", "Display name", GH_ParamAccess.item);
            p.AddTextParameter("Collections", "C", "Collection memberships", GH_ParamAccess.list);
            p.AddGenericParameter("Materials", "M", "Material slot records", GH_ParamAccess.list);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            IGH_Goo goo = null;
            da.GetData("Object", ref goo);
            StageObject obj = ObjectComponentValues.ObjectFrom(goo);
            if (obj == null)
            {
                da.SetData("Object", null);
                da.SetData("Name", "");
                da.SetDataList("Collections", new List<string>());
                da.SetDataList("Materials", new List<StageMaterial>());
                return;
            }
            Dictionary<string, object> record = ObjectRecords.CopyRecord(obj.Record);
            var collections = obj.CollectionsTable == null
                ? new List<Dictionary<string, object>>()
                : new List<Dictionary<string, object>>(obj.CollectionsTable);
            var materials = obj.MaterialTable == null
                ? new List<Dictionary<string, object>>()
                : new List<Dictionary<string, object>>(obj.MaterialTable);
            string name = "";
            if (da.GetData("Name", ref name) && !string.IsNullOrEmpty(name))
                record["name"] = name;
            var paths = new List<string>();
            if (da.GetDataList("Collections", paths) && paths.Count > 0)
            {
                var memberships = new List<object>();
                foreach (string path in paths)
                {
                    if (string.IsNullOrEmpty(path)) continue;
                    int index = ObjectComponentValues.EnsureCollectionPath(collections, path);
                    if (index >= 0) memberships.Add((long)index);
                }
                record["collections"] = memberships;
                var firstPath = paths[0];
                record["primary_path"] = ObjectComponentValues.StringList(
                    (firstPath ?? "").Split(new char[] { '/' },
                        StringSplitOptions.RemoveEmptyEntries));
            }
            var materialInputs = new List<IGH_Goo>();
            if (da.GetDataList("Materials", materialInputs) && materialInputs.Count > 0)
            {
                var newTable = new List<Dictionary<string, object>>();
                var slots = new List<object>();
                foreach (IGH_Goo item in materialInputs)
                {
                    StageMaterial material = ObjectComponentValues.MaterialFrom(item);
                    if (material != null)
                    {
                        Dictionary<string, object> rec = ObjectRecords.CopyRecord(material.Record);
                        int index = ObjectRecords.MaterialIndexFor(rec, newTable);
                        if (index < 0) { newTable.Add(rec); index = newTable.Count - 1; }
                        slots.Add((long)index);
                        continue;
                    }
                    string text = item == null ? "" : item.ToString();
                    if (string.IsNullOrEmpty(text)) { slots.Add(null); continue; }
                    int found = -1;
                    for (int i = 0; i < materials.Count; i++)
                    {
                        if (ObjectRecords.IdText(
                            Json.Get(materials[i], "ids") as Dictionary<string, object>,
                            ",") == text)
                        { found = i; break; }
                    }
                    if (found >= 0)
                    {
                        int index = ObjectRecords.MaterialIndexFor(materials[found], newTable);
                        if (index < 0) { newTable.Add(materials[found]); index = newTable.Count - 1; }
                        slots.Add((long)index);
                    }
                    else slots.Add(null);
                }
                record["slots"] = slots;
                materials = newTable;
            }
            StageObject updated = new StageObject(record, collections, materials,
                obj.PathKey, obj.Index);
            da.SetData("Object", updated);
            da.SetData("Name", updated.Name);
            da.SetDataList("Collections", updated.Collections);
            var slotMaterials = new List<StageMaterial>();
            foreach (int? index in updated.Slots)
            {
                if (index.HasValue && materials != null
                    && index.Value >= 0 && index.Value < materials.Count)
                    slotMaterials.Add(new StageMaterial(materials[index.Value], index.Value,
                        updated.PathKey, materials));
            }
            da.SetDataList("Materials", slotMaterials);
        }
    }

    public class MaterialGetComponent : MigratingComponentBase
    {
        public MaterialGetComponent()
            : base("Material Get", "Mat Get",
                   "Reads a material's viewport colour and PBR fields.",
                   "Stageloom", "Objects")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c03"); }
        }
        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("spreadsheet"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Material", "M", "A Stage Material record", GH_ParamAccess.item);
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddTextParameter("Name", "N", "Material name", GH_ParamAccess.item);
            p.AddColourParameter("Viewport Colour", "V", "Viewport display colour", GH_ParamAccess.item);
            p.AddColourParameter("Base Colour", "B", "PBR base colour", GH_ParamAccess.item);
            p.AddNumberParameter("Metallic", "Me", "Metallic", GH_ParamAccess.item);
            p.AddNumberParameter("Roughness", "Ro", "Roughness", GH_ParamAccess.item);
            p.AddNumberParameter("Alpha", "Al", "Alpha", GH_ParamAccess.item);
            p.AddColourParameter("Emission Colour", "E", "Emission colour", GH_ParamAccess.item);
            p.AddNumberParameter("Emission Strength", "Es", "Emission strength", GH_ParamAccess.item);
            p.AddTextParameter("Native IDs", "I", "Native identities", GH_ParamAccess.list);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            IGH_Goo goo = null;
            da.GetData("Material", ref goo);
            StageMaterial mat = ObjectComponentValues.MaterialFrom(goo);
            if (mat == null)
            {
                da.SetData("Name", "");
                da.SetData("Viewport Colour", ColorSpace.FromLinear(null));
                da.SetData("Base Colour", ColorSpace.FromLinear(null));
                da.SetData("Metallic", 0.0);
                da.SetData("Roughness", 0.5);
                da.SetData("Alpha", 1.0);
                da.SetData("Emission Colour", ColorSpace.FromLinear(null));
                da.SetData("Emission Strength", 0.0);
                da.SetDataList("Native IDs", new List<string>());
                return;
            }
            da.SetData("Name", mat.Name);
            da.SetData("Viewport Colour", mat.ViewportColor);
            da.SetData("Base Colour", ColorSpace.FromLinear(mat.BaseColor));
            da.SetData("Metallic", mat.Metallic);
            da.SetData("Roughness", mat.Roughness);
            da.SetData("Alpha", mat.Alpha);
            da.SetData("Emission Colour", ColorSpace.FromLinear(mat.EmissionColor));
            da.SetData("Emission Strength", mat.EmissionStrength);
            da.SetDataList("Native IDs",
                ObjectRecords.IdText(mat.Ids, "\n").Split(new char[] { '\n' },
                    StringSplitOptions.RemoveEmptyEntries));
        }
    }

    public class MaterialSetComponent : MigratingComponentBase
    {
        public MaterialSetComponent()
            : base("Material Set", "Mat Set",
                   "Updates a material's viewport colour and PBR fields.",
                   "Stageloom", "Objects")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c04"); }
        }
        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("mod_data_transfer"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Material", "M", "A Stage Material record", GH_ParamAccess.item);
            p.AddColourParameter("Viewport Colour", "V", "New viewport colour", GH_ParamAccess.item);
            p.AddColourParameter("Base Colour", "B", "New base colour", GH_ParamAccess.item);
            p.AddNumberParameter("Metallic", "Me", "New metallic", GH_ParamAccess.item);
            p.AddNumberParameter("Roughness", "Ro", "New roughness", GH_ParamAccess.item);
            p.AddNumberParameter("Alpha", "Al", "New alpha", GH_ParamAccess.item);
            p.AddColourParameter("Emission Colour", "E", "New emission colour", GH_ParamAccess.item);
            p.AddNumberParameter("Emission Strength", "Es", "New emission strength", GH_ParamAccess.item);
            for (int i = 1; i < 8; i++) p[i].Optional = true;
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddGenericParameter("Material", "M", "The updated Stage Material", GH_ParamAccess.item);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            IGH_Goo goo = null;
            da.GetData("Material", ref goo);
            StageMaterial mat = ObjectComponentValues.MaterialFrom(goo);
            if (mat == null)
            {
                da.SetData("Material", null);
                return;
            }
            Dictionary<string, object> record = ObjectRecords.CopyRecord(mat.Record);
            IGH_Goo colourGoo = null;
            GH_Colour colour = null;
            if (da.GetData("Viewport Colour", ref colourGoo) && colourGoo != null)
            {
                colour = colourGoo as GH_Colour;
                if (colour != null) record["viewport_color"] =
                    StageMaterial.JsonNumbers(ColorSpace.ToLinear(colour.Value));
            }
            colourGoo = null;
            if (da.GetData("Base Colour", ref colourGoo) && colourGoo != null)
            {
                colour = colourGoo as GH_Colour;
                if (colour != null) record["base_color"] =
                    StageMaterial.JsonNumbers(ColorSpace.ToLinear(colour.Value));
            }
            colourGoo = null;
            if (da.GetData("Emission Colour", ref colourGoo) && colourGoo != null)
            {
                colour = colourGoo as GH_Colour;
                if (colour != null) record["emission_color"] =
                    StageMaterial.JsonNumbers(ColorSpace.ToLinear(colour.Value));
            }
            double number = 0.0;
            if (da.GetData("Metallic", ref number)) record["metallic"] = number;
            if (da.GetData("Roughness", ref number)) record["roughness"] = number;
            if (da.GetData("Alpha", ref number)) record["alpha"] = number;
            if (da.GetData("Emission Strength", ref number)) record["emission_strength"] = number;
            da.SetData("Material", mat.WithRecord(record));
        }
    }

    public class ObjectUnpackComponent : MigratingComponentBase
    {
        public ObjectUnpackComponent()
            : base("Object Unpack", "Obj Unpack",
                   "Unpacks a Stage Object into its record fields and payload.",
                   "Stageloom", "Objects")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c05"); }
        }
        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("export"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Object", "O", "A Stage Object record", GH_ParamAccess.item);
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddTextParameter("Record", "R", "Canonical record JSON", GH_ParamAccess.item);
            p.AddGenericParameter("Geometry", "G", "Attached geometry payload, if any", GH_ParamAccess.item);
            p.AddTextParameter("Name", "N", "Display name", GH_ParamAccess.item);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            IGH_Goo goo = null;
            da.GetData("Object", ref goo);
            StageObject obj = ObjectComponentValues.ObjectFrom(goo);
            if (obj == null)
            {
                da.SetData("Record", "");
                da.SetData("Geometry", null);
                da.SetData("Name", "");
                return;
            }
            da.SetData("Record", Json.WriteCanonical(obj.Record));
            da.SetData("Geometry", obj.Payload);
            da.SetData("Name", obj.Name);
        }
    }

    public class ObjectAssembleComponent : MigratingComponentBase
    {
        public ObjectAssembleComponent()
            : base("Object Assemble", "Obj Make",
                   "Assembles a Stage Object record from identity, path and material slots.",
                   "Stageloom", "Objects")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c06"); }
        }
        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("import"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddTextParameter("Name", "N", "Display name", GH_ParamAccess.item);
            p.AddTextParameter("Primary Path", "P", "Primary collection path", GH_ParamAccess.item);
            p.AddTextParameter("Native IDs", "I", "Native identities as platform:id", GH_ParamAccess.list);
            p.AddGenericParameter("Materials", "M", "Material slot records", GH_ParamAccess.list);
            p.AddTextParameter("Kind", "K", "geometry or instance", GH_ParamAccess.item);
            p.AddTextParameter("Record", "R", "Existing record JSON to update", GH_ParamAccess.item);
            for (int i = 0; i < 6; i++) p[i].Optional = true;
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddGenericParameter("Object", "O", "The assembled Stage Object", GH_ParamAccess.item);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            string name = "";
            string path = "";
            string kind = "geometry";
            string recordText = "";
            var idLines = new List<string>();
            var materialGoos = new List<IGH_Goo>();
            da.GetData("Name", ref name);
            da.GetData("Primary Path", ref path);
            da.GetData("Kind", ref kind);
            da.GetData("Record", ref recordText);
            da.GetDataList("Native IDs", idLines);
            da.GetDataList("Materials", materialGoos);
            Dictionary<string, object> record = null;
            if (!string.IsNullOrEmpty(recordText))
            {
                try { record = Json.Parse(recordText) as Dictionary<string, object>; }
                catch (JsonException) { record = null; }
            }
            if (record == null) record = new Dictionary<string, object>();
            if (!record.ContainsKey("ids"))
                record["ids"] = ObjectComponentValues.IdsFromText(idLines);
            if (!string.IsNullOrEmpty(name)) record["name"] = name;
            if (!record.ContainsKey("name")) record["name"] = "";
            if (!string.IsNullOrEmpty(kind)) record["kind"] = kind;
            if (!record.ContainsKey("kind")) record["kind"] = "geometry";
            if (record["kind"] as string == "geometry" && !record.ContainsKey("geometry"))
                record["geometry"] = "base";
            var collections = new List<Dictionary<string, object>>();
            var pathParts = new List<string>();
            if (!string.IsNullOrEmpty(path))
            {
                pathParts = new List<string>(path.Split(new char[] { '/' },
                    StringSplitOptions.RemoveEmptyEntries));
                int leaf = ObjectComponentValues.EnsureCollectionPath(collections, path);
                record["collections"] = new List<object> { (long)leaf };
            }
            else if (!record.ContainsKey("collections"))
                record["collections"] = new List<object>();
            record["primary_path"] = ObjectComponentValues.StringList(pathParts);
            var materialTable = new List<Dictionary<string, object>>();
            var slots = new List<object>();
            foreach (IGH_Goo goo in materialGoos)
            {
                StageMaterial material = ObjectComponentValues.MaterialFrom(goo);
                if (material == null) { slots.Add(null); continue; }
                Dictionary<string, object> rec = ObjectRecords.CopyRecord(material.Record);
                int index = ObjectRecords.MaterialIndexFor(rec, materialTable);
                if (index < 0) { materialTable.Add(rec); index = materialTable.Count - 1; }
                slots.Add((long)index);
            }
            if (materialGoos.Count > 0) record["slots"] = slots;
            else if (!record.ContainsKey("slots")) record["slots"] = new List<object>();
            var obj = new StageObject(record, collections, materialTable,
                ObjectRecords.PathKey(record, collections), 0);
            da.SetData("Object", obj);
        }
    }
}
