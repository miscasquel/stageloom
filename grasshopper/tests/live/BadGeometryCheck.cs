// Live Rhino check: a mesh with coincident corners (valid to Blender, invalid
// to single-precision ON_MeshFace::IsValid) must cross Stage In and Stage Out
// unchanged, with warnings on the Grasshopper side.
//
// RhinoCommon's Mesh types need a live Rhino process, so this cannot run in the
// wine console harness. Run it through Rhino's C# script editor, or via the
// Rhino MCP `run_csharp` tool, with the fixed Stageloom .gha loaded.
//
// Expected on the fixed build:
//   PASS: bad geometry carried (Stage In warning, valid block, exact Stage Out
//   round trip with geometry_invalid warning)

using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using Rhino.Geometry;

BadGeometryCheckScript.Run();

public static class BadGeometryCheckScript
{
    private static int _failures;

    public static void Run()
    {
        Assembly assembly = Stageloom();
        if (assembly == null)
        {
            Report();
            return;
        }
        Type sectionType = assembly.GetType("Stageloom.Core.Section");
        Type frameType = assembly.GetType("Stageloom.Core.DecodedFrame");
        Type stageGeometryType = assembly.GetType("Stageloom.StageGeometry");
        Type instancesType = assembly.GetType("Stageloom.Instances");
        Type gooType = FindType("Grasshopper.Kernel.Types.IGH_Goo");
        Type instanceType = FindType("Grasshopper.Kernel.Types.GH_InstanceReference");
        Type warningType = assembly.GetType("Stageloom.Core.WireWarning");
        if (sectionType == null || frameType == null || stageGeometryType == null
            || instancesType == null || gooType == null || instanceType == null
            || warningType == null)
        {
            Fail("required Stageloom/Grasshopper types are missing");
            Report();
            return;
        }

        float[] positions = new float[]
        {
            0, 0, 0,
            1, 0, 0,
            1, 0, 0,
            1, 1, 0,
        };
        uint[] counts = new uint[] { 3, 3 };
        uint[] indices = new uint[] { 0, 1, 2, 1, 3, 2 };
        object verts = Section(sectionType, "Floats", "idef.0.mesh.verts", positions);
        object faceCounts = Section(sectionType, "U32", "idef.0.mesh.face_counts", counts);
        object faceIndices = Section(sectionType, "U32", "idef.0.mesh.face_indices", indices);
        var sections = new List<object> { verts, faceCounts, faceIndices };
        sections.Add(Section(sectionType, "U32", "inst.ref_def", new uint[] { 0 }));
        float[] identity = new float[]
        {
            1, 0, 0, 0,
            0, 1, 0, 0,
            0, 0, 1, 0,
            0, 0, 0, 1,
        };
        sections.Add(Section(sectionType, "Floats", "inst.transforms", identity));

        var definitions = new List<object>();
        var definition = new Dictionary<string, object>();
        definition["name"] = "BadWall";
        definitions.Add(definition);
        var header = new Dictionary<string, object>();
        header["definitions"] = definitions;
        object frame = MakeFrame(frameType, sectionType, header, sections);
        if (frame == null)
        {
            Report();
            return;
        }

        Type gooListType = typeof(List<>).MakeGenericType(gooType);
        object geometry = Activator.CreateInstance(gooListType);
        var notes = new List<string>();
        var warnings = new List<string>();
        Action<string> noteAction = delegate(string text) { notes.Add(text); };
        Action<string> warningAction = delegate(string text) { warnings.Add(text); };
        MethodInfo build = stageGeometryType.GetMethods(BindingFlags.Public | BindingFlags.Static)
            .FirstOrDefault(m => m.Name == "Build" && m.GetParameters().Length == 5);
        if (build == null)
        {
            Fail("StageGeometry.Build with warning channel is missing");
            Report();
            return;
        }
        try
        {
            build.Invoke(null, new object[]
            {
                frame, 1.0, null, noteAction, warningAction,
            });
        }
        catch (TargetInvocationException ex)
        {
            Fail("StageGeometry.Build threw " + (ex.InnerException ?? ex));
            Report();
            return;
        }

        IList geos = geometry as IList;
        object top = geos != null && geos.Count == 1 ? geos[0] : null;
        if (top == null)
        {
            Fail("Stage In emitted " + (geos == null ? "no list" : geos.Count + " items")
                + " instead of one block");
            Report();
            return;
        }
        if (!IsValidGoo(top, gooType))
            Fail("Stage In block is not valid after carrying the bad mesh");
        object def = Prop(top, "InstanceDefinition");
        string name = def == null ? "" : (string)Prop(def, "DisplayName");
        IList objects = def == null ? null : Prop(def, "Objects") as IList;
        if (objects == null && def != null)
            objects = new List<object>(((IEnumerable)Prop(def, "Objects")).Cast<object>());
        object child = objects != null && objects.Count == 1 ? objects[0] : null;
        Mesh mesh = CastMesh(child);
        bool meshCarried = mesh != null && mesh.IsValid;
        Point3f[] got = mesh == null ? null : mesh.Vertices.ToPoint3fArray();
        bool floatsExact = got != null && got.Length == 4;
        for (int i = 0; floatsExact && i < 4; i++)
        {
            floatsExact = got[i].X == positions[i * 3]
                && got[i].Y == positions[i * 3 + 1]
                && got[i].Z == positions[i * 3 + 2];
        }
        bool warned = warnings.Count == 1
            && warnings[0].IndexOf("BadWall", StringComparison.Ordinal) >= 0
            && warnings[0].IndexOf("coincident", StringComparison.OrdinalIgnoreCase) >= 0;
        if (name != "BadWall" || objects == null || objects.Count != 1)
            Fail("Stage In carried " + (objects == null ? "no" : objects.Count.ToString())
                + " objects in block '" + name + "' instead of 1/\"BadWall\"");
        if (!meshCarried || !floatsExact)
            Fail("Stage In carrier mesh is not valid/raw floats differ: valid="
                + (mesh != null && mesh.IsValid) + " floatsExact=" + floatsExact);
        if (!warned || notes.Count != 0)
            Fail("Stage In warning mismatch: notes=" + notes.Count
                + " warnings=[" + string.Join(" | ", warnings.ToArray()) + "]");

        // Stage Out: feed the same carried block back and check the original
        // sections plus the geometry_invalid warning.
        Type instanceListType = typeof(List<>).MakeGenericType(instanceType);
        IList instanceList = (IList)Activator.CreateInstance(instanceListType);
        instanceList.Add(top);
        Type sectionListType = typeof(List<>).MakeGenericType(sectionType);
        object outSections = Activator.CreateInstance(sectionListType);
        object outAttributes = Activator.CreateInstance(
            typeof(List<>).MakeGenericType(typeof(Dictionary<string, object>)));
        object outDefinitions = Activator.CreateInstance(
            typeof(List<>).MakeGenericType(typeof(Dictionary<string, object>)));
        Type warningListType = typeof(List<>).MakeGenericType(warningType);
        object outWarnings = Activator.CreateInstance(warningListType);
        MethodInfo emit = instancesType.GetMethods(BindingFlags.Public | BindingFlags.Static)
            .FirstOrDefault(m => m.Name == "Emit" && m.GetParameters().Length == 9);
        if (emit == null)
        {
            Fail("Instances.Emit is missing");
            Report();
            return;
        }
        try
        {
            emit.Invoke(null, new object[]
            {
                instanceList, 1.0, outSections, outAttributes, outDefinitions,
                outWarnings, true, null, null,
            });
        }
        catch (TargetInvocationException ex)
        {
            Fail("Instances.Emit threw " + (ex.InnerException ?? ex));
            Report();
            return;
        }
        bool outWarned = false;
        foreach (object warning in (IEnumerable)outWarnings)
        {
            if ((string)warning.GetType().GetField("Code").GetValue(warning)
                == "geometry_invalid") outWarned = true;
        }
        float[] outPositions = null;
        uint[] outIndices = null;
        foreach (object section in (IEnumerable)outSections)
        {
            string sectionName = (string)section.GetType().GetField("Name").GetValue(section);
            if (sectionName == "idef.0.mesh.verts")
                outPositions = (float[])section.GetType().GetMethod("ToFloats")
                    .Invoke(section, null);
            else if (sectionName == "idef.0.mesh.face_indices")
                outIndices = (uint[])section.GetType().GetMethod("ToU32")
                    .Invoke(section, null);
        }
        bool exactRoundTrip = outPositions != null && outPositions.Length == positions.Length
            && outIndices != null && outIndices.Length == indices.Length;
        for (int i = 0; exactRoundTrip && i < positions.Length; i++)
            exactRoundTrip = outPositions[i] == positions[i];
        for (int i = 0; exactRoundTrip && i < indices.Length; i++)
            exactRoundTrip = outIndices[i] == indices[i];
        if (!outWarned || !exactRoundTrip)
            Fail("Stage Out round trip changed geometry or missed geometry_invalid: "
                + "warned=" + outWarned + " exact=" + exactRoundTrip);

        Report();
    }

    private static void Report()
    {
        if (_failures == 0)
            Console.WriteLine("PASS: bad geometry carried "
                + "(Stage In warning, valid block, exact Stage Out round trip "
                + "with geometry_invalid warning)");
        else
            Console.WriteLine("FAIL: " + _failures + " bad-geometry check(s)");
    }

    private static Assembly Stageloom()
    {
        Assembly assembly = AppDomain.CurrentDomain.GetAssemblies()
            .FirstOrDefault(a => a.GetName().Name == "Stageloom");
        if (assembly == null) Fail("Stageloom assembly is not loaded");
        return assembly;
    }

    private static Type FindType(string fullName)
    {
        foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies())
        {
            Type type = assembly.GetType(fullName, false);
            if (type != null) return type;
        }
        return Type.GetType(fullName, false);
    }

    private static bool IsValidGoo(object goo, Type gooType)
    {
        if (goo == null) return false;
        PropertyInfo property = goo.GetType().GetProperty("IsValid")
            ?? (gooType == null ? null : gooType.GetProperty("IsValid"));
        return property != null && (bool)property.GetValue(goo, null);
    }

    private static Mesh CastMesh(object modelObject)
    {
        if (modelObject == null) return null;
        foreach (MethodInfo method in modelObject.GetType().GetMethods(
                     BindingFlags.Public | BindingFlags.Instance))
        {
            if (method.Name != "CastTo" || !method.IsGenericMethodDefinition) continue;
            ParameterInfo[] parameters = method.GetParameters();
            if (parameters.Length != 1 || !parameters[0].ParameterType.IsByRef) continue;
            try
            {
                object[] args = new object[] { null };
                bool ok = (bool)method.MakeGenericMethod(typeof(Mesh))
                    .Invoke(modelObject, args);
                if (ok && args[0] is Mesh) return (Mesh)args[0];
            }
            catch (Exception)
            {
            }
        }
        return null;
    }

    private static object Section(Type sectionType, string method, string name, object values)
    {
        MethodInfo info = sectionType.GetMethods()
            .FirstOrDefault(m => m.Name == method
                && m.GetParameters().Length == 2
                && m.GetParameters()[1].ParameterType == values.GetType());
        if (info == null)
        {
            Fail("Section." + method + " for " + values.GetType().Name + " is missing");
            return null;
        }
        return info.Invoke(null, new object[] { name, values });
    }

    private static object MakeFrame(Type frameType, Type sectionType,
                                    Dictionary<string, object> header, List<object> sections)
    {
        Type listType = typeof(List<>).MakeGenericType(sectionType);
        object list = Activator.CreateInstance(listType);
        foreach (object section in sections) ((IList)list).Add(section);
        return frameType.GetMethod("FromSections").Invoke(null, new object[] { header, list });
    }

    private static object Prop(object target, string name)
    {
        if (target == null) return null;
        PropertyInfo property = target.GetType().GetProperty(name);
        return property == null ? null : property.GetValue(target, null);
    }

    private static void Fail(string message)
    {
        _failures++;
        Console.WriteLine("FAIL: " + message);
    }
}
