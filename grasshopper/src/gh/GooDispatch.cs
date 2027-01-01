// Sorts GH goo into the geometry kinds Stage Out accepts. One source of truth
// for the component and the live conversion checks.
//
// The generic path is goo.CastTo<T>, which handles GH_Circle, GH_Arc, GH_Line,
// GH_Polyline, GH_Rectangle and custom goos. Breps and SubDs are matched before
// the cast chain so their lossy mesh conversion keeps its warning.

using System;
using System.Collections.Generic;
using Grasshopper.Kernel;
using Grasshopper.Kernel.Types;
using Rhino.Geometry;
using Stageloom.Core;

namespace Stageloom
{
    public static class GooDispatch
    {
        /// <summary>Appends each goo to the right list; unsupported types are
        /// named in <paramref name="ignored"/>. Geometry that can carry
        /// attributes is also appended to <paramref name="sources"/> (when the
        /// caller passes a list): Stage Out harvests the dictionaries from
        /// there, because a flattened point cloud otherwise loses them.
        /// Instance references go to <paramref name="instances"/> when the
        /// caller collects them (protocol §5.2); otherwise they are ignored.
        /// This legacy overload keeps only the positions of point clouds.</summary>
        public static void Collect(
            IEnumerable<IGH_Goo> goos,
            List<Mesh> meshes, List<Curve> curves, List<Point3d> points,
            List<SubD> subds, List<Brep> breps, List<string> ignored,
            List<Rhino.Geometry.GeometryBase> sources = null,
            List<GH_InstanceReference> instances = null)
        {
            CollectCore(goos, meshes, curves,
                delegate(Point3d point) { points.Add(point); },
                delegate(PointCloud cloud) { points.AddRange(cloud.GetPoints()); },
                subds, breps, ignored, sources, instances);
        }

        /// <summary>Appends each goo to the right list, keeping a point
        /// cloud's native per-point colours with its points in the
        /// <see cref="Conversion.PointBatch"/>.</summary>
        public static void Collect(
            IEnumerable<IGH_Goo> goos,
            List<Mesh> meshes, List<Curve> curves, Conversion.PointBatch points,
            List<SubD> subds, List<Brep> breps, List<string> ignored,
            List<Rhino.Geometry.GeometryBase> sources = null,
            List<GH_InstanceReference> instances = null)
        {
            CollectCore(goos, meshes, curves,
                delegate(Point3d point) { points.Add(point); },
                delegate(PointCloud cloud) { points.Add(cloud); },
                subds, breps, ignored, sources, instances);
        }

        private static void CollectCore(
            IEnumerable<IGH_Goo> goos,
            List<Mesh> meshes, List<Curve> curves,
            Action<Point3d> addPoint, Action<PointCloud> addCloud,
            List<SubD> subds, List<Brep> breps, List<string> ignored,
            List<Rhino.Geometry.GeometryBase> sources,
            List<GH_InstanceReference> instances)
        {
            foreach (IGH_Goo goo in goos)
            {
                if (goo == null) continue;

                GH_InstanceReference instance = goo as GH_InstanceReference;
                if (instance != null)
                {
                    if (instances != null) instances.Add(instance);
                    else ignored.Add(goo.TypeName);
                    continue;
                }
                // A block instance can also arrive wrapped (the Model Object
                // route): the goo cast is what unwraps it. Tried before the
                // geometry casts, or the wrapper would flatten to a mesh.
                Grasshopper.Rhinoceros.Model.ModelObject modelObject =
                    goo as Grasshopper.Rhinoceros.Model.ModelObject;
                if (modelObject != null)
                {
                    GH_InstanceReference wrapped;
                    if (modelObject.CastTo<GH_InstanceReference>(out wrapped) && wrapped != null)
                    {
                        if (instances != null) instances.Add(wrapped);
                        else ignored.Add(goo.TypeName);
                        continue;
                    }
                    IGH_Goo unwrapped = StageObjectCarrier.UnwrapGeometry(modelObject);
                    if (unwrapped != null)
                        CollectCore(new IGH_Goo[] { unwrapped },
                            meshes, curves, addPoint, addCloud, subds, breps, ignored,
                            sources, instances);
                    else ignored.Add(goo.TypeName);
                    continue;
                }

                // GH_Surface derives from GH_Brep, so surfaces land here too.
                GH_Brep brepGoo = goo as GH_Brep;
                if (brepGoo != null)
                {
                    breps.Add(brepGoo.Value);
                    continue;
                }
                GH_Mesh meshGoo = goo as GH_Mesh;
                if (meshGoo != null)
                {
                    meshes.Add(meshGoo.Value);
                    if (sources != null && meshGoo.Value != null) sources.Add(meshGoo.Value);
                    continue;
                }
                GH_SubD subdGoo = goo as GH_SubD;
                if (subdGoo != null)
                {
                    if (subdGoo.Value == null)
                    {
                        if (ignored != null) ignored.Add("null SubD");
                        continue;
                    }
                    subds.Add(subdGoo.Value);
                    if (sources != null) sources.Add(subdGoo.Value);
                    continue;
                }
                // A point cloud is how Stage In hands points over; the batch
                // keeps its native colours beside the shared point group.
                GH_PointCloud cloudGoo = goo as GH_PointCloud;
                if (cloudGoo != null && cloudGoo.Value != null)
                {
                    addCloud(cloudGoo.Value);
                    if (sources != null) sources.Add(cloudGoo.Value);
                    continue;
                }

                Curve curve = CurveFromGoo(goo);
                if (curve != null)
                {
                    curves.Add(curve);
                    continue;
                }
                Point3d point;
                if (goo.CastTo<Point3d>(out point))
                {
                    addPoint(point);
                    continue;
                }
                // Last resort: anything that can become a mesh or a Brep
                // (extrusions, custom geometry goos).
                Mesh mesh;
                if (goo.CastTo<Mesh>(out mesh) && mesh != null)
                {
                    meshes.Add(mesh);
                    continue;
                }
                Brep brep;
                if (goo.CastTo<Brep>(out brep) && brep != null)
                {
                    breps.Add(brep);
                    continue;
                }

                ignored.Add(goo.TypeName);
            }
        }

        /// <summary>A Curve for any curve goo, or null.
        ///
        /// The struct-backed goos (GH_Circle, GH_Arc, GH_Line, GH_Rectangle) have
        /// no CastTo<Curve> override and fail GH_Convert.ToCurve(Primary) — an
        /// isinst on Curve — so they are unwrapped by hand. That gap is the live
        /// Circle bug. Everything else goes through the goo's own cast, then
        /// Secondary (which must not turn a Brep into its edge curves).</summary>
        private static Curve CurveFromGoo(IGH_Goo goo)
        {
            GH_Circle circle = goo as GH_Circle;
            if (circle != null) return circle.Value.ToNurbsCurve();
            GH_Arc arc = goo as GH_Arc;
            if (arc != null) return arc.Value.ToNurbsCurve();
            GH_Line line = goo as GH_Line;
            if (line != null) return new LineCurve(line.Value);
            GH_Rectangle rectangle = goo as GH_Rectangle;
            if (rectangle != null) return rectangle.Value.ToNurbsCurve();

            Curve curve;
            if (goo.CastTo<Curve>(out curve) && curve != null) return curve;
            if (!(goo is GH_Brep) && GH_Convert.ToCurve(goo, ref curve, GH_Conversion.Secondary))
                return curve;
            return null;
        }
    }
}
