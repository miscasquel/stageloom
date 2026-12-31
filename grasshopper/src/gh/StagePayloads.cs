// Geometry payloads collected once during Stage In so object records point at
// the exact geometry/instances already on screen.

using System.Collections.Generic;
using Grasshopper.Kernel.Types;

namespace Stageloom
{
    /// <summary>Geometry payloads collected once during Stage In so object
    /// records point at the exact geometry/instances already on screen.</summary>
    public sealed class StagePayloads
    {
        public readonly List<IGH_Goo> BaseGeometry = new List<IGH_Goo>();
        public readonly Dictionary<long, Dictionary<int, List<IGH_Goo>>> DefinitionGeometry =
            new Dictionary<long, Dictionary<int, List<IGH_Goo>>>();
        public readonly Dictionary<int, GH_InstanceReference> TopLevelInstances =
            new Dictionary<int, GH_InstanceReference>();

        public void AddPart(long definition, int part, IGH_Goo goo)
        {
            if (goo == null) return;
            Dictionary<int, List<IGH_Goo>> byPart;
            if (!DefinitionGeometry.TryGetValue(definition, out byPart))
            {
                byPart = new Dictionary<int, List<IGH_Goo>>();
                DefinitionGeometry[definition] = byPart;
            }
            List<IGH_Goo> list;
            if (!byPart.TryGetValue(part, out list))
            {
                list = new List<IGH_Goo>();
                byPart[part] = list;
            }
            list.Add(goo);
        }

        public List<IGH_Goo> Part(long definition, int part)
        {
            Dictionary<int, List<IGH_Goo>> byPart;
            if (!DefinitionGeometry.TryGetValue(definition, out byPart)) return null;
            List<IGH_Goo> list;
            return byPart.TryGetValue(part, out list) ? list : null;
        }
    }

}
