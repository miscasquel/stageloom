// Optional object-data nodes: carry Stageloom metadata across native
// Grasshopper operations that strip ModelObject attributes and rebuild native
// ModelObjects with metadata attached.

using System;
using System.Collections.Generic;
using Grasshopper.Kernel;
using Grasshopper.Kernel.Types;
using Grasshopper.Rhinoceros.Model;
using Stageloom.Core;

namespace Stageloom
{
    public class ReadAttributesComponent : MigratingComponentBase
    {
        public ReadAttributesComponent()
            : base("Read Attributes", "Read Attrs",
                   "Reads Stageloom object metadata and generic attribute names from native objects.",
                   "Stageloom", "Objects")
        {
        }

        public override Guid ComponentGuid
        {
            get { return new Guid("3c4d5e6f-7081-4b92-ae3f-2a3b4c5d6e01"); }
        }

        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("spreadsheet"); } }

        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Geometry", "G", "Native ModelObjects or geometry", GH_ParamAccess.list);
        }

        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddTextParameter("Metadata", "M", "Stageloom metadata attachment per object", GH_ParamAccess.list);
            p.AddTextParameter("Attributes", "A", "Generic attribute names carried by the inputs", GH_ParamAccess.list);
        }

        protected override void SolveInstance(IGH_DataAccess da)
        {
            var inputs = new List<IGH_Goo>();
            da.GetDataList("Geometry", inputs);
            var metadata = new List<string>();
            var names = new List<string>();
            var seenNames = new HashSet<string>(StringComparer.Ordinal);
            foreach (IGH_Goo goo in inputs)
            {
                metadata.Add(StageObjectCarrier.GetMetadata(goo));
                var geometry = AttributeValues.GeometryOf(goo);
                if (geometry == null) continue;
                foreach (string name in AttributeStore.Names(geometry))
                    if (seenNames.Add(name)) names.Add(name);
            }
            da.SetDataList("Metadata", metadata);
            da.SetDataList("Attributes", names);
        }
    }

    public class WriteAttributesComponent : MigratingComponentBase
    {
        public WriteAttributesComponent()
            : base("Write Attributes", "Write Attrs",
                   "Rebuilds native ModelObjects with Stageloom metadata reattached after native operations.",
                   "Stageloom", "Objects")
        {
        }

        public override Guid ComponentGuid
        {
            get { return new Guid("3c4d5e6f-7081-4b92-ae3f-2a3b4c5d6e02"); }
        }

        protected override System.Drawing.Bitmap Icon { get { return Icons.Get("mod_data_transfer"); } }

        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Geometry", "G", "Native ModelObjects or geometry to rebuild", GH_ParamAccess.list);
            p.AddTextParameter("Metadata", "M", "Metadata attachments from Read Attributes", GH_ParamAccess.list);
            p[1].Optional = true;
        }

        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddGenericParameter("Geometry", "G", "Native ModelObjects with metadata attached", GH_ParamAccess.list);
        }

        protected override void SolveInstance(IGH_DataAccess da)
        {
            var inputs = new List<IGH_Goo>();
            var metadata = new List<string>();
            da.GetDataList("Geometry", inputs);
            da.GetDataList("Metadata", metadata);
            if (metadata.Count > 0 && inputs.Count > 0 && metadata.Count != inputs.Count)
            {
                AddRuntimeMessage(GH_RuntimeMessageLevel.Warning,
                    "Geometry and Metadata counts differ; pairing by index where available");
            }
            var output = new List<IGH_Goo>();
            for (int index = 0; index < inputs.Count; index++)
            {
                IGH_Goo geometry = inputs[index];
                string json = index < metadata.Count ? metadata[index] : "";
                ModelObject model = StageObjectCarrier.Attach(geometry, json);
                output.Add(model != null ? (IGH_Goo)model : geometry);
            }
            da.SetDataList("Geometry", output);
        }
    }
}
