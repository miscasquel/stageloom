// Warnings and helpers for geometry carried verbatim across the bridge even
// though Rhino's default single-precision validity check rejects it.
//
// Blender stores raw mesh topology and accepts distinct vertices that share a
// position (zero-area Boolean debris, for example). Conversion's
// double-precision mesh separates those corners inside their float rounding
// bin, so the mesh is valid while Stage Out still reads the original
// single-precision coordinates. Stage In warns once per affected mesh or block;
// Stage Out reports the same condition as a geometry_invalid response warning.

using System;
using Grasshopper.Kernel.Types;
using Rhino.Geometry;
using Stageloom.Core;

namespace Stageloom
{
    internal static class CarriedGeometry
    {
        /// <summary>Wrap a Stage In mesh and report when its original float
        /// corners fail Rhino's validity rule.</summary>
        public static GH_Mesh Mesh(Mesh mesh, string subject, Action<string> warning)
        {
            if (mesh == null) return new GH_Mesh((Mesh)null);
            string reason = Conversion.MeshGeometryReason(mesh);
            if (reason != null && warning != null)
                warning(Conversion.InvalidGeometryMessage(subject, reason));
            return new GH_Mesh(mesh);
        }

        /// <summary>A one-line validity reason for any IGH_Goo, so warnings stay
        /// readable in the Grasshopper component message list.</summary>
        public static string WhyInvalid(IGH_Goo goo)
        {
            if (goo == null) return "the geometry is null";
            string why;
            try
            {
                why = goo.IsValidWhyNot;
            }
            catch (Exception)
            {
                why = null;
            }
            return Conversion.OneLineReason(why,
                "the geometry failed Rhino's validity check");
        }
    }
}
