// The unified Stage In geometry: one frame, one list of goos.
//
// Everything leaves through `Geometry`, in a fixed order — mesh, SubD cage,
// curves, points, then block instances. The kind is decided by the protocol
// sections (`mesh.*`, `subd.*`, `crv.*`, `pts.*`, `inst.*`); absent and empty
// groups contribute nothing.
//
// This lives outside Conversion.cs because it builds Grasshopper goos; the core
// conversions stay RhinoCommon-only for the console tests.

using System;
using System.Collections.Generic;
using Grasshopper.Kernel.Types;
using Stageloom.Core;
using Rhino.Geometry;

namespace Stageloom
{
    public static class StageGeometry
    {
        /// <summary>Build the stage's geometry list from a decoded frame, with
        /// every attribute the frame carries attached to its geometry's
        /// UserDictionary (the platform <see cref="AttributeStore"/> puts them
        /// on). <paramref name="note"/> receives conversion remarks (SubD
        /// creases) so the component can surface them without owning the
        /// conversion.</summary>
        public static List<IGH_Goo> Build(DecodedFrame frame, double scale,
                                          List<Dictionary<string, object>> attributes,
                                          Action<string> note)
        {
            return Build(frame, scale, attributes, note, note);
        }

        /// <summary>Build with a separate <paramref name="warning"/> channel for
        /// geometry whose original float locations fail Rhino's single-precision
        /// validity check (for example a mesh with coincident corners). Structural
        /// and lossy-conversion remarks keep using <paramref name="note"/>.</summary>
        public static List<IGH_Goo> Build(DecodedFrame frame, double scale,
                                          List<Dictionary<string, object>> attributes,
                                          Action<string> note, Action<string> warning)
        {
            return Build(frame, scale, attributes, note, warning, null);
        }

        public static List<IGH_Goo> Build(DecodedFrame frame, double scale,
                                          List<Dictionary<string, object>> attributes,
                                          Action<string> note, Action<string> warning,
                                          StageMetadataProvider metadata)
        {
            var geometry = new List<IGH_Goo>();
            BuildPrefix(frame, "", scale, attributes, null, null, note, warning, geometry);
            for (int i = 0; i < geometry.Count; i++)
            {
                string attachment = metadata == null ? "" : metadata.BaseAttachment(i);
                Transform baseTransform;
                if (metadata != null
                    && metadata.BaseTransform(i, scale, out baseTransform)
                    && !StageObjectCarrier.IsIdentityTransform(baseTransform))
                {
                    ApplyTransform(geometry[i], baseTransform);
                }
                IGH_Goo model = StageObjectCarrier.EnsureModel(geometry[i], attachment, scale);
                if (model != null) geometry[i] = model;
            }

            // Blocks last: the document definitions they need are built from the
            // frame's definition groups, and each row becomes a reference goo.
            Instances.Build(frame, scale, attributes, geometry, note, warning, metadata);

            return geometry;
        }

        private static void ApplyTransform(IGH_Goo goo, Transform xform)
        {
            GH_Mesh mesh = goo as GH_Mesh;
            if (mesh != null && mesh.Value != null) { mesh.Value.Transform(xform); return; }
            GH_SubD subd = goo as GH_SubD;
            if (subd != null && subd.Value != null) { subd.Value.Transform(xform); return; }
            GH_Curve curve = goo as GH_Curve;
            if (curve != null && curve.Value != null) { curve.Value.Transform(xform); return; }
            GH_PointCloud cloud = goo as GH_PointCloud;
            if (cloud != null && cloud.Value != null) { cloud.Value.Transform(xform); return; }
        }

        public static List<IGH_Goo> BuildPrefix(
            DecodedFrame frame, string prefix, double scale,
            List<Dictionary<string, object>> attributes, long? definition, long? part,
            Action<string> note, Action<string> warning)
        {
            var geometry = new List<IGH_Goo>();
            BuildPrefix(frame, prefix, scale, attributes, definition, part, note, warning, geometry);
            return geometry;
        }

        private static void BuildPrefix(
            DecodedFrame frame, string prefix, double scale,
            List<Dictionary<string, object>> attributes, long? definition, long? part,
            Action<string> note, Action<string> warning, List<IGH_Goo> geometry)
        {
            if (frame.Find(prefix + "mesh.verts") != null)
            {
                Mesh mesh = Conversion.MeshFromSections(frame, scale, prefix);
                if (mesh != null && mesh.Vertices.Count > 0)
                {
                    if (mesh.Faces.Count == 0 && note != null)
                        note("mesh has no faces; its edges are not carried by the mesh wire");
                    AttributeStore.Attach(mesh, "mesh", attributes, frame.Sections,
                        definition, note, part);
                    geometry.Add(CarriedGeometry.Mesh(mesh, "Mesh", warning));
                }
            }

            if (frame.Find(prefix + "subd.verts") != null)
            {
                var notes = new List<WireWarning>();
                SubD subd = Conversion.SubDFromSections(frame, scale, notes, prefix);
                foreach (WireWarning conversionWarning in notes)
                    if (note != null) note(conversionWarning.Message);
                if (subd != null)
                {
                    AttributeStore.Attach(subd, "subd", attributes, frame.Sections,
                        definition, note, part);
                    geometry.Add(new GH_SubD(subd));
                }
            }

            var curves = Conversion.CurvesFromSections(frame, scale, prefix);
            if (curves.Count > 0)
            {
                Section countsSection = frame.Find(prefix + "crv.counts");
                uint[] counts = countsSection != null ? countsSection.ToU32() : null;
                AttributeStore.AttachCurves(curves, counts, attributes, frame.Sections,
                    definition, note, part);
                foreach (Curve curve in curves)
                    geometry.Add(new GH_Curve(curve));
            }

            // Points travel as one point cloud item: it is the geometry kind
            // Blender sends (`pts.*` is a point cloud), it carries point colours
            // natively, and it is the only point-shaped geometry that can hold
            // attributes (a GH_Point wraps a struct, which cannot).
            PointCloud cloud = Conversion.PointCloudFromSections(frame, scale, prefix);
            if (cloud != null)
            {
                AttributeStore.Attach(cloud, "pts", attributes, frame.Sections,
                    definition, note, part);
                geometry.Add(new GH_PointCloud(cloud));
            }
        }

        /// <summary>The attribute names of a frame's descriptors, in frame order.
        /// Stage In publishes them so a definition can see what Blender carries
        /// without guessing; the values come through Get Attribute.</summary>
        public static List<string> AttributeNames(List<Dictionary<string, object>> attributes)
        {
            var names = new List<string>();
            if (attributes == null) return names;
            foreach (Dictionary<string, object> descriptor in attributes)
            {
                string name = Json.GetString(descriptor, "name");
                if (!string.IsNullOrEmpty(name)) names.Add(name);
            }
            return names;
        }
    }
}
