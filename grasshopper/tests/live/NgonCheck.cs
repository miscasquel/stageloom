// Live Rhino check: Stage In must tessellate concave n-gons inside their
// boundary, and Stage Out must encode an n-gon after a triangulated grid and
// not silently drop the hole of an n-gon that cannot travel as one wire
// polygon.
//
// RhinoCommon's Mesh/ngon types need a live Rhino process, so this cannot run
// in the wine console harness. Run it through Rhino's C# script editor, or via
// the Rhino MCP `run_csharp` tool, with the Stageloom .gha loaded.
//
// Expected on the fixed build:
//   PASS: n-gon encoding and tessellation (concave boundary exact, pentagon
//   boundary exact, holey n-gon flattened)
//
// The concave case guards Stage In: the old constant-vertex fan cut across a
// doorway-like notch; Rhino's own tessellation must keep every triangle inside
// the polygon and preserve the n-gon boundary.
//
// The simple case guards the n-gon boundary: Stage Out must use
// FaceIndexList(), not the boundary vertex list, or faces above four sides
// throw NullReferenceException.
//
// The holey case is the L2 guard: a ring of four quads registered as one
// n-gon with an inner boundary must be sent as the underlying faces with an
// `ngon_holes` warning. The wire format carries one polygon per face_counts
// entry and cannot carry holes. Slits take the same RhinoCommon edge-count
// test (`NgonHasHoles`) and the same fan-face path.

using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using Rhino.Geometry;

NgonCheckScript.Run();

public static class NgonCheckScript
{
    private static int _failures;

    public static void Run()
    {
        CheckConcaveNgonBuild();
        CheckSimplePentagon();
        CheckHoleyNgon();
        if (_failures == 0)
            Console.WriteLine("PASS: n-gon encoding and tessellation "
                + "(concave boundary exact, pentagon boundary exact, holey n-gon flattened)");
        else
            Console.WriteLine("FAIL: " + _failures + " n-gon check(s)");
    }

    private static void CheckConcaveNgonBuild()
    {
        Assembly assembly = Stageloom();
        if (assembly == null) return;
        Type sectionType = assembly.GetType("Stageloom.Core.Section");
        if (sectionType == null)
        {
            Fail("concave: Stageloom.Core.Section is missing");
            return;
        }
        float[] positions = new float[]
        {
            0, 0, 0,
            4, 0, 0,
            4, 1, 0,
            2, 1, 0,
            2, 2, 0,
            4, 2, 0,
            4, 3, 0,
            0, 3, 0,
        };
        uint[] counts = new uint[] { 8 };
        uint[] indices = new uint[] { 0, 1, 2, 3, 4, 5, 6, 7 };
        object verts = sectionType.GetMethod("Floats",
            new[] { typeof(string), typeof(float[]) })
            .Invoke(null, new object[] { "mesh.verts", positions });
        object faceCounts = sectionType.GetMethod("U32",
            new[] { typeof(string), typeof(uint[]) })
            .Invoke(null, new object[] { "mesh.face_counts", counts });
        object faceIndices = sectionType.GetMethod("U32",
            new[] { typeof(string), typeof(uint[]) })
            .Invoke(null, new object[] { "mesh.face_indices", indices });
        object frame = Frame(assembly,
            new List<object> { verts, faceCounts, faceIndices });
        if (frame == null) return;

        object converted = Invoke(assembly, "Stageloom.Core.Conversion",
            "MeshFromSections", new object[] { frame, 1.0, "" });
        Mesh mesh = converted as Mesh;
        if (mesh == null)
        {
            Fail("concave: MeshFromSections returned null");
            return;
        }

        double area = 0;
        bool allTriangles = mesh.Faces.Count == 6;
        bool coversNotch = false;
        for (int i = 0; i < mesh.Faces.Count; i++)
        {
            MeshFace face = mesh.Faces[i];
            if (!face.IsTriangle)
            {
                allTriangles = false;
                continue;
            }
            Point3f a = mesh.Vertices[face.A];
            Point3f b = mesh.Vertices[face.B];
            Point3f c = mesh.Vertices[face.C];
            area += TriangleArea(a, b, c);
            if (PointInTriangle(3.0, 1.5, a, b, c)) coversNotch = true;
        }
        if (!mesh.IsValid || !allTriangles || Math.Abs(area - 10.0) > 1e-4 || coversNotch)
            Fail("concave: expected a valid 6-triangle tessellation of area 10 that "
                + "stays out of the notch; got valid=" + mesh.IsValid
                + ", " + mesh.Faces.Count + " faces, area " + area
                + ", covers notch=" + coversNotch);

        uint[] boundary = mesh.Ngons.Count == 1
            ? mesh.Ngons.GetNgon(0).BoundaryVertexIndexList() : null;
        bool boundaryExact = boundary != null && boundary.Length == 8;
        for (int i = 0; boundaryExact && i < 8; i++)
            boundaryExact = boundary[i] == indices[i];
        if (mesh.Ngons.Count != 1 || !boundaryExact)
            Fail("concave: expected one n-gon with boundary 0,1,2,3,4,5,6,7; got "
                + (boundary == null ? "no n-gon" : Join(boundary, 0, boundary.Length)));

        object sections = InvokeSections(assembly, new object[] { mesh, 1.0 });
        uint[] outCounts = SectionU32(sections, "mesh.face_counts");
        uint[] outIndices = SectionU32(sections, "mesh.face_indices");
        if (outCounts == null || outIndices == null) return;
        bool roundTrip = outCounts.Length == 1 && outCounts[0] == 8
            && outIndices.Length == 8;
        for (int i = 0; roundTrip && i < 8; i++)
            roundTrip = outIndices[i] == indices[i];
        if (!roundTrip)
            Fail("concave: Stage Out did not return the original n-gon boundary; counts="
                + Join(outCounts, 0, outCounts.Length) + " indices="
                + Join(outIndices, 0, outIndices.Length));
    }

    private static void CheckSimplePentagon()
    {
        int nx = 4, ny = 4;
        var mesh = new Mesh();
        for (int y = 0; y <= ny; y++)
            for (int x = 0; x <= nx; x++)
                mesh.Vertices.Add(x * 0.1, y * 0.1, 0);

        for (int y = 0; y < ny; y++)
        {
            for (int x = 0; x < nx; x++)
            {
                int a = y * (nx + 1) + x;
                int b = a + 1;
                int c = a + nx + 1;
                int d = c + 1;
                mesh.Faces.AddFace(a, b, d);
                mesh.Faces.AddFace(a, d, c);
            }
        }

        int nb = mesh.Vertices.Count;
        mesh.Vertices.Add(10, 0, 0);
        mesh.Vertices.Add(11, 0, 0);
        mesh.Vertices.Add(11, 1, 0);
        mesh.Vertices.Add(10.5, 1.5, 0);
        mesh.Vertices.Add(10, 1, 0);

        var fan = new List<int>();
        for (int k = 1; k + 1 < 5; k++)
        {
            int faceIndex = mesh.Faces.Count;
            mesh.Faces.AddFace(nb, nb + k, nb + k + 1);
            fan.Add(faceIndex);
        }
        mesh.Ngons.AddNgon(MeshNgon.Create(
            new int[] { nb, nb + 1, nb + 2, nb + 3, nb + 4 }, fan.ToArray()));

        Assembly assembly = Stageloom();
        if (assembly == null) return;

        object sections = InvokeSections(assembly, new object[] { mesh, 1.0 });
        uint[] counts = SectionU32(sections, "mesh.face_counts");
        uint[] indices = SectionU32(sections, "mesh.face_indices");
        if (counts == null || indices == null) return;

        int triangles = 0;
        foreach (uint count in counts)
            if (count == 3) triangles++;

        // 32 grid triangles plus the one pentagon; the three fan triangles must
        // not leak into the output beside it.
        if (counts.Length != 33)
            Fail("simple: expected 33 output faces, got " + counts.Length);
        else if (triangles != 32)
            Fail("simple: expected 32 triangles, got " + triangles + " (fan leakage?)");
        else if (counts[counts.Length - 1] != 5)
            Fail("simple: last face is not the pentagon");
        else
        {
            int at = indices.Length - 5;
            bool exact = indices.Length == 101
                && indices[at] == nb
                && indices[at + 1] == nb + 1
                && indices[at + 2] == nb + 2
                && indices[at + 3] == nb + 3
                && indices[at + 4] == nb + 4;
            if (!exact)
                Fail("simple: pentagon boundary is " + Join(indices, at, 5)
                    + ", expected " + nb + "," + (nb + 1) + "," + (nb + 2) + ","
                    + (nb + 3) + "," + (nb + 4) + " and 101 indices");
        }
    }

    private static void CheckHoleyNgon()
    {
        // A square ring of four quads; the inner square is a hole.
        var mesh = new Mesh();
        mesh.Vertices.Add(0, 0, 0);
        mesh.Vertices.Add(4, 0, 0);
        mesh.Vertices.Add(4, 4, 0);
        mesh.Vertices.Add(0, 4, 0);
        mesh.Vertices.Add(1, 1, 0);
        mesh.Vertices.Add(3, 1, 0);
        mesh.Vertices.Add(3, 3, 0);
        mesh.Vertices.Add(1, 3, 0);
        mesh.Faces.AddFace(0, 1, 5, 4);
        mesh.Faces.AddFace(1, 2, 6, 5);
        mesh.Faces.AddFace(2, 3, 7, 6);
        mesh.Faces.AddFace(3, 0, 4, 7);
        var fan = new List<int> { 0, 1, 2, 3 };
        mesh.Ngons.AddNgon(MeshNgon.Create(new int[] { 0, 1, 2, 3 }, fan));

        Assembly assembly = Stageloom();
        if (assembly == null) return;

        Type warningType = assembly.GetType("Stageloom.Core.WireWarning");
        if (warningType == null)
        {
            Fail("holey: Stageloom.Core.WireWarning is missing");
            return;
        }
        Type warningListType = typeof(List<>).MakeGenericType(warningType);
        object warnings = Activator.CreateInstance(warningListType);

        object sections = InvokeSections(assembly,
            new object[] { mesh, 1.0, warnings });
        uint[] counts = SectionU32(sections, "mesh.face_counts");
        uint[] indices = SectionU32(sections, "mesh.face_indices");
        if (counts == null || indices == null) return;

        // The four ring quads are sent unchanged, in mesh face order.
        uint[] expected = new uint[]
        {
            0, 1, 5, 4,
            1, 2, 6, 5,
            2, 3, 7, 6,
            3, 0, 4, 7
        };
        if (counts.Length != 4 || indices.Length != expected.Length)
            Fail("holey: expected 4 quads / " + expected.Length + " indices, got "
                + counts.Length + " faces / " + indices.Length + " indices");
        else
        {
            bool exact = true;
            for (int i = 0; i < counts.Length; i++)
                exact = exact && counts[i] == 4;
            for (int i = 0; i < expected.Length; i++)
                exact = exact && indices[i] == expected[i];
            if (!exact)
                Fail("holey: fan faces changed; counts=" + Join(counts, 0, counts.Length)
                    + " indices=" + Join(indices, 0, indices.Length));
        }

        bool warned = false;
        foreach (object warning in (System.Collections.IEnumerable)warnings)
        {
            string code = (string)warning.GetType().GetField("Code").GetValue(warning);
            if (code == "ngon_holes") warned = true;
        }
        if (!warned)
            Fail("holey: expected an ngon_holes warning");

        // Without a warning channel the same mesh must fail loudly, not lose
        // the hole silently.
        try
        {
            InvokeSections(assembly, new object[] { mesh, 1.0 });
            Fail("holey: two-argument SectionsFromMesh did not reject the hole");
        }
        catch (TargetInvocationException ex)
        {
            Exception inner = ex.InnerException ?? ex;
            string message = inner.Message ?? "";
            if (inner.GetType().Name != "FrameException"
                || message.IndexOf("holes", StringComparison.OrdinalIgnoreCase) < 0)
                Fail("holey: expected FrameException about holes, got "
                    + inner.GetType().Name + ": " + message);
        }
    }

    // ------------------------------------------------------------- reflection

    private static Assembly Stageloom()
    {
        Assembly assembly = AppDomain.CurrentDomain.GetAssemblies()
            .FirstOrDefault(a => a.GetName().Name == "Stageloom");
        if (assembly == null) Fail("Stageloom assembly is not loaded");
        return assembly;
    }

    private static object InvokeSections(Assembly assembly, object[] args)
    {
        Type conversion = assembly.GetType("Stageloom.Core.Conversion");
        MethodInfo method = conversion == null ? null : conversion.GetMethods()
            .FirstOrDefault(m => m.Name == "SectionsFromMesh"
                && m.GetParameters().Length == args.Length);
        if (method == null)
        {
            Fail("SectionsFromMesh with " + args.Length + " arguments is missing");
            return null;
        }
        return method.Invoke(null, args);
    }

    private static object Invoke(Assembly assembly, string typeName, string methodName, object[] args)
    {
        Type type = assembly.GetType(typeName);
        MethodInfo method = type == null ? null : type.GetMethods()
            .FirstOrDefault(m => m.Name == methodName
                && m.GetParameters().Length == args.Length
                && ParametersMatch(m.GetParameters(), args));
        if (method == null)
        {
            Fail(typeName + "." + methodName + " with " + args.Length + " arguments is missing");
            return null;
        }
        try
        {
            return method.Invoke(null, args);
        }
        catch (TargetInvocationException ex)
        {
            Exception inner = ex.InnerException ?? ex;
            Fail(typeName + "." + methodName + ": " + inner.GetType().Name + ": " + inner.Message);
            return null;
        }
    }

    private static object Frame(Assembly assembly, object sections)
    {
        Type frameType = assembly.GetType("Stageloom.Core.DecodedFrame");
        Type sectionType = assembly.GetType("Stageloom.Core.Section");
        if (frameType == null || sectionType == null)
        {
            Fail("the codec frame types are missing");
            return null;
        }
        Type listType = typeof(List<>).MakeGenericType(sectionType);
        object list = Activator.CreateInstance(listType);
        foreach (object section in (IEnumerable)sections) ((IList)list).Add(section);
        return frameType.GetMethod("FromSections").Invoke(null, new object[]
        {
            new Dictionary<string, object>(), list,
        });
    }

    private static bool ParametersMatch(ParameterInfo[] parameters, object[] args)
    {
        for (int i = 0; i < parameters.Length; i++)
        {
            if (parameters[i].ParameterType.IsByRef) continue;
            if (args[i] == null)
            {
                if (parameters[i].ParameterType.IsValueType) return false;
                continue;
            }
            if (!parameters[i].ParameterType.IsInstanceOfType(args[i])) return false;
        }
        return true;
    }

    private static double TriangleArea(Point3f a, Point3f b, Point3f c)
    {
        double ux = b.X - a.X, uy = b.Y - a.Y, uz = b.Z - a.Z;
        double vx = c.X - a.X, vy = c.Y - a.Y, vz = c.Z - a.Z;
        double cx = uy * vz - uz * vy;
        double cy = uz * vx - ux * vz;
        double cz = ux * vy - uy * vx;
        return 0.5 * Math.Sqrt(cx * cx + cy * cy + cz * cz);
    }

    private static bool PointInTriangle(double px, double py,
                                        Point3f a, Point3f b, Point3f c)
    {
        double d1 = (px - b.X) * (a.Y - b.Y) - (a.X - b.X) * (py - b.Y);
        double d2 = (px - c.X) * (b.Y - c.Y) - (b.X - c.X) * (py - c.Y);
        double d3 = (px - a.X) * (c.Y - a.Y) - (c.X - a.X) * (py - a.Y);
        bool neg = d1 < -1e-9 || d2 < -1e-9 || d3 < -1e-9;
        bool pos = d1 > 1e-9 || d2 > 1e-9 || d3 > 1e-9;
        return !(neg && pos);
    }

    private static uint[] SectionU32(object sections, string name)
    {
        if (sections == null) return null;
        foreach (object section in (System.Collections.IEnumerable)sections)
        {
            Type type = section.GetType();
            if ((string)type.GetField("Name").GetValue(section) == name)
                return (uint[])type.GetMethod("ToU32").Invoke(section, null);
        }
        Fail(name + " is missing");
        return null;
    }

    private static string Join(uint[] values, int at, int count)
    {
        var parts = new List<string>();
        for (int i = 0; i < count && at + i < values.Length; i++)
            parts.Add(values[at + i].ToString());
        return string.Join(",", parts.ToArray());
    }

    private static void Fail(string message)
    {
        _failures++;
        Console.WriteLine("FAIL: " + message);
    }
}
