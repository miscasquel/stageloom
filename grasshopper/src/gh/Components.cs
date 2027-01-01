// The Stageloom stage components: Stage In and Stage Out, plus
// the point-cloud helper. The Param component lives in ParamComponent.cs.
//
// Stage In  reads the stage's latest slot and outputs the geometry Blender sent.
// Stage Out converts the graph's result back to sections and replies.
//
// Runtime messages only, never dialogs.

using System;
using System.Collections.Generic;
using System.Drawing;
using GH_IO.Serialization;
using Grasshopper.Kernel;
using Grasshopper.Kernel.Data;
using Grasshopper.Kernel.Types;
using Rhino;
using Rhino.Geometry;
using Grasshopper.Rhinoceros.Model.Params;
using Stageloom.Core;

namespace Stageloom
{
    // ------------------------------------------------------------------ Stage In

    public class StageInComponent : StageloomComponentBase
    {
        public StageInComponent()
            : base("Stage In", "Stage In",
                   "Receives geometry from Blender for one stage name.",
                   "Stageloom", "Stack")
        {
        }

        public override Guid ComponentGuid
        {
            get { return new Guid("a1f0c2d4-1b2e-4c3a-9d4f-5e6a7b8c9d01"); }
        }

        protected override Bitmap Icon
        {
            get { return Icons.Get("import"); }
        }

        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddTextParameter("Key", "K", "Stage name, copied from the Stageloom panel in Blender", GH_ParamAccess.item);
            p.AddBooleanParameter("Enabled", "On", "Report this stage to Blender", GH_ParamAccess.item);
            p[0].Optional = true;
            ((Grasshopper.Kernel.Parameters.Param_Boolean)p[1]).PersistentData.Append(new GH_Boolean(true));
        }

        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            // One list, every kind (plan user decision 2026-10-15): the mesh, the
            // SubD cage, curves and points all leave through `Geometry`, in that
            // order. A stage that returns a single mesh still feeds item-access
            // mesh components the way it always did, and mixed outputs no longer
            // require the user to pick the right typed output.
            p.AddParameter(new Param_ModelObject(), "Geometry", "G",
                "Everything Blender sent as native ModelObjects, in order: mesh, SubD cage, curves, point cloud, block instances",
                GH_ParamAccess.list);
            p.AddTextParameter("Request ID", "R", "The request this geometry answers", GH_ParamAccess.item);
            p.AddTextParameter("Status", "S", "Stage status", GH_ParamAccess.item);
            p.AddTextParameter("Message", "M", "Diagnostics from the stage", GH_ParamAccess.item);
            // Deprecated for one release: use Get Attribute instead. Removed
            // in 1.0.
            p.AddTextParameter("Attributes", "A",
                "Deprecated: attribute names carried with this geometry. Use Get Attribute instead.",
                GH_ParamAccess.list);
        }

        protected override void SolveInstance(IGH_DataAccess da)
        {
            string key = "";
            bool enabled = true;
            da.GetData("Key", ref key);
            da.GetData("Enabled", ref enabled);
            ReportLinkNotes();
            if (string.IsNullOrEmpty(key))
            {
                // Unconfigured components stay quiet: no key, nothing to do.
                // The registration side is still told, so a key that was typed
                // and then cleared does not outlive the edit.
                GhLink.Forget(this);
                Message = "No key";
                da.SetDataList("Geometry", new List<IGH_Goo>());
                da.SetData("Request ID", "");
                da.SetData("Status", "No key");
                da.SetData("Message", "Connect the stage name from the Stageloom panel in Blender");
                da.SetDataList("Attributes", new List<string>());
                return;
            }
            GhLink.PublishStageIn(this, key, enabled);
            string conflict = GhLink.StageConflict(key);
            if (!string.IsNullOrEmpty(conflict))
            {
                AddRuntimeMessage(GH_RuntimeMessageLevel.Error, conflict);
            }

            StageSlot slot = GhLink.Slot(this, key);
            // Read the solve's immutable input once: the frame, attributes, rid
            // and epoch belong together for this whole solve. An active
            // request batch pins them, so a newer request arriving mid-solve
            // updates the slot's accepted state without changing this result.
            SolveInput input = GhLink.ReadSolveInput(slot);
            HeldFrame held = input.Frame;
            string status = slot.InStatus;
            string message = slot.InMessage;
            string requestRid = held.Rid;
            var geometry = new List<IGH_Goo>();
            // A full request with zero sections is a real frame: Build returns
            // an empty list and the stage reports `ok`. Only the shared Empty
            // sentinel means no frame is held (unpublished or invalidated).
            if (GhLink.HasFrame(held))
            {
                // The frame header carries the instance-definition table
                // (protocol §5.2). A stage that rebuilt the frame from Sections
                // alone silently dropped every block (found live, 2026-10-16:
                // the owner's plane with an Instance-on-Elements modifier
                // crossed as mesh only).
                var frameHeader = new Dictionary<string, object>();
                if (held.Definitions.Count > 0)
                    frameHeader["definitions"] = held.Definitions;
                var frame = DecodedFrame.FromSections(frameHeader, held.Sections);
                double scale = GhLink.DocumentScale(OnPingDocument());
                string error;
                string buildStatus = "ok";
                string buildMessage = "";
                if (!StageBuildGuard.Try(delegate
                    {
                        geometry = StageGeometry.Build(frame, scale, held.Attributes,
                            delegate(string note)
                            {
                                AddRuntimeMessage(GH_RuntimeMessageLevel.Remark, note);
                            },
                            delegate(string warning)
                            {
                                AddRuntimeMessage(GH_RuntimeMessageLevel.Warning, warning);
                            }, new StageMetadataProvider(held.Objects, held.Collections, held.Materials, held.Sections, held.Definitions));
                    }, out error))
                {
                    // A malformed frame must not escape SolveInstance: Stage In
                    // has no response channel, so report a readable stage error
                    // and keep the component alive for the next frame.
                    buildStatus = "error";
                    buildMessage = error;
                    AddRuntimeMessage(GH_RuntimeMessageLevel.Error,
                        "Stage In: " + error);
                }
                // Commit only while this solve's input is still valid. A pinned
                // solve survives a newer accepted request (it answers its own
                // rid); a refused ref cancels it, and a user-driven read loses
                // when the accepted frame/epoch moves.
                bool current = GhLink.IsSolveInputCurrent(slot, input);
                if (current)
                {
                    GhLink.SetInStatus(slot, held, input.StatusEpoch,
                        buildStatus, buildMessage);
                    current = GhLink.IsSolveInputCurrent(slot, input);
                }
                if (current)
                {
                    // The import succeeded. Do not inherit Stage Out's verdict:
                    // the shared status made a Stage Out failure look like a
                    // Stage In failure. For a pinned solve whose accepted slot
                    // has moved on, SetInStatus drops the late write above but
                    // this solve's output still names its own request.
                    status = buildStatus;
                    message = buildMessage;
                }
                else
                {
                    geometry.Clear();
                    HeldFrame latest = GhLink.ReadSolveInput(slot).Frame;
                    requestRid = "";
                    status = slot.InStatus;
                    message = slot.InMessage;
                    if (!GhLink.HasFrame(latest)
                        && status != "error" && status != "unknown_ref")
                    {
                        status = GhLink.Connected ? "waiting" : "disconnected";
                        message = "";
                    }
                }
            }
            else
            {
                // No frame. A protocol error can still name this stage, so keep
                // its verdict instead of reporting `waiting` over an error
                // message; otherwise report the link state. With no held
                // geometry there is no request to label the output with.
                if (slot.InStatus == "error" || slot.InStatus == "unknown_ref")
                {
                    status = slot.InStatus;
                    message = slot.InMessage;
                }
                else
                {
                    status = GhLink.Connected ? "waiting" : "disconnected";
                    message = "";
                }
                requestRid = held.Rid;
            }
            da.SetDataList("Geometry", geometry);
            da.SetData("Request ID", requestRid);
            da.SetData("Status", status);
            da.SetData("Message", message);
            da.SetDataList("Attributes", StageGeometry.AttributeNames(held.Attributes));
            Message = GhLink.Connected ? status : "disconnected";
            // Blocks on the output at a glance: an instance row that never made
            // it into Geometry is otherwise invisible (the live "no instances"
            // report, 2026-10-16).
            int blocks = 0;
            foreach (IGH_Goo goo in geometry)
            {
                if (goo is GH_InstanceReference) { blocks++; continue; }
                var modelGoo = goo as Grasshopper.Rhinoceros.Model.ModelObject;
                GH_InstanceReference reference;
                if (modelGoo != null
                    && modelGoo.CastTo<GH_InstanceReference>(out reference)
                    && reference != null)
                    blocks++;
            }
            if (blocks > 0)
                Message = Message + " · " + blocks + (blocks == 1 ? " block" : " blocks");
            if (!string.IsNullOrEmpty(conflict)) Message = conflict;
            GhLink.Publish(OnPingDocument());
        }
    }

    // ----------------------------------------------------------------- Stage Out

    public class StageOutComponent : StageloomComponentBase
    {
        public StageOutComponent()
            : base("Stage Out", "Stage Out",
                   "Sends the graph's result back to Blender for one stage name.",
                   "Stageloom", "Stack")
        {
        }

        public override Guid ComponentGuid
        {
            get { return new Guid("b2e1d3c5-2c3f-4d4b-8e5a-6f7b8c9d0e12"); }
        }

        protected override Bitmap Icon
        {
            get { return Icons.Get("export"); }
        }

        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddTextParameter("Key", "K", "Stage name, copied from the Stageloom panel in Blender", GH_ParamAccess.item);
            // One generic input: mesh, curves, points, SubD, or Brep. A Brep (or
            // surface) is meshed on the way out, with a warning.
            p.AddGenericParameter("Geometry", "G", "The graph's result: mesh, point cloud, curve, SubD, or Brep", GH_ParamAccess.list);
            p.AddBooleanParameter("Enabled", "On", "Send results to Blender", GH_ParamAccess.item);
            p[0].Optional = true;
            p[1].Optional = true;
            ((Grasshopper.Kernel.Parameters.Param_Boolean)p[2]).PersistentData.Append(new GH_Boolean(true));
        }

        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddBooleanParameter("Sent", "S", "A response was queued for Blender", GH_ParamAccess.item);
            p.AddTextParameter("Output hash", "H", "Hash of the sections that were sent", GH_ParamAccess.item);
            p.AddTextParameter("Status", "T", "Stage status", GH_ParamAccess.item);
        }

        /// <summary>The response's optional `geom` object (protocol §4.4), or
        /// null when the frame has no base or definition mesh/SubD group. A
        /// test seam: the console suite has no RhinoCore, so it cannot build a
        /// real Mesh, but this is the exact object the ok response adds.</summary>
        internal static Dictionary<string, object> TopologyHeader(IList<Section> sections)
        {
            string topology = FrameCodec.TopologyHash(sections);
            if (string.IsNullOrEmpty(topology)) return null;
            var geom = new Dictionary<string, object>();
            geom["topology"] = topology;
            return geom;
        }

        /// <summary>Invalid geometry carried through the bridge gets a visible
        /// component warning; lossy-conversion notes stay remarks.</summary>
        internal static GH_RuntimeMessageLevel RuntimeLevelFor(WireWarning warning)
        {
            return warning != null && warning.Code == WarningCodes.GeometryInvalid
                ? GH_RuntimeMessageLevel.Warning
                : GH_RuntimeMessageLevel.Remark;
        }

        private static void TransformBaseGeometry(
            List<Mesh> meshes, List<Curve> curves, Conversion.PointBatch points,
            List<SubD> subds, List<Brep> breps, Transform inverse)
        {
            for (int i = 0; i < meshes.Count; i++)
            {
                if (meshes[i] == null) continue;
                Mesh copy = meshes[i].DuplicateMesh();
                copy.Transform(inverse);
                meshes[i] = copy;
            }
            for (int i = 0; i < curves.Count; i++)
            {
                if (curves[i] == null) continue;
                Curve copy = curves[i].DuplicateCurve();
                copy.Transform(inverse);
                curves[i] = copy;
            }
            if (points != null) points.Transform(inverse);
            for (int i = 0; i < subds.Count; i++)
            {
                if (subds[i] == null) continue;
                SubD copy = subds[i].Duplicate() as SubD;
                if (copy == null) continue;
                copy.Transform(inverse);
                subds[i] = copy;
            }
            for (int i = 0; i < breps.Count; i++)
            {
                if (breps[i] == null) continue;
                Brep copy = breps[i].DuplicateBrep();
                copy.Transform(inverse);
                breps[i] = copy;
            }
        }

        protected override void SolveInstance(IGH_DataAccess da)
        {
            string key = "";
            bool enabled = true;
            var goos = new List<IGH_Goo>();
            da.GetData("Key", ref key);
            da.GetData("Enabled", ref enabled);
            da.GetDataList("Geometry", goos);
            ReportLinkNotes();
            if (string.IsNullOrEmpty(key))
            {
                GhLink.Forget(this);
                Message = "No key";
                da.SetData("Sent", false);
                da.SetData("Output hash", "");
                da.SetData("Status", "No key");
                return;
            }
            GhLink.PublishStageOut(this, key, enabled);
            string conflict = GhLink.StageConflict(key);
            if (!string.IsNullOrEmpty(conflict))
            {
                AddRuntimeMessage(GH_RuntimeMessageLevel.Error, conflict);
            }

            StageSlot slot = GhLink.Slot(this, key);
            // Read once: a request arriving mid-solve may replace the slot's
            // accepted state, but this solve answers the rid and writes status
            // only while its own immutable input snapshot is still current.
            SolveInput input = GhLink.ReadSolveInput(slot);
            bool sent = false;
            string outHash = "";
            string status = slot.OutStatus;
            string answerRid = GhLink.AnswerRid(slot);

            // A request solve expires only the requested stages, but a source
            // shared with another Stage Out can still run this component
            // through its branch. Do not convert, answer, or write this
            // solve's status onto another stage's slot.
            if (!GhLink.ShouldAnswer(key))
            {
                da.SetData("Sent", false);
                da.SetData("Output hash", "");
                da.SetData("Status", status);
                Message = !string.IsNullOrEmpty(conflict)
                    ? conflict
                    : (GhLink.Connected ? status : "disconnected");
                GhLink.Publish(OnPingDocument());
                return;
            }

            if (enabled && GhLink.Connected && !slot.GeometryInvalid
                && !string.IsNullOrEmpty(answerRid))
            {
                try
                {
                    var meshes = new List<Mesh>();
                    var curves = new List<Curve>();
                    var points = new Conversion.PointBatch();
                    var subds = new List<SubD>();
                    var breps = new List<Brep>();
                    var ignored = new List<string>();
                    var sources = new List<GeometryBase>();
                    var instances = new List<GH_InstanceReference>();
                    GooDispatch.Collect(goos, meshes, curves, points, subds, breps, ignored, sources, instances);
                    foreach (string typeName in ignored)
                        AddRuntimeMessage(GH_RuntimeMessageLevel.Remark,
                            "Ignored unsupported geometry: " + typeName);

                    var warnings = new List<WireWarning>();
                    Dictionary<string, object> counts;
                    // Capture the owning document's units once, on the UI
                    // thread, and use the same scale for every section and
                    // instance row this solve emits.
                    double scale = GhLink.DocumentScale(OnPingDocument());
                    // Stage In places native ModelObjects in the document's
                    // world coordinates using the request's base-object
                    // transform. Map top-level graph geometry and instance
                    // rows back to the stack object's local coordinates so the
                    // response keeps protocol §4.3's stack-local space and
                    // Blender applies it without a double transform.
                    HeldFrame heldOut = input.Frame;
                    Transform responseInverse = Transform.Identity;
                    bool invertResponse = false;
                    Transform rootTransform;
                    if (heldOut != null
                        && StageObjectCarrier.TryBaseTransform(
                            heldOut.Objects, scale, out rootTransform)
                        && !StageObjectCarrier.IsIdentityTransform(rootTransform)
                        && Conversion.TryInvertAffine(rootTransform, out responseInverse))
                        invertResponse = true;
                    if (invertResponse)
                        TransformBaseGeometry(
                            meshes, curves, points, subds, breps, responseInverse);
                    List<Section> sections = Conversion.SectionsFromGeometry(
                        meshes, curves, points, subds, breps, scale,
                        warnings, out counts);

                    // Attributes ride on the source geometry's UserDictionary;
                    // harvest them after the geometry so the sections carry both.
                    var attributes = new List<Dictionary<string, object>>();
                    foreach (GeometryBase source in sources)
                    {
                        string group = AttributeStore.GroupOf(source);
                        if (group != null)
                            AttributeStore.Collect(source, group, sections, attributes);
                    }

                    // Blocks: one definition table entry per unique definition the
                    // instance references name, plus the inst.* row pair (§5.2).
                    // Emit also adds the definitions/instances counts.
                    var definitions = new List<Dictionary<string, object>>();
                    GH_Document owner = OnPingDocument();
                    Instances.Emit(instances, scale, sections, attributes,
                                   definitions, warnings,
                                   GhLink.PeerSupports(GhLink.Blocks2Capability), counts,
                                   owner == null ? null : owner.RhinoDocument,
                                   invertResponse ? (Transform?)responseInverse : null);
                    // Present even with no blocks: a reader should not have to
                    // branch on section names to tell a plain response from an
                    // instanced one.
                    if (!counts.ContainsKey("definitions")) counts["definitions"] = 0L;
                    if (!counts.ContainsKey("instances")) counts["instances"] = 0L;

                    var warningList = new List<object>();
                    foreach (WireWarning warning in warnings)
                    {
                        var entry = new Dictionary<string, object>();
                        entry["code"] = warning.Code;
                        entry["message"] = warning.Message;
                        warningList.Add(entry);
                    }

                    List<Dictionary<string, object>> objectTable;
                    List<Dictionary<string, object>> collectionTable;
                    List<Dictionary<string, object>> materialTable;
                    StageObjectCarrier.CollectTables(goos,
                        out objectTable, out collectionTable, out materialTable);
                    List<Dictionary<string, object>> materialIndices =
                        new List<Dictionary<string, object>>();
                    bool useObjects = objectTable.Count > 0;
                    if (useObjects)
                    {
                        if (!GhLink.PeerSupports(GhLink.Objects1Capability))
                        {
                            warnings.Add(new WireWarning("objects_unsupported",
                                "Blender peer does not advertise objects/1; object, collection and material metadata was not sent"));
                            objectTable.Clear();
                            collectionTable.Clear();
                            materialTable.Clear();
                            useObjects = false;
                        }
                        else
                        {
                            if (heldOut != null && heldOut.MaterialIndices.Count > 0)
                            {
                                materialIndices = heldOut.MaterialIndices;
                                foreach (Section section in heldOut.Sections)
                                {
                                    if (StageObjectCarrier.IsMaterialIndexSection(section.Name))
                                        sections.Add(section);
                                }
                            }
                        }
                    }
                    var objectTableJson = objectTable.Count > 0
                        ? Json.WriteCanonical(objectTable) : null;
                    var collectionTableJson = collectionTable.Count > 0
                        ? Json.WriteCanonical(collectionTable) : null;
                    var materialTableJson = materialTable.Count > 0
                        ? Json.WriteCanonical(materialTable) : null;
                    var materialIndicesJson = materialIndices.Count > 0
                        ? Json.WriteCanonical(materialIndices) : null;
                    outHash = FrameCodec.OutputHash(
                        sections,
                        attributes.Count > 0 ? Json.WriteCanonical(attributes) : null,
                        definitions.Count > 0 ? Json.WriteCanonical(definitions) : null,
                        objectTableJson, collectionTableJson, materialTableJson,
                        materialIndicesJson);
                    // Additive topology token for Blender's in-place fast path
                    // (protocol §4.4). It is a property of the base mesh/SubD
                    // group only; definitions keep the verified apply path.
                    Dictionary<string, object> topologyHeader = TopologyHeader(sections);
                    // A request-driven stage always answers: Blender is waiting
                    // for this rid. A user-driven solve whose answer is
                    // byte-identical to the last send is quiet. A cancelled or
                    // superseded user solve does not answer.
                    if (GhLink.IsSolveInputCurrent(slot, input))
                    {
                        if (slot.ShouldSend(answerRid, outHash,
                                GhLink.IsRequestDriven(key)))
                        {
                            var header = new Dictionary<string, object>();
                            header["type"] = "response";
                            header["stage"] = key;
                            header["rid"] = answerRid;
                            header["out_hash"] = outHash;
                            header["status"] = "ok";
                            header["warnings"] = warningList;
                            header["counts"] = counts;
                            if (topologyHeader != null)
                                header["geom"] = topologyHeader;
                            if (attributes.Count > 0)
                                header["attributes"] = attributes;
                            if (definitions.Count > 0)
                                header["definitions"] = definitions;
                            if (useObjects)
                            {
                                header["objects"] = objectTable;
                                header["collections"] = collectionTable;
                                header["materials"] = materialTable;
                                if (materialIndices.Count > 0)
                                    header["material_indices"] = materialIndices;
                            }
                            GhLink.Enqueue(FrameCodec.Encode(header, sections));
                            slot.MarkSent(answerRid, outHash);
                            sent = true;
                        }
                        status = "ok";
                        // A late status from a superseded solve must not clear
                        // the newer request's waiting state.
                        GhLink.SetOutStatusIfCurrent(slot, input, "ok", "");
                        foreach (WireWarning warning in warnings)
                            AddRuntimeMessage(RuntimeLevelFor(warning), warning.Message);
                    }
                    else
                    {
                        status = slot.OutStatus;
                    }
                }
                catch (Exception ex)
                {
                    status = "error";
                    // Answer the request instead of letting Blender sit out the
                    // full timeout: the protocol has an error response for
                    // exactly this (4.4), and the Blender side turns it into the
                    // stage's `error` state and keeps the last good output.
                    // Only when nothing was sent — an exception after the ok
                    // frame went out must not answer the same request twice.
                    if (!sent && GhLink.IsSolveInputCurrent(slot, input))
                    {
                        var error = new Dictionary<string, object>();
                        error["code"] = "gh_solve_failed";
                        error["message"] = ex.Message;
                        var errorCounts = new Dictionary<string, object>();
                        errorCounts["meshes"] = 0;
                        errorCounts["subd"] = 0;
                        errorCounts["curves"] = 0;
                        errorCounts["points"] = 0;
                        errorCounts["approximated_curves"] = 0;
                        errorCounts["definitions"] = 0;
                        errorCounts["instances"] = 0;
                        var errorHeader = new Dictionary<string, object>();
                        errorHeader["type"] = "response";
                        errorHeader["stage"] = key;
                        errorHeader["rid"] = answerRid;
                        errorHeader["out_hash"] = "";
                        errorHeader["status"] = "error";
                        errorHeader["error"] = error;
                        errorHeader["warnings"] = new List<object>();
                        errorHeader["counts"] = errorCounts;
                        GhLink.SetOutStatusIfCurrent(slot, input, "error", ex.Message);
                        // The error answer supersedes the last good one: the
                        // next user solve must be free to send the recovered
                        // output even when it matches the old hash.
                        slot.MarkSent("", "");
                        GhLink.Enqueue(FrameCodec.Encode(errorHeader, null));
                    }
                    AddRuntimeMessage(GH_RuntimeMessageLevel.Error, "Stage Out: " + ex.Message);
                }
            }
            else if (enabled && GhLink.Connected && !slot.GeometryInvalid)
            {
                // A user-driven solve with no request to answer yet. Stay idle
                // instead of sending an unsolicited empty ok frame or looking
                // like a stalled request to RetryStaleSolves.
                status = "idle";
                GhLink.SetOutStatusIfCurrent(slot, input, "idle", "");
            }
            da.SetData("Sent", sent);
            da.SetData("Output hash", outHash);
            da.SetData("Status", status);
            Message = !string.IsNullOrEmpty(conflict)
                ? conflict
                : (GhLink.Connected ? status : "disconnected");
            GhLink.Publish(OnPingDocument());
        }
    }

    // ------------------------------------------------------------ point cloud

    /// <summary>Explodes a point cloud into individual points. Stage In hands
    /// points over as one point cloud (the kind that can carry colours and
    /// attributes); this is how they become a point list again, which is what
    /// most per-point work wants.</summary>
    public class PointCloudPointsComponent : MigratingComponentBase
    {
        public PointCloudPointsComponent()
            : base("Point Cloud Points", "Cloud Pts",
                   "Explodes a point cloud into its points.",
                   "Stageloom", "Util")
        {
        }

        public override Guid ComponentGuid
        {
            get { return new Guid("d4a3b2c1-5e6f-4a7b-8c9d-0e1f2a3b4c56"); }
        }

        protected override System.Drawing.Bitmap Icon
        {
            get { return Icons.Get("pointcloud_data"); }
        }

        protected override void RegisterInputParams(GH_InputParamManager p)
        {
            p.AddGenericParameter("Geometry", "G", "A point cloud (or a single point)", GH_ParamAccess.item);
        }

        protected override void RegisterOutputParams(GH_OutputParamManager p)
        {
            p.AddPointParameter("Points", "P", "The cloud's points", GH_ParamAccess.list);
        }

        protected override void SolveInstance(IGH_DataAccess da)
        {
            IGH_Goo goo = null;
            da.GetData("Geometry", ref goo);
            var points = new List<GH_Point>();
            if (goo != null)
            {
                GH_PointCloud cloud = goo as GH_PointCloud;
                if (cloud != null && cloud.Value != null)
                {
                    foreach (Point3d point in cloud.Value.GetPoints())
                        points.Add(new GH_Point(point));
                }
                else
                {
                    Point3d point;
                    if (goo.CastTo<Point3d>(out point))
                        points.Add(new GH_Point(point));
                }
            }
            da.SetDataList("Points", points);
        }
    }
}
