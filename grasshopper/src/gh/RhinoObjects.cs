// Rhino projection and readback for objects/1 (plan §9). Projection is an
// explicit utility action: Stage In/Out never write the Rhino document.
// Layers are a projection of collection primary paths; material colour is
// explicit on objects with a material and ByLayer for material-less objects.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.Reflection;
using GH_IO.Serialization;
using Grasshopper.Kernel;
using Grasshopper.Kernel.Data;
using Grasshopper.Kernel.Types;
using Rhino;
using Rhino.Display;
using Rhino.DocObjects;
using Rhino.Geometry;
using Stageloom.Core;

namespace Stageloom
{
    public static class RhinoProjection
    {
        private const string SourceIdsTextKey = "stageloom.source.ids";
        private const string SourceLayerIdsTextKey = "stageloom.source.layer_ids";

        public static List<string> Project(
            RhinoDoc doc,
            List<StageObject> objects,
            List<StageMaterial> materials,
            List<IGH_Goo> geometry,
            out List<StageObject> projectedObjects)
        {
            projectedObjects = new List<StageObject>();
            var warnings = new List<string>();
            if (doc == null)
            {
                warnings.Add("no active Rhino document");
                return warnings;
            }
            if (objects == null || objects.Count == 0) return warnings;
            var materialTable = new List<Dictionary<string, object>>();
            foreach (StageMaterial material in materials ?? new List<StageMaterial>())
            {
                if (material == null || material.Record == null) continue;
                if (ObjectRecords.MaterialIndexFor(material.Record, materialTable) < 0)
                    materialTable.Add(ObjectRecords.CopyRecord(material.Record));
            }
            foreach (StageObject obj in objects)
                if (obj != null) obj.EnsureMaterialTable(materialTable);

            var layerIndexByPath = new Dictionary<string, int>(StringComparer.Ordinal);
            var layerIdByCollection = new Dictionary<string, Guid>();
            for (int index = 0; index < objects.Count; index++)
            {
                StageObject goo = objects[index];
                if (goo == null) continue;
                Dictionary<string, object> record = ObjectRecords.CopyRecord(goo.Record);
                List<string> path = goo.PrimaryPath;
                string pathKey = ObjectRecords.PathKey(path);
                int layerIndex;
                if (!layerIndexByPath.TryGetValue(pathKey, out layerIndex))
                {
                    layerIndex = FindOrCreateLayer(doc, path, goo.CollectionsTable, warnings);
                    layerIndexByPath[pathKey] = layerIndex;
                }
                if (layerIndex < 0)
                {
                    warnings.Add("object " + goo.Name + " has no usable collection layer");
                    continue;
                }
                Rhino.DocObjects.Layer layer = doc.Layers[layerIndex];
                StageMaterial primaryMaterial = PrimaryMaterial(goo, materials, materialTable);
                int materialIndex = -1;
                if (primaryMaterial != null)
                    materialIndex = FindOrCreateMaterial(doc, primaryMaterial.Record, warnings);
                if (goo.Slots.Count > 1)
                {
                    bool extra = false;
                    for (int s = 1; s < goo.Slots.Count; s++)
                        if (goo.Slots[s].HasValue) { extra = true; break; }
                    if (extra)
                        warnings.Add("object " + goo.Name
                            + " has extra material slots; Rhino projection uses the primary slot");
                }
                var attributes = new ObjectAttributes();
                attributes.Name = goo.Name;
                attributes.LayerIndex = layerIndex;
                attributes.SetUserString(SourceIdsTextKey,
                    ObjectRecords.IdText(goo.Ids, ";"));
                if (primaryMaterial != null)
                {
                    attributes.ColorSource = ObjectColorSource.ColorFromObject;
                    attributes.ObjectColor = primaryMaterial.ViewportColor;
                    attributes.MaterialSource = ObjectMaterialSource.MaterialFromObject;
                    attributes.MaterialIndex = materialIndex;
                }
                else
                {
                    attributes.ColorSource = ObjectColorSource.ColorFromLayer;
                    attributes.MaterialSource = ObjectMaterialSource.MaterialFromLayer;
                }
                IGH_Goo payload = goo.Payload;
                if (payload == null && geometry != null)
                {
                    if (geometry.Count == objects.Count) payload = geometry[index];
                    else if (objects.Count == 1 && geometry.Count > 0) payload = geometry[0];
                }
                GeometryBase rhinoGeometry = GeometryOf(payload);
                if (rhinoGeometry == null)
                {
                    warnings.Add("object " + goo.Name + " has no geometric payload to project");
                    projectedObjects.Add(goo);
                    continue;
                }
                Guid objectId = doc.Objects.Add(rhinoGeometry, attributes);
                if (objectId == Guid.Empty)
                {
                    warnings.Add("Rhino refused object " + goo.Name);
                    projectedObjects.Add(goo);
                    continue;
                }
                var ids = (Json.Get(record, "ids") as Dictionary<string, object>)
                    ?? new Dictionary<string, object>();
                ids["rhino"] = objectId.ToString("D");
                record["ids"] = ids;
                projectedObjects.Add(new StageObject(record, goo.CollectionsTable,
                    materialTable, pathKey, index));
            }
            return warnings;
        }

        private static int FindOrCreateLayer(RhinoDoc doc, List<string> path,
                                             List<Dictionary<string, object>> collections,
                                             List<string> warnings)
        {
            string fullPath = path == null || path.Count == 0
                ? "Default" : string.Join("::", path.ToArray());
            if (collections != null)
            {
                foreach (Dictionary<string, object> coll in collections)
                {
                    string name = Json.GetString(coll, "name") ?? "";
                    if (path == null || path.Count == 0
                        || name != path[path.Count - 1]) continue;
                    Dictionary<string, object> ids =
                        Json.Get(coll, "ids") as Dictionary<string, object>;
                    string rhinoId = ids != null && ids.ContainsKey("rhino")
                        ? ids["rhino"] as string : null;
                    Guid parsed;
                    if (!string.IsNullOrEmpty(rhinoId) && Guid.TryParse(rhinoId, out parsed))
                    {
                        int index = doc.Layers.Find(parsed, true);
                        if (index >= 0) return index;
                    }
                }
            }
            int existing = doc.Layers.FindByFullPath(fullPath, -1);
            int result = existing;
            if (result < 0)
            {
                result = doc.Layers.AddPath(fullPath, Color.FromArgb(180, 180, 180));
                if (result < 0) warnings.Add("could not create layer " + fullPath);
            }
            if (result >= 0)
            {
                Rhino.DocObjects.Layer layer = doc.Layers[result];
                if (layer != null)
                    layer.SetUserString(SourceLayerIdsTextKey, fullPath);
                if (collections != null && path != null && path.Count > 0)
                {
                    string leafName = path[path.Count - 1];
                    foreach (Dictionary<string, object> coll in collections)
                    {
                        if ((Json.GetString(coll, "name") ?? "") != leafName) continue;
                        Dictionary<string, object> ids =
                            Json.Get(coll, "ids") as Dictionary<string, object>;
                        if (ids == null) { ids = new Dictionary<string, object>(); coll["ids"] = ids; }
                        if (layer != null) ids["rhino"] = layer.Id.ToString("D");
                        if (layer != null)
                            layer.SetUserString("stageloom.source.ids",
                                ObjectRecords.IdText(ids, ";"));
                        break;
                    }
                }
            }
            return result;
        }

        private static StageMaterial PrimaryMaterial(StageObject goo,
            List<StageMaterial> supplied, List<Dictionary<string, object>> table)
        {
            foreach (StageMaterial material in supplied ?? new List<StageMaterial>())
            {
                if (material == null) continue;
                foreach (int? slot in goo.Slots)
                {
                    if (!slot.HasValue || goo.MaterialTable == null
                        || slot.Value < 0 || slot.Value >= goo.MaterialTable.Count)
                        continue;
                    if (ObjectRecords.MaterialKey(material.Record)
                        == ObjectRecords.MaterialKey(goo.MaterialTable[slot.Value]))
                        return material;
                }
            }
            if (goo.Slots.Count == 0) return null;
            int? primary = goo.Slots[0];
            if (!primary.HasValue) return null;
            if (table == null || primary.Value < 0 || primary.Value >= table.Count) return null;
            return new StageMaterial(table[primary.Value], primary.Value, goo.PathKey, table);
        }

        private static int FindOrCreateMaterial(RhinoDoc doc,
                                                Dictionary<string, object> record,
                                                List<string> warnings)
        {
            Dictionary<string, object> ids = Json.Get(record, "ids") as Dictionary<string, object>;
            string idText = ids != null && ids.ContainsKey("rhino")
                ? ids["rhino"] as string : null;
            Guid parsed;
            int index = -1;
            if (!string.IsNullOrEmpty(idText) && Guid.TryParse(idText, out parsed))
                index = doc.Materials.Find(parsed, true);
            string name = Json.GetString(record, "name") ?? "Material";
            if (index < 0) index = doc.Materials.Find(name, true);
            if (index < 0)
            {
                Material created = new Material();
                created.Name = name;
                created.DiffuseColor = ColorSpace.FromLinear(
                    StageMaterial.NumberList(Json.Get(record, "viewport_color")));
                ApplyPbr(created, record, warnings);
                index = doc.Materials.Add(created);
                return index;
            }
            Material existing = doc.Materials[index];
            if (existing != null)
            {
                existing.Name = name;
                existing.DiffuseColor = ColorSpace.FromLinear(
                    StageMaterial.NumberList(Json.Get(record, "viewport_color")));
                ApplyPbr(existing, record, warnings);
                doc.Materials.Modify(existing, index, true);
            }
            return index;
        }

        private static void ApplyPbr(Material material, Dictionary<string, object> record,
                                     List<string> warnings)
        {
            try
            {
                if (!material.IsPhysicallyBased) material.ToPhysicallyBased();
                PhysicallyBasedMaterial pbr = material.PhysicallyBased;
                if (pbr == null) return;
                double[] baseColor = StageMaterial.NumberList(Json.Get(record, "base_color"));
                if (baseColor.Length >= 3)
                    pbr.BaseColor = new Color4f(
                        ColorSpace.FromLinear(baseColor));
                pbr.Metallic = (float)ObjectRecords.Number(record, "metallic", 0.0);
                pbr.Roughness = (float)ObjectRecords.Number(record, "roughness", 0.5);
                pbr.Alpha = (float)ObjectRecords.Number(record, "alpha", 1.0);
                double[] emission = StageMaterial.NumberList(Json.Get(record, "emission_color"));
                if (emission.Length >= 3)
                {
                    Color e = ColorSpace.FromLinear(emission);
                    pbr.Emission = new Color4f(e);
                }
                pbr.SynchronizeLegacyMaterial();
            }
            catch (Exception ex)
            {
                warnings.Add("material PBR subset fallback: " + ex.Message);
            }
        }

        public static GeometryBase GeometryOf(IGH_Goo goo)
        {
            if (goo == null) return null;
            GeometryBase geometry = AttributeValues.GeometryOf(goo);
            if (geometry != null) return geometry;
            GH_InstanceReference reference = goo as GH_InstanceReference;
            if (reference != null) return reference.Value;
            return null;
        }
    }

    public static class RhinoReadback
    {
        public static void Read(RhinoDoc doc, IEnumerable<RhinoObject> source,
                                out List<StageObject> objects,
                                out List<StageMaterial> materials,
                                out List<IGH_Goo> geometry,
                                List<string> warnings)
        {
            objects = new List<StageObject>();
            materials = new List<StageMaterial>();
            geometry = new List<IGH_Goo>();
            if (doc == null) { warnings.Add("no active Rhino document"); return; }
            var rhinoObjects = new List<RhinoObject>();
            foreach (RhinoObject obj in source ?? new RhinoObject[0])
                if (obj != null) rhinoObjects.Add(obj);

            var layerRecords = new Dictionary<Guid, Dictionary<string, object>>();
            var layerOrder = new List<Guid>();
            foreach (RhinoObject obj in rhinoObjects)
            {
                Rhino.DocObjects.Layer layer = doc.Layers[obj.Attributes.LayerIndex];
                AddLayerChain(doc, layer, layerRecords, layerOrder);
            }
            var collectionTable = new List<Dictionary<string, object>>();
            var layerToCollection = new Dictionary<Guid, int>();
            foreach (Guid id in layerOrder)
            {
                Dictionary<string, object> layerRecord = layerRecords[id];
                layerToCollection[id] = collectionTable.Count;
                collectionTable.Add(layerRecord);
            }
            foreach (Guid id in layerOrder)
            {
                int layerIndex = doc.Layers.Find(id, true);
                if (layerIndex < 0) continue;
                Rhino.DocObjects.Layer layer = doc.Layers[layerIndex];
                Guid parentId = layer.ParentLayerId;
                int childCollection = layerToCollection[id];
                int parentCollection;
                if (parentId != Guid.Empty
                    && layerToCollection.TryGetValue(parentId, out parentCollection))
                {
                    ((List<object>)collectionTable[childCollection]["parents"]).Add((long)parentCollection);
                    ((List<object>)collectionTable[parentCollection]["children"]).Add((long)childCollection);
                }
            }
            var materialTable = new List<Dictionary<string, object>>();
            foreach (RhinoObject obj in rhinoObjects)
            {
                ObjectAttributes attributes = obj.Attributes;
                Rhino.DocObjects.Layer layer = doc.Layers[attributes.LayerIndex];
                int collectionIndex = layer != null && layerToCollection.ContainsKey(layer.Id)
                    ? layerToCollection[layer.Id] : -1;
                List<string> path = LayerPath(doc, layer);
                Dictionary<string, object> record = new Dictionary<string, object>();
                record["ids"] = new Dictionary<string, object>
                {
                    { "rhino", attributes.ObjectId.ToString("D") },
                };
                record["name"] = string.IsNullOrEmpty(attributes.Name)
                    ? (obj.ObjectType.ToString() + " " + attributes.ObjectId.ToString("N").Substring(0, 8))
                    : attributes.Name;
                record["collections"] = collectionIndex >= 0
                    ? new List<object> { (long)collectionIndex } : new List<object>();
                record["primary_path"] = ObjectComponentValues.StringList(path);
                record["kind"] = obj.ObjectType == ObjectType.InstanceReference
                    ? "instance" : "geometry";
                record["geometry"] = "base";
                int materialIndex = ResolveMaterialIndex(doc, obj, warnings);
                var slots = new List<object>();
                if (materialIndex >= 0)
                {
                    Material rhinoMaterial = doc.Materials[materialIndex];
                    Dictionary<string, object> materialRecord =
                        MaterialRecord(doc, rhinoMaterial);
                    int existing = ObjectRecords.MaterialIndexFor(materialRecord, materialTable);
                    if (existing < 0)
                    {
                        materialTable.Add(materialRecord);
                        existing = materialTable.Count - 1;
                    }
                    slots.Add((long)existing);
                }
                record["slots"] = slots;
                var goo = new StageObject(record, collectionTable, materialTable,
                    string.Join("/", path.ToArray()), objects.Count);
                objects.Add(goo);
                IGH_Goo geometryGoo = GooOf(obj.Geometry);
                if (geometryGoo != null) geometry.Add(geometryGoo);
                if (collectionIndex >= 0)
                {
                    var coll = collectionTable[collectionIndex];
                    var members = Json.Get(coll, "objects") as List<object>;
                    if (members == null) { members = new List<object>(); coll["objects"] = members; }
                    members.Add((long)(objects.Count - 1));
                }
            }
            for (int i = 0; i < materialTable.Count; i++)
            {
                materials.Add(new StageMaterial(materialTable[i], i,
                    ObjectRecords.PathKey(objects.Count > 0
                        ? objects[0].Record : new Dictionary<string, object>(),
                        collectionTable), materialTable));
            }
        }

        private static void AddLayerChain(RhinoDoc doc, Rhino.DocObjects.Layer layer,
            Dictionary<Guid, Dictionary<string, object>> records, List<Guid> order)
        {
            if (layer == null || records.ContainsKey(layer.Id)) return;
            int parentIndex = layer.ParentLayerId == Guid.Empty
                ? -1 : doc.Layers.Find(layer.ParentLayerId, true);
            Rhino.DocObjects.Layer parent = parentIndex < 0
                ? null : doc.Layers[parentIndex];
            if (parent != null) AddLayerChain(doc, parent, records, order);
            var record = new Dictionary<string, object>();
            record["ids"] = new Dictionary<string, object>
            {
                { "rhino", layer.Id.ToString("D") },
            };
            record["name"] = layer.Name ?? "";
            record["parents"] = new List<object>();
            record["children"] = new List<object>();
            record["objects"] = new List<object>();
            records[layer.Id] = record;
            order.Add(layer.Id);
        }

        private static List<string> LayerPath(RhinoDoc doc, Rhino.DocObjects.Layer layer)
        {
            var path = new List<string>();
            while (layer != null)
            {
                path.Add(layer.Name ?? "");
                if (layer.ParentLayerId == Guid.Empty) { layer = null; break; }
                int parentIndex = doc.Layers.Find(layer.ParentLayerId, true);
                layer = parentIndex < 0 ? null : doc.Layers[parentIndex];
            }
            path.Reverse();
            return path;
        }

        private static int ResolveMaterialIndex(RhinoDoc doc, RhinoObject obj,
                                                List<string> warnings)
        {
            ObjectAttributes attributes = obj.Attributes;
            if (attributes.MaterialSource == ObjectMaterialSource.MaterialFromObject)
            {
                if (attributes.MaterialIndex >= 0 && attributes.MaterialIndex < doc.Materials.Count)
                    return attributes.MaterialIndex;
                warnings.Add("object " + attributes.ObjectId.ToString("N")
                    + " names a missing material; left material-less");
                return -1;
            }
            if (attributes.MaterialSource == ObjectMaterialSource.MaterialFromLayer)
            {
                Rhino.DocObjects.Layer layer = doc.Layers[attributes.LayerIndex];
                if (layer != null && layer.RenderMaterialIndex >= 0
                    && layer.RenderMaterialIndex < doc.Materials.Count)
                    return layer.RenderMaterialIndex;
            }
            return -1;
        }

        private static Dictionary<string, object> MaterialRecord(RhinoDoc doc,
                                                                 Material material)
        {
            var record = new Dictionary<string, object>();
            var ids = new Dictionary<string, object>();
            Guid id = material.RenderMaterialInstanceId;
            ids["rhino"] = id == Guid.Empty
                ? "MATERIAL:" + (material.Name ?? "Material")
                : id.ToString("D");
            record["ids"] = ids;
            record["name"] = material.Name ?? "Material";
            double[] viewport = ColorSpace.ToLinear(material.DiffuseColor);
            double[] baseColor = material.IsPhysicallyBased && material.PhysicallyBased != null
                ? ColorSpace.ToLinear(material.PhysicallyBased.BaseColor.AsSystemColor())
                : viewport;
            record["viewport_color"] = StageMaterial.JsonNumbers(viewport);
            record["base_color"] = StageMaterial.JsonNumbers(baseColor);
            record["metallic"] = material.IsPhysicallyBased && material.PhysicallyBased != null
                ? (double)material.PhysicallyBased.Metallic : 0.0;
            record["roughness"] = material.IsPhysicallyBased && material.PhysicallyBased != null
                ? (double)material.PhysicallyBased.Roughness : 0.5;
            record["alpha"] = material.IsPhysicallyBased && material.PhysicallyBased != null
                ? (double)material.PhysicallyBased.Alpha : (1.0 - material.Transparency);
            record["emission_color"] = StageMaterial.JsonNumbers(
                ColorSpace.ToLinear(material.EmissionColor));
            record["emission_strength"] = material.EmissionColor.GetBrightness() > 0.0 ? 1.0 : 0.0;
            record["passthrough"] = new Dictionary<string, object>();
            return record;
        }

        internal static IGH_Goo GooOf(GeometryBase geometry)
        {
            if (geometry == null) return null;
            if (geometry is Mesh) return new GH_Mesh((Mesh)geometry.Duplicate());
            if (geometry is SubD) return new GH_SubD((SubD)geometry.Duplicate());
            if (geometry is Curve) return new GH_Curve((Curve)geometry.Duplicate());
            if (geometry is Brep) return new GH_Brep((Brep)geometry.Duplicate());
            if (geometry is PointCloud) return new GH_PointCloud((PointCloud)geometry.Duplicate());
            if (geometry is Extrusion)
            {
                Mesh[] meshes = Mesh.CreateFromBrep(((Extrusion)geometry).ToBrep(), MeshingParameters.Default);
                if (meshes != null && meshes.Length > 0)
                {
                    Mesh mesh = new Mesh();
                    foreach (Mesh part in meshes) mesh.Append(part);
                    return new GH_Mesh(mesh);
                }
            }
            return null;
        }

        public static RhinoObject AsRhinoObject(object source, RhinoDoc doc)
        {
            RhinoObject direct = source as RhinoObject;
            if (direct != null) return direct;
            if (doc == null || source == null) return null;
            Guid id = Guid.Empty;
            PropertyInfo[] properties = source.GetType().GetProperties(
                BindingFlags.Public | BindingFlags.Instance);
            foreach (PropertyInfo property in properties)
            {
                string name = property.Name;
                if (name != "Id" && name != "ObjectId" && name != "InstanceId") continue;
                if (property.PropertyType != typeof(Guid)) continue;
                try { id = (Guid)property.GetValue(source, null); } catch (Exception) { }
                if (id != Guid.Empty) break;
            }
            if (id == Guid.Empty) return null;
            return doc.Objects.FindId(id);
        }
    }

    public class RhinoProjectComponent : MigratingComponentBase
    {
        public RhinoProjectComponent()
            : base("Project to Rhino", "To Rhino",
                   "Explicitly projects Stage Objects and Materials into the Rhino document.",
                   "Stageloom", "Rhino")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("2b3c4d5e-6f70-4b81-9d2e-1f2a3b4c5d01"); }
        }
        protected override Bitmap Icon { get { return Icons.Get("export"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Objects", "O", "Stage Object records", GH_ParamAccess.list);
            p.AddGenericParameter("Materials", "M", "Stage Material records", GH_ParamAccess.list);
            p.AddGenericParameter("Geometry", "G", "Geometry payloads (optional)", GH_ParamAccess.list);
            p[1].Optional = true;
            p[2].Optional = true;
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddGenericParameter("Objects", "O", "Objects with Rhino GUIDs added", GH_ParamAccess.list);
            p.AddTextParameter("Object IDs", "I", "Projected Rhino GUIDs", GH_ParamAccess.list);
            p.AddTextParameter("Warnings", "W", "Projection warnings", GH_ParamAccess.list);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            var objectGoos = new List<IGH_Goo>();
            var materialGoos = new List<IGH_Goo>();
            var geometry = new List<IGH_Goo>();
            da.GetDataList("Objects", objectGoos);
            da.GetDataList("Materials", materialGoos);
            da.GetDataList("Geometry", geometry);
            var objects = new List<StageObject>();
            var materials = new List<StageMaterial>();
            foreach (IGH_Goo goo in objectGoos)
            {
                StageObject obj = ObjectComponentValues.ObjectFrom(goo);
                if (obj != null) objects.Add(obj);
            }
            foreach (IGH_Goo goo in materialGoos)
            {
                StageMaterial material = ObjectComponentValues.MaterialFrom(goo);
                if (material != null) materials.Add(material);
            }
            List<StageObject> projected;
            List<string> warnings = RhinoProjection.Project(
                RhinoDoc.ActiveDoc, objects, materials, geometry, out projected);
            da.SetDataList("Objects", projected);
            var ids = new List<string>();
            foreach (StageObject obj in projected)
            {
                object raw;
                if (obj != null && obj.Ids.TryGetValue("rhino", out raw))
                    ids.Add(raw as string ?? "");
            }
            da.SetDataList("Object IDs", ids);
            da.SetDataList("Warnings", warnings);
            foreach (string warning in warnings)
                AddRuntimeMessage(GH_RuntimeMessageLevel.Warning, warning);
        }
    }

    public class RhinoReadbackComponent : MigratingComponentBase
    {
        public RhinoReadbackComponent()
            : base("Rhino Readback", "Rhino In",
                   "Reads Rhino objects or ModelObject wrappers into Stage Objects.",
                   "Stageloom", "Rhino")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("2b3c4d5e-6f70-4b81-9d2e-1f2a3b4c5d02"); }
        }
        protected override Bitmap Icon { get { return Icons.Get("import"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Objects", "O", "Rhino objects or ModelObject wrappers", GH_ParamAccess.list);
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddGenericParameter("Objects", "O", "Stage Object records", GH_ParamAccess.list);
            p.AddGenericParameter("Materials", "M", "Stage Material records", GH_ParamAccess.list);
            p.AddGenericParameter("Geometry", "G", "Converted geometry", GH_ParamAccess.list);
            p.AddTextParameter("Warnings", "W", "Readback warnings", GH_ParamAccess.list);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            var inputs = new List<IGH_Goo>();
            da.GetDataList("Objects", inputs);
            var warnings = new List<string>();
            RhinoDoc doc = RhinoDoc.ActiveDoc;
            var rhinoObjects = new List<RhinoObject>();
            foreach (IGH_Goo goo in inputs)
            {
                object source = goo;
                if (goo != null)
                {
                    PropertyInfo property = goo.GetType().GetProperty("Value");
                    if (property != null) source = property.GetValue(goo, null) ?? goo;
                }
                RhinoObject rhino = RhinoReadback.AsRhinoObject(source, doc);
                if (rhino != null) rhinoObjects.Add(rhino);
                else if (source != null) warnings.Add("input is not bound to a Rhino object");
            }
            List<StageObject> objects;
            List<StageMaterial> materials;
            List<IGH_Goo> geometry;
            RhinoReadback.Read(doc, rhinoObjects, out objects, out materials,
                out geometry, warnings);
            da.SetDataList("Objects", objects);
            da.SetDataList("Materials", materials);
            da.SetDataList("Geometry", geometry);
            da.SetDataList("Warnings", warnings);
        }
    }

    public class RhinoDocumentQueryComponent : MigratingComponentBase
    {
        public RhinoDocumentQueryComponent()
            : base("Rhino Document Query", "Rhino Doc",
                   "Gathers Rhino document objects by layer, selection or name filter.",
                   "Stageloom", "Rhino")
        {
        }
        public override Guid ComponentGuid
        {
            get { return new Guid("2b3c4d5e-6f70-4b81-9d2e-1f2a3b4c5d03"); }
        }
        protected override Bitmap Icon { get { return Icons.Get("spreadsheet"); } }
        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddTextParameter("Layer", "L", "Layer path filter (empty = all)", GH_ParamAccess.item);
            p.AddBooleanParameter("Selection Only", "S", "Only selected objects", GH_ParamAccess.item);
            p.AddTextParameter("Name Filter", "N", "Name wildcard filter (empty = all)", GH_ParamAccess.item);
            p.AddBooleanParameter("Include Blocks", "B", "Include block instances", GH_ParamAccess.item);
            p[0].Optional = true;
            p[1].Optional = true;
            p[2].Optional = true;
            p[3].Optional = true;
            ((Grasshopper.Kernel.Parameters.Param_Boolean)p[1]).PersistentData.Append(new GH_Boolean(false));
            ((Grasshopper.Kernel.Parameters.Param_Boolean)p[3]).PersistentData.Append(new GH_Boolean(true));
        }
        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddGenericParameter("Objects", "O", "Stage Object records", GH_ParamAccess.list);
            p.AddGenericParameter("Materials", "M", "Stage Material records", GH_ParamAccess.list);
            p.AddGenericParameter("Geometry", "G", "Converted geometry", GH_ParamAccess.list);
            p.AddTextParameter("Warnings", "W", "Query warnings", GH_ParamAccess.list);
        }
        protected override void SolveInstance(IGH_DataAccess da)
        {
            string layerFilter = "";
            string nameFilter = "";
            bool selectionOnly = false;
            bool includeBlocks = true;
            da.GetData("Layer", ref layerFilter);
            da.GetData("Selection Only", ref selectionOnly);
            da.GetData("Name Filter", ref nameFilter);
            da.GetData("Include Blocks", ref includeBlocks);
            var warnings = new List<string>();
            RhinoDoc doc = RhinoDoc.ActiveDoc;
            var found = new List<RhinoObject>();
            if (doc == null)
            {
                warnings.Add("no active Rhino document");
            }
            else
            {
                var settings = new ObjectEnumeratorSettings();
                settings.NormalObjects = true;
                settings.LockedObjects = true;
                settings.HiddenObjects = true;
                if (selectionOnly) settings.SelectedObjectsFilter = true;
                if (!string.IsNullOrEmpty(nameFilter)) settings.NameFilter = nameFilter;
                foreach (RhinoObject obj in doc.Objects.GetObjectList(settings))
                {
                    if (obj == null) continue;
                    if (!includeBlocks && obj.ObjectType == ObjectType.InstanceReference) continue;
                    if (!string.IsNullOrEmpty(layerFilter))
                    {
                        Rhino.DocObjects.Layer layer = doc.Layers[obj.Attributes.LayerIndex];
                        string path = layer == null ? "" : layer.FullPath;
                        if (path != layerFilter && (layer == null || layer.Name != layerFilter))
                            continue;
                    }
                    found.Add(obj);
                }
            }
            List<StageObject> objects;
            List<StageMaterial> materials;
            List<IGH_Goo> geometry;
            RhinoReadback.Read(doc, found, out objects, out materials,
                out geometry, warnings);
            da.SetDataList("Objects", objects);
            da.SetDataList("Materials", materials);
            da.SetDataList("Geometry", geometry);
            da.SetDataList("Warnings", warnings);
        }
    }
}
