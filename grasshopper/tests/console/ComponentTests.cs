// Layer C, component half: Stage In writes its own status half and Stage Out
// gates a solve that has no request.
//
//     StageloomComponentTests.exe
//
// The real StageInComponent/StageOutComponent SolveInstance paths run with a
// scripted IGH_DataAccess and a fake WebSocket server, so the test sees the
// same slot bookkeeping the live components use. No Rhino document is needed;
// the success case builds an empty frame (the converters tolerate a frame with
// no known geometry group) and the failure case is a malformed mesh frame.
//
// Exit code 0 all pass, 1 any failure.

using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.Reflection;
using System.Runtime.Serialization;
using System.Threading;
using Grasshopper.Kernel;
using Grasshopper.Kernel.Data;
using Grasshopper.Kernel.Parameters;
using Grasshopper.Kernel.Types;
using Grasshopper.Rhinoceros.Model;
using Grasshopper.Rhinoceros.Model.Params;
using GH_IO.Serialization;
using Stageloom.Core;
using Rhino.Geometry;

namespace Stageloom.Tests.Console
{
    public static class ComponentTests
    {
        private static int _failures;

        public static int Main(string[] args)
        {
            // Keep the suite out of the user's persisted endpoint. This must
            // happen before the first GhLink access, which resolves settings.
            EndpointSettings.DatabaseName = "StageloomComponentTests";

            System.Console.WriteLine("stage component status");
            var server = new FakeServer();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");

                var stageIn = new StageInHarness();
                var stageOut = new StageOutHarness();
                GhLink.Register(stageIn);
                GhLink.Register(stageOut);

                RunStageInSuccess(server, stageIn);
                RunStageInFailure(server, stageIn);
                RunStageInProtocolError(stageIn);
                RunStageInMigration(stageIn);
                RunStageInLateWrite(server);
                RunRefusedRefInvalidation(server, stageIn, stageOut);
                RunStageOutNoRequest(server, stageOut);
                RunStageOutDependentAnswer(server, stageOut);
                RunSolveSnapshotComponents(server, stageIn, stageOut);
                RunStageOutTopologyToken(server, stageOut);
                RunWarningLevels();
                RunEmptyFrame(server, stageIn);
                RunOneWayTests(server);
                RunRemovedKeyTests(server);
                RunUnitTransforms();
                RunBaseTransformTests();
                RunParamVisibilityTests();
                RunLifecycleTests(server, stageIn, stageOut);
                RunDocumentIsolationTests();
                RunConnectionComponent();
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL stage component status: " + ex);
            }
            finally
            {
                GhLink.Stop();
                server.Dispose();
            }

            RunParamNonFiniteTests();
            RunEffectiveCapabilityTests();
            RunAttributeColourTests();
            RunComponentMigrationTests();
            RunObjectCarrierTests();
            RunUnifiedAttributeTests();

            System.Console.WriteLine();
            if (_failures == 0)
            {
                System.Console.WriteLine("RESULT: stage component status PASS");
                return 0;
            }
            System.Console.WriteLine("RESULT: stage component status FAIL (" + _failures + ")");
            return 1;
        }

        private static void RunObjectCarrierTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("objects/1 carrier");
            var record = new Dictionary<string, object>();
            record["ids"] = new Dictionary<string, object> { { "blender", "OBJECT:Chair" } };
            record["name"] = "Chair";
            record["collections"] = new List<object> { (long)1 };
            record["primary_path"] = new List<object> { "Furniture", "Chairs" };
            record["kind"] = "geometry";
            record["geometry"] = "base";
            record["slots"] = new List<object> { (long)0 };
            var collections = new List<Dictionary<string, object>>
            {
                new Dictionary<string, object>
                {
                    { "ids", new Dictionary<string, object> { { "blender", "COLLECTION:Furniture" } } },
                    { "name", "Furniture" }, { "parents", new List<object>() },
                    { "children", new List<object> { (long)1 } },
                    { "objects", new List<object>() },
                },
                new Dictionary<string, object>
                {
                    { "ids", new Dictionary<string, object> { { "blender", "COLLECTION:Chairs" } } },
                    { "name", "Chairs" }, { "parents", new List<object> { (long)0 } },
                    { "children", new List<object>() }, { "objects", new List<object> { (long)0 } },
                },
            };
            var materials = new List<Dictionary<string, object>>
            {
                new Dictionary<string, object>
                {
                    { "ids", new Dictionary<string, object> { { "blender", "MATERIAL:Wood" } } },
                    { "name", "Wood" },
                    { "viewport_color", new List<object> { 0.6, 0.4, 0.2, 1.0 } },
                },
            };
            string json = StageObjectCarrier.CreateAttachment(record, collections, materials);
            StageAttachment attachment = StageObjectCarrier.ParseAttachment(json);
            Check("attachment round-trips object identity",
                attachment != null && Json.GetString(attachment.Record, "name") == "Chair"
                && attachment.Collections.Count == 2 && attachment.Materials.Count == 1, "");
            Check("attachment primary path is preserved",
                string.Join("/", StageObjectCarrier.PrimaryPath(
                    attachment.Record, attachment.Collections).ToArray()) == "Furniture/Chairs", "");
            Check("attachment parser rejects malformed text",
                StageObjectCarrier.ParseAttachment("not-json") == null, "");
            Check("readable path lists the primary collection path",
                StageObjectCarrier.PathText(attachment.Record, attachment.Collections)
                    == "Furniture::Chairs", "");

            var multiRecord = new Dictionary<string, object>(record);
            multiRecord["collections"] = new List<object> { (long)1, (long)2 };
            multiRecord["primary_path"] = new List<object> { "Estat Actual", "Walls" };
            var multiCollections = new List<Dictionary<string, object>>
            {
                new Dictionary<string, object>
                {
                    { "ids", new Dictionary<string, object> { { "blender", "COLLECTION:Estat Actual" } } },
                    { "name", "Estat Actual" }, { "parents", new List<object>() },
                    { "children", new List<object> { (long)1, (long)2 } },
                    { "objects", new List<object>() },
                },
                new Dictionary<string, object>
                {
                    { "ids", new Dictionary<string, object> { { "blender", "COLLECTION:Walls" } } },
                    { "name", "Walls" }, { "parents", new List<object> { (long)0 } },
                    { "children", new List<object>() }, { "objects", new List<object> { (long)0 } },
                },
                new Dictionary<string, object>
                {
                    { "ids", new Dictionary<string, object> { { "blender", "COLLECTION:Enderrocs" } } },
                    { "name", "Enderrocs" }, { "parents", new List<object> { (long)0 } },
                    { "children", new List<object>() }, { "objects", new List<object> { (long)0 } },
                },
            };
            Check("readable path joins every collection path with semicolons",
                StageObjectCarrier.PathText(multiRecord, multiCollections)
                    == "Estat Actual::Walls;Estat Actual::Enderrocs", "");

            var stageIn = new StageInComponent();
            Check("Stage In Geometry is a native ModelObject output parameter",
                stageIn.Params.Output.Count == 5
                && stageIn.Params.Output[0] is Param_ModelObject
                && stageIn.Params.Output[0].Name == "Geometry",
                stageIn.Params.Output[0].GetType().FullName);

            // A minimal attachment without a name or path can be exercised in
            // this process without RhinoCore: only ModelContentName needs the
            // native name-path separator. Geometry stays the same GH_Mesh.
            var minimalRecord = new Dictionary<string, object>();
            minimalRecord["ids"] = new Dictionary<string, object> { { "blender", "OBJECT:Chair" } };
            minimalRecord["name"] = "";
            minimalRecord["kind"] = "geometry";
            minimalRecord["geometry"] = "base";
            minimalRecord["collections"] = new List<object>();
            minimalRecord["primary_path"] = new List<object>();
            minimalRecord["slots"] = new List<object>();
            string minimalJson = StageObjectCarrier.CreateAttachment(
                minimalRecord, new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>());
            GH_Mesh mesh = (GH_Mesh)FormatterServices.GetUninitializedObject(typeof(GH_Mesh));
            IGH_Goo wrapped = StageObjectCarrier.EnsureModel(mesh, minimalJson);
            ModelObject model = wrapped as ModelObject;
            Check("objects/1 carrier: EnsureModel wraps geometry as a native ModelObject",
                model != null, wrapped == null ? "null" : wrapped.GetType().FullName);
            Check("ModelObject carries namespaced readable custom data and payload",
                model != null
                && HasUserText(model, "stageloom.metadata", minimalJson)
                && HasUserText(model, "stageloom.version", "1")
                && HasUserText(model, "stageloom.kind", "geometry")
                && HasUserText(model, "stageloom.id.blender", "OBJECT:Chair"),
                model == null || model.UserText == null ? "no user text" : UserTextText(model));
            Check("ModelObject keeps its native geometry",
                model != null && object.ReferenceEquals(ModelGeometry(model), mesh), "");
            Check("EnsureModel leaves an already native ModelObject alone",
                model != null && object.ReferenceEquals(
                    StageObjectCarrier.EnsureModel(model, ""), model), "");

            List<Dictionary<string, object>> objectTable, collectionTable, materialTable;
            StageObjectCarrier.CollectTables(new IGH_Goo[]
            {
                model, StageObjectCarrier.Attach(mesh, minimalJson),
            }, out objectTable, out collectionTable, out materialTable);
            Check("duplicate wrapped geometry collapses to one object record",
                objectTable.Count == 1, "objects=" + objectTable.Count);

            var nestedObjects = new List<Dictionary<string, object>>
            {
                new Dictionary<string, object> { { "ids", new Dictionary<string, object> { { "blender", "OBJECT:Base" } } },
                    { "name", "Base" }, { "kind", "geometry" }, { "geometry", "base" },
                    { "collections", new List<object>() }, { "primary_path", new List<object>() }, { "slots", new List<object>() } },
                new Dictionary<string, object> { { "ids", new Dictionary<string, object> { { "blender", "OBJECT:Nested" } } },
                    { "name", "Nested" }, { "kind", "geometry" }, { "geometry", new Dictionary<string, object> { { "definition", 0L } } },
                    { "collections", new List<object>() }, { "primary_path", new List<object>() }, { "slots", new List<object>() } },
            };
            var provider = new StageMetadataProvider(nestedObjects,
                new List<Dictionary<string, object>>(), new List<Dictionary<string, object>>(),
                new List<Section> { Section.U32("idef.0.inst.object", new uint[] { 1 }) });
            Check("nested placement rows map to their object attachment",
                !string.IsNullOrEmpty(provider.DefinitionPlacementAttachment(0, 0)), "");
            StageAttachment definitionAttachment = StageObjectCarrier.ParseAttachment(
                provider.DefinitionAttachment(0, 0, 0));
            Check("definition geometry rows map to their member attachment",
                definitionAttachment != null
                && Json.GetString(definitionAttachment.Record, "name") == "Nested", "");
            StageAttachment normalizedAttachment = StageObjectCarrier.ParseAttachment(
                provider.DefinitionAttachment(0, -1, 0));
            Check("single-part definition part key normalizes to part zero",
                normalizedAttachment != null
                && Json.GetString(normalizedAttachment.Record, "name") == "Nested", "");
            var definitionRowProvider = new StageMetadataProvider(
                new List<Dictionary<string, object>>
                {
                    new Dictionary<string, object>
                    {
                        { "ids", new Dictionary<string, object> { { "blender", "OBJECT:Source" } } },
                        { "name", "Source" }, { "kind", "geometry" },
                        { "geometry", new Dictionary<string, object> { { "definition", 0L } } },
                        { "collections", new List<object>() },
                        { "primary_path", new List<object>() },
                        { "slots", new List<object>() },
                    },
                },
                new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>(),
                new List<Section>
                {
                    Section.U32("inst.ref_def", new uint[] { 0 }),
                    Section.U32("inst.object", new uint[] { 0 }),
                },
                new List<object> { new Dictionary<string, object> { { "name", "Source" } } });
            StageAttachment memberAttachment = StageObjectCarrier.ParseAttachment(
                definitionRowProvider.DefinitionAttachment(0, 0, 0));
            StageAttachment rowAttachment = StageObjectCarrier.ParseAttachment(
                definitionRowProvider.PlacementAttachment(0));
            Check("single-part definition member and its row share the authored record",
                memberAttachment != null && rowAttachment != null
                && Json.GetString(memberAttachment.Record, "name") == "Source"
                && Json.GetString(rowAttachment.Record, "name") == "Source", "");

            // Bare collection placements carry NO_OBJECT (0xFFFFFFFF) in the
            // wire protocol. Stage In still wraps them in native ModelObjects
            // with a placement-only attachment carrying readable custom data.
            var collectionProvider = new StageMetadataProvider(
                new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>(),
                new List<Section>
                {
                    Section.U32("inst.ref_def", new uint[] { 0 }),
                    Section.U32("inst.object", new uint[] { 0xFFFFFFFFu }),
                },
                new List<object>
                {
                    new Dictionary<string, object> { { "name", "ChairDef" } },
                });
            string placementJson = collectionProvider.PlacementAttachment(0);
            StageAttachment placement = StageObjectCarrier.ParseAttachment(placementJson);
            Check("bare collection placement gets a placement-only attachment",
                placement != null && placement.PlacementOnly
                && Json.GetString(placement.Record, "kind") == "instance"
                && Json.GetString(placement.Record, "name") == "ChairDef",
                placementJson);
            // Name assignment needs RhinoCore's ModelContentName separator;
            // exercise the attachment wrapper itself without native names here.
            var unnamedPlacementProvider = new StageMetadataProvider(
                new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>(),
                new List<Section>
                {
                    Section.U32("inst.ref_def", new uint[] { 0 }),
                    Section.U32("inst.object", new uint[] { 0xFFFFFFFFu }),
                },
                new List<object>
                {
                    new Dictionary<string, object> { { "name", "" } },
                });
            string unnamedPlacementJson = unnamedPlacementProvider.PlacementAttachment(0);
            IGH_Goo placementModel = StageObjectCarrier.EnsureModel(mesh, unnamedPlacementJson);
            Check("bare collection placement becomes a ModelObject with custom data",
                placementModel is ModelObject
                && HasUserText((ModelObject)placementModel, "stageloom.kind", "instance")
                && HasUserText((ModelObject)placementModel, "stageloom.metadata", unnamedPlacementJson), "");
            StageObjectCarrier.CollectTables(new IGH_Goo[] { placementModel },
                out objectTable, out collectionTable, out materialTable);
            Check("placement-only attachments do not invent object-table records",
                objectTable.Count == 0, "objects=" + objectTable.Count);

            var movedRecord = new Dictionary<string, object>(minimalRecord);
            var wire = new List<object>
            {
                1.0, 0.0, 0.0, 3.0,
                0.0, 1.0, 0.0, 4.0,
                0.0, 0.0, 1.0, 5.0,
                0.0, 0.0, 0.0, 1.0,
            };
            movedRecord["transform"] = wire;
            string movedJson = StageObjectCarrier.CreateAttachment(
                movedRecord, new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>());
            Transform parsed;
            bool parsedTransform = StageObjectCarrier.TryTransform(movedRecord, 1000.0, out parsed);
            Check("object transform parses with document-unit translation",
                parsedTransform && Near(parsed[0, 3], 3000) && Near(parsed[1, 3], 4000)
                && Near(parsed[2, 3], 5000),
                parsedTransform ? parsed.ToString() : "not parsed");
            IGH_Goo movedWrapped = StageObjectCarrier.EnsureModel(mesh, movedJson);
            ModelObject movedModel = movedWrapped as ModelObject;
            Check("ModelObject carries readable transform custom data",
                movedModel != null
                && HasUserText(movedModel, "stageloom.transform",
                    Json.WriteCanonical(wire)), "");
            Check("transformed ModelObject stays constructible in the headless carrier",
                movedModel != null
                && StageObjectCarrier.GetMetadata(movedModel) == movedJson
                && HasUserText(movedModel, "stageloom.transform",
                    Json.WriteCanonical(wire)), "");
            var baseObjects = new List<Dictionary<string, object>> { movedRecord };
            Transform baseTransform;
            Check("base object transform is found in the objects table",
                StageObjectCarrier.TryBaseTransform(baseObjects, 1.0, out baseTransform)
                && Near(baseTransform[0, 3], 3), "");
            var metadataProvider = new StageMetadataProvider(
                baseObjects, new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>(), new List<Section>());
            Transform root;
            Check("Stage In metadata exposes the base root transform",
                metadataProvider.RootTransform(1000.0, out root)
                && Near(root[1, 3], 4000), "");
        }

        private static void RunUnifiedAttributeTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("unified Get/Store Attribute");
            var minimalRecord = new Dictionary<string, object>();
            minimalRecord["ids"] = new Dictionary<string, object> { { "blender", "OBJECT:Chair" } };
            minimalRecord["name"] = "";
            minimalRecord["kind"] = "geometry";
            minimalRecord["geometry"] = "base";
            minimalRecord["collections"] = new List<object>();
            minimalRecord["primary_path"] = new List<object>();
            minimalRecord["slots"] = new List<object>();
            string metadata = StageObjectCarrier.CreateAttachment(
                minimalRecord, new List<Dictionary<string, object>>(),
                new List<Dictionary<string, object>>());
            GH_Mesh mesh = (GH_Mesh)FormatterServices.GetUninitializedObject(typeof(GH_Mesh));
            ModelObject model = StageObjectCarrier.Attach(mesh, metadata);

            var get = new GetAttributeHarness();
            Check("Get Attribute keeps its 0.9.1 component GUID",
                get.ComponentGuid == new Guid("e5b4c3d2-6f70-4b81-9d2e-1f2a3b4c5d67"), "");
            Check("Get Attribute takes the Blender name and existing declaration",
                get.Name == "Get Attribute" && get.NickName == "Get Attr"
                && InputNames(get) == "Geometry,Name" && OutputNames(get) == "Values,Type,Domain",
                InputNames(get) + " -> " + OutputNames(get));

            var getDa = new FakeDa(get);
            getDa.Inputs["Geometry"] = model;
            get.Run(getDa);
            IList getValues = OutputValue(getDa, "Values") as IList;
            Check("Get Attribute reads Stageloom metadata when Name is empty",
                getValues != null && getValues.Count == 1
                && ((GH_String)getValues[0]).Value == metadata
                && Output(getDa, "Type") == "String"
                && Output(getDa, "Domain") == "Object",
                "values=" + (getValues == null ? "null" : getValues.Count.ToString())
                + " type=" + Output(getDa, "Type") + " domain=" + Output(getDa, "Domain"));

            var getNamedDa = new FakeDa(get);
            getNamedDa.Inputs["Geometry"] = model;
            getNamedDa.Inputs["Name"] = "stageloom.metadata";
            get.Run(getNamedDa);
            IList namedValues = OutputValue(getNamedDa, "Values") as IList;
            Check("Get Attribute reads the reserved metadata key",
                namedValues != null && namedValues.Count == 1
                && ((GH_String)namedValues[0]).Value == metadata, "");

            var store = new StoreAttributeHarness();
            Check("Store Attribute keeps its 0.9.1 component GUID",
                store.ComponentGuid == new Guid("f6c5d4e3-7081-4c92-ae3f-2a3b4c5d6e78"), "");
            Check("Store Attribute takes the Blender name and declaration",
                store.Name == "Store Attribute" && store.NickName == "Store Attr"
                && InputNames(store) == "Geometry,Name,Values,Domain"
                && OutputNames(store) == "Geometry",
                InputNames(store) + " -> " + OutputNames(store));

            var storeDa = new FakeDa(store);
            storeDa.Inputs["Geometry"] = mesh;
            storeDa.Inputs["Values"] = new List<IGH_Goo> { new GH_String(metadata) };
            store.Run(storeDa);
            ModelObject restored = OutputValue(storeDa, "Geometry") as ModelObject;
            Check("Store Attribute rebuilds a native ModelObject with metadata",
                restored != null && StageObjectCarrier.GetMetadata(restored) == metadata,
                restored == null ? "not a ModelObject" : StageObjectCarrier.GetMetadata(restored));

            var storeNamedDa = new FakeDa(store);
            storeNamedDa.Inputs["Geometry"] = mesh;
            storeNamedDa.Inputs["Name"] = "stageloom.metadata";
            storeNamedDa.Inputs["Values"] = new List<IGH_Goo> { new GH_String(metadata) };
            store.Run(storeNamedDa);
            ModelObject namedRestored = OutputValue(storeNamedDa, "Geometry") as ModelObject;
            Check("Store Attribute accepts the reserved metadata key",
                namedRestored != null && StageObjectCarrier.GetMetadata(namedRestored) == metadata, "");
        }

        private static bool HasUserText(ModelObject model, string key, string expected)
        {
            string value;
            return model.UserText != null
                && model.UserText.TryGetValue(key, out value) && value == expected;
        }

        private static string UserTextText(ModelObject model)
        {
            var parts = new List<string>();
            foreach (KeyValuePair<string, string> pair in model.UserText)
                parts.Add(pair.Key + "=" + (pair.Value == null ? "" : pair.Value.Length.ToString()));
            return string.Join(",", parts.ToArray());
        }

        private static object ModelGeometry(ModelObject model)
        {
            ModelObject.Attributes attributes = model.ToAttributes();
            if (attributes == null) return null;
            PropertyInfo geometry = typeof(ModelObject.Attributes).GetProperty(
                "Geometry", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
            return geometry == null ? null : geometry.GetValue(attributes, null);
        }

        private static string OutputNames(GH_Component component)
        {
            var names = new List<string>();
            foreach (IGH_Param output in component.Params.Output) names.Add(output.Name);
            return string.Join(",", names.ToArray());
        }

        private static void RunStageInSuccess(FakeServer server, StageInHarness component)
        {
            const string key = "component-in-ok";
            const string rid = "sha256:component-in-ok";
            SendRequest(server, key, rid, new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 1 }),
            });
            StageSlot slot = WaitSlot(key, rid);

            // A failed export on the same stage must not leak into the import.
            GhLink.SetOutStatus(slot, "error", "stage out failed");

            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Enabled"] = true;
            component.Run(da);

            Check("stage in success reports ok", Output(da, "Status") == "ok",
                "status=" + Output(da, "Status"));
            Check("stage in success clears its message", Output(da, "Message") == "",
                "message=" + Output(da, "Message"));
            Check("stage in success writes the in half",
                slot.InStatus == "ok" && slot.InMessage == "",
                "in=" + slot.InStatus + " message=" + slot.InMessage);
            Check("stage in success leaves the out failure alone",
                slot.OutStatus == "error" && slot.OutMessage == "stage out failed",
                "out=" + slot.OutStatus + " message=" + slot.OutMessage);
            Quiet(slot);
        }

        private static void RunStageInFailure(FakeServer server, StageInHarness component)
        {
            const string key = "component-in-bad";
            const string rid = "sha256:component-in-bad";
            SendRequest(server, key, rid, new List<Section>
            {
                Section.Floats("mesh.verts", new float[] { 0, 0, 0, 1, 0, 0 }),
                Section.U32("mesh.face_counts", new uint[] { 2 }),
                Section.U32("mesh.face_indices", new uint[] { 0, 1 }),
            });
            StageSlot slot = WaitSlot(key, rid);
            GhLink.SetOutStatus(slot, "ok", "");

            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Enabled"] = true;
            component.Run(da);

            string message = Output(da, "Message");
            Check("stage in failure reports error", Output(da, "Status") == "error",
                "status=" + Output(da, "Status"));
            Check("stage in failure has a message", !string.IsNullOrEmpty(message), "message empty");
            Check("stage in failure writes the in half",
                slot.InStatus == "error" && slot.InMessage == message,
                "in=" + slot.InStatus + " message=" + slot.InMessage);
            Check("stage in failure leaves the out half alone",
                slot.OutStatus == "ok" && slot.OutMessage == "",
                "out=" + slot.OutStatus + " message=" + slot.OutMessage);
            Quiet(slot);
        }

        private static void RunStageInProtocolError(StageInHarness component)
        {
            const string key = "component-in-protocol-error";
            StageSlot slot = GhLink.Slot(key);
            slot.InStatus = "error";
            slot.InMessage = "bad_frame: keep me";

            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Enabled"] = true;
            component.Run(da);

            Check("a protocol error is not reported as waiting",
                Output(da, "Status") == "error", "status=" + Output(da, "Status"));
            Check("a protocol error keeps its message",
                Output(da, "Message") == "bad_frame: keep me",
                "message=" + Output(da, "Message"));
        }

        /// <summary>A document saved before the Attributes output existed gains
        /// it through Read migration: saved parameters (IDs and data) survive,
        /// the new output is inserted at its declared position, and SolveInstance
        /// writes it unconditionally.</summary>
        private static void RunStageInMigration(StageInHarness registered)
        {
            var source = new LegacyStageIn();
            ((Param_String)source.Params.Input[0]).PersistentData.Append(
                new GH_String("saved-key"));
            ((Param_Boolean)source.Params.Input[1]).PersistentData.Append(
                new GH_Boolean(false));
            Guid savedGeometry = source.Params.Output[0].InstanceGuid;
            Guid savedMessage = source.Params.Output[3].InstanceGuid;

            var archive = new GH_Archive();
            Check("legacy stage archive serializes",
                archive.AppendObject(source, "Component"), "");
            var legacy = new StageInHarness();
            Check("legacy stage archive reads through migration",
                archive.ExtractObject(legacy, "Component"), "");
            Check("stage migration emits no archive corrupt note",
                archive.MessageCount() == 0, "messages=" + archive.MessageCount());

            Check("stage migration keeps both saved inputs",
                InputNames(legacy) == "Key,Enabled", InputNames(legacy));
            Check("stage migration preserves saved input data and IDs",
                PersistentText(legacy.Params.Input[0]) == "saved-key"
                && PersistentText(legacy.Params.Input[1]).ToLowerInvariant() == "false"
                && legacy.Params.Input[0].InstanceGuid != Guid.Empty,
                "key=" + PersistentText(legacy.Params.Input[0])
                + " enabled=" + PersistentText(legacy.Params.Input[1]));
            var outputNames = new List<string>();
            foreach (IGH_Param output in legacy.Params.Output) outputNames.Add(output.Name);
            Check("stage migration keeps the Attributes output",
                string.Join(",", outputNames.ToArray())
                    == "Geometry,Request ID,Status,Message,Attributes",
                string.Join(",", outputNames.ToArray()));
            Check("stage migration preserves saved output IDs",
                legacy.Params.Output.Count == 5
                && legacy.Params.Output[0].InstanceGuid == savedGeometry
                && legacy.Params.Output[3].InstanceGuid == savedMessage, "");
            IGH_Param attributes = legacy.Params.Output[4];
            Check("migrated Attributes is a text list output",
                attributes is Param_String && attributes.Access == GH_ParamAccess.list
                && attributes.NickName == "A" && !string.IsNullOrEmpty(attributes.Description),
                attributes.GetType().Name + " access=" + attributes.Access);

            var da = new FakeDa(legacy);
            da.Inputs["Key"] = "";
            da.Inputs["Enabled"] = true;
            legacy.Run(da);
            Check("migrated Stage In writes Attributes during solve",
                Output(da, "Status") == "No key"
                && Output(da, "Message").Length > 0
                && da.Outputs.ContainsKey("Attributes"),
                "status=" + Output(da, "Status") + " outputs="
                + string.Join(",", new List<string>(da.Outputs.Keys).ToArray()));

            // The current registered component keeps its full output list too.
            Check("current Stage In has the same declared outputs",
                registered.Params.Output.Count == 5, "");
        }

        private static void RunStageInLateWrite(FakeServer server)
        {
            const string key = "component-in-stale";
            const string oldRid = "sha256:component-in-old";
            const string newRid = "sha256:component-in-new";
            SendRequest(server, key, oldRid, new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 1 }),
            });
            StageSlot slot = WaitSlot(key, oldRid);
            HeldFrame oldFrame = slot.Frame;
            int oldEpoch = slot.StatusEpoch;

            SendRequest(server, key, newRid, new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 2 }),
            });
            WaitSlot(key, newRid);

            GhLink.SetInStatus(slot, oldFrame, oldEpoch, "error", "late verdict");
            Check("a late stage in write is dropped after a newer request",
                slot.InStatus == "waiting" && slot.InMessage == "",
                "in=" + slot.InStatus + " message=" + slot.InMessage);

            // A refused ref is not accepted: the slot keeps its last accepted
            // rid/params, invalidates the held frame and records unknown_ref.
            // Its status must survive a late Stage In verdict too.
            const string refusedRid = "sha256:component-in-refused";
            HeldFrame currentFrame = slot.Frame;
            int currentEpoch = slot.StatusEpoch;
            var refHeader = new Dictionary<string, object>();
            refHeader["type"] = "request";
            refHeader["stage"] = key;
            refHeader["rid"] = refusedRid;
            var refGeom = new Dictionary<string, object>();
            refGeom["mode"] = "ref";
            refGeom["hash"] = "sha256:not-held";
            refHeader["geom"] = refGeom;
            var refusedParams = new Dictionary<string, object>();
            refusedParams["p"] = 9.0;
            refHeader["params"] = refusedParams;
            server.Send(FrameCodec.Encode(refHeader, null));
            WaitSlotStatus(key, "unknown_ref");
            Check("a refused ref does not become the accepted rid",
                slot.Rid == newRid && slot.Rid != refusedRid, "rid=" + slot.Rid);
            Check("a refused ref invalidates the held frame",
                !GhLink.HasFrame(slot.Frame) && slot.GeometryInvalid
                && GhLink.AnswerRid(slot) == "" && !GhLink.ShouldAnswer(key),
                "frame=" + (GhLink.HasFrame(slot.Frame) ? "held" : "empty")
                + " answer=" + GhLink.AnswerRid(slot));
            Check("a refused ref advances the status epoch",
                slot.StatusEpoch > currentEpoch,
                "epoch=" + slot.StatusEpoch + " before=" + currentEpoch);

            GhLink.SetInStatus(slot, currentFrame, currentEpoch, "ok", "");
            Check("a late stage in write is dropped after a refused ref",
                slot.InStatus == "unknown_ref" && !string.IsNullOrEmpty(slot.InMessage),
                "in=" + slot.InStatus + " message=" + slot.InMessage);
            Quiet(slot);
        }

        /// <summary>A refused ref invalidates the held geometry: user-triggered
        /// Stage In/Out and request-driven solves must not answer from the old
        /// frame under the refused rid or the previous one, and a full resend
        /// restores imports and responses.</summary>
        private static void RunRefusedRefInvalidation(FakeServer server,
                                                       StageInHarness stageIn,
                                                       StageOutHarness stageOut)
        {
            System.Console.WriteLine();
            System.Console.WriteLine("refused ref invalidation");

            const string key = "component-refused-invalidate";
            const string fullRid = "sha256:component-refused-full";
            const string refusedRid = "sha256:component-refused-ref";

            // Establish the two-way stage and a full frame with real geometry.
            stageIn.Run(StageInData(stageIn, key));
            stageOut.Run(StageOutData(stageOut, key));
            var fullHeader = new Dictionary<string, object>();
            fullHeader["type"] = "request";
            fullHeader["stage"] = key;
            fullHeader["rid"] = fullRid;
            var fullGeom = new Dictionary<string, object>();
            fullGeom["mode"] = "full";
            fullGeom["hash"] = "sha256:component-refused-full-hash";
            fullHeader["geom"] = fullGeom;
            var fullParams = new Dictionary<string, object>();
            fullParams["p"] = 1.0;
            fullHeader["params"] = fullParams;
            server.Send(FrameCodec.Encode(fullHeader, Sections()));
            StageSlot slot = WaitSlot(key, fullRid);
            Check("refused-ref setup holds the full frame",
                GhLink.HasFrame(slot.Frame) && slot.Rid == fullRid
                && slot.Params != null && slot.Params.ContainsKey("p"),
                "rid=" + slot.Rid);
            Check("refused-ref setup starts a request solve",
                RequestScheduler.BeginRequestSolveForTest(), "no request context started");
            Check("refused-ref setup pins the full rid",
                slot.SolveRid == fullRid, "solve rid=" + slot.SolveRid);

            FakeDa beforeIn = StageInData(stageIn, key);
            stageIn.Run(beforeIn);
            List<IGH_Goo> beforeGeometry =
                OutputValue(beforeIn, "Geometry") as List<IGH_Goo>;
            Check("stage in imports the held frame before refusal",
                Output(beforeIn, "Status") == "ok"
                && Output(beforeIn, "Request ID") == fullRid
                && beforeGeometry != null,
                "status=" + Output(beforeIn, "Status")
                + " rid=" + Output(beforeIn, "Request ID")
                + " geometry=" + (beforeGeometry == null
                    ? "null" : beforeGeometry.Count.ToString()));

            var refHeader = new Dictionary<string, object>();
            refHeader["type"] = "request";
            refHeader["stage"] = key;
            refHeader["rid"] = refusedRid;
            var refGeom = new Dictionary<string, object>();
            refGeom["mode"] = "ref";
            refGeom["hash"] = "sha256:component-refused-missing";
            refHeader["geom"] = refGeom;
            var refusedParams = new Dictionary<string, object>();
            refusedParams["p"] = 9.0;
            refHeader["params"] = refusedParams;
            server.Send(FrameCodec.Encode(refHeader, null));
            Dictionary<string, object> refusal = ReadErrorFor(server, key, refusedRid);
            Check("stage refuses the ref with unknown_ref",
                Json.GetString(refusal, "code") == "unknown_ref",
                "error=" + Json.WriteCanonical(refusal));
            WaitSlotStatus(key, "unknown_ref");
            Check("a refused ref does not publish its rid",
                slot.Rid == fullRid && slot.Rid != refusedRid, "rid=" + slot.Rid);
            Check("a refused ref does not publish its params",
                slot.Params != null && slot.Params.ContainsKey("p")
                && Convert.ToDouble(slot.Params["p"],
                    System.Globalization.CultureInfo.InvariantCulture) == 1.0,
                "params=" + Json.WriteCanonical(slot.Params));
            Check("a refused ref invalidates the held frame",
                !GhLink.HasFrame(slot.Frame) && slot.GeometryInvalid
                && GhLink.AnswerRid(slot) == "" && !GhLink.ShouldAnswer(key),
                "frame=" + (GhLink.HasFrame(slot.Frame) ? "held" : "empty")
                + " answer=" + GhLink.AnswerRid(slot));
            Check("a refused ref drops the pinned solve",
                slot.SolveRid == "" && !slot.SolveInFlight
                && !GhLink.IsRequestDriven(key),
                "solve rid=" + slot.SolveRid);

            // User-triggered Stage In solve while geometry is invalid.
            FakeDa afterIn = StageInData(stageIn, key);
            stageIn.Run(afterIn);
            List<IGH_Goo> afterGeometry =
                OutputValue(afterIn, "Geometry") as List<IGH_Goo>;
            Check("stage in holds unknown_ref while geometry is invalid",
                Output(afterIn, "Status") == "unknown_ref"
                && !string.IsNullOrEmpty(Output(afterIn, "Message"))
                && afterGeometry != null && afterGeometry.Count == 0
                && Output(afterIn, "Request ID") == "",
                "status=" + Output(afterIn, "Status")
                + " rid=" + Output(afterIn, "Request ID")
                + " geometry=" + (afterGeometry == null
                    ? "null" : afterGeometry.Count.ToString()));
            Check("stage in leaves the refused status alone",
                slot.InStatus == "unknown_ref" && slot.Status == "unknown_ref",
                "in=" + slot.InStatus + " status=" + slot.Status);

            // User/dependent Stage Out solve while geometry is invalid. The
            // active request context must not let it emit an old response.
            FakeDa afterOut = StageOutData(stageOut, key);
            afterOut.Inputs["Geometry"] =
                new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
            stageOut.Run(afterOut);
            Check("stage out emits no answer while geometry is invalid",
                !(bool)OutputValue(afterOut, "Sent")
                && (string)OutputValue(afterOut, "Output hash") == ""
                && Output(afterOut, "Status") == "unknown_ref",
                "sent=" + OutputValue(afterOut, "Sent")
                + " status=" + Output(afterOut, "Status"));
            Check("stage out holds the unknown_ref status",
                slot.OutStatus == "unknown_ref" && slot.Status == "unknown_ref"
                && !string.IsNullOrEmpty(slot.OutMessage),
                "out=" + slot.OutStatus + " status=" + slot.Status);
            Check("stage out emits no response frame",
                NoFrameOfType(server, "response", 400), "a response frame arrived");

            RequestScheduler.EndRequestSolveForTest();
            GhLink.RequestStage(key, refusedRid);
            Check("an invalidated stage cannot queue a forced solve",
                !RequestScheduler.BeginRequestSolveForTest(), "a solve was queued");
            Check("the invalidated stage stays quiet after the forced attempt",
                !GhLink.ShouldAnswer(key) && GhLink.AnswerRid(slot) == ""
                && NoFrameOfType(server, "response", 400), "");

            // Blender resends full, reusing the refused rid.
            var recoveredHeader = new Dictionary<string, object>();
            recoveredHeader["type"] = "request";
            recoveredHeader["stage"] = key;
            recoveredHeader["rid"] = refusedRid;
            var recoveredGeom = new Dictionary<string, object>();
            recoveredGeom["mode"] = "full";
            recoveredGeom["hash"] = "sha256:component-refused-recovered-hash";
            recoveredHeader["geom"] = recoveredGeom;
            var recoveredParams = new Dictionary<string, object>();
            recoveredParams["p"] = 2.0;
            recoveredHeader["params"] = recoveredParams;
            server.Send(FrameCodec.Encode(recoveredHeader, Sections()));
            StageSlot recovered = WaitSlot(key, refusedRid);
            Check("a full resend restores the frame and accepted state",
                object.ReferenceEquals(recovered, slot)
                && GhLink.HasFrame(slot.Frame)
                && !slot.GeometryInvalid && slot.Status == "waiting"
                && slot.Rid == refusedRid && slot.Params != null
                && slot.Params.ContainsKey("p")
                && Convert.ToDouble(slot.Params["p"],
                    System.Globalization.CultureInfo.InvariantCulture) == 2.0
                && GhLink.AnswerRid(slot) == refusedRid && GhLink.ShouldAnswer(key),
                "status=" + slot.Status + " rid=" + slot.Rid
                + " answer=" + GhLink.AnswerRid(slot));

            Check("the full resend starts a request solve",
                RequestScheduler.BeginRequestSolveForTest(), "no request context started");
            FakeDa recoveredIn = StageInData(stageIn, key);
            stageIn.Run(recoveredIn);
            List<IGH_Goo> recoveredGeometry =
                OutputValue(recoveredIn, "Geometry") as List<IGH_Goo>;
            Check("stage in imports the recovered frame",
                Output(recoveredIn, "Status") == "ok"
                && Output(recoveredIn, "Request ID") == refusedRid
                && recoveredGeometry != null,
                "status=" + Output(recoveredIn, "Status")
                + " rid=" + Output(recoveredIn, "Request ID"));
            FakeDa recoveredOut = StageOutData(stageOut, key);
            recoveredOut.Inputs["Geometry"] =
                new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
            stageOut.Run(recoveredOut);
            Dictionary<string, object> answer = ReadUntil(server, "response");
            Check("stage out answers the recovered request",
                (bool)OutputValue(recoveredOut, "Sent")
                && Output(recoveredOut, "Status") == "ok"
                && Json.GetString(answer, "stage") == key
                && Json.GetString(answer, "rid") == refusedRid,
                "sent=" + OutputValue(recoveredOut, "Sent")
                + " answer=" + Json.WriteCanonical(answer));
            Quiet(slot);
            RequestScheduler.EndRequestSolveForTest();
        }

        private static void RunStageOutNoRequest(FakeServer server, StageOutHarness component)
        {
            const string key = "component-out-idle";
            StageSlot slot = GhLink.Slot(key);
            slot.InStatus = "error";
            slot.InMessage = "import failed";

            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Enabled"] = true;
            da.Inputs["Geometry"] = new List<IGH_Goo>();
            component.Run(da);

            Check("stage out without a request stays idle",
                Output(da, "Status") == "idle", "status=" + Output(da, "Status"));
            Check("stage out without a request sends nothing",
                !(bool)OutputValue(da, "Sent") && (string)OutputValue(da, "Output hash") == "",
                "sent=" + OutputValue(da, "Sent") + " hash=" + OutputValue(da, "Output hash"));
            Check("stage out without a request writes its own half",
                slot.OutStatus == "idle" && slot.OutMessage == "",
                "out=" + slot.OutStatus + " message=" + slot.OutMessage);
            Check("stage out idle leaves the in half alone",
                slot.InStatus == "error" && slot.InMessage == "import failed",
                "in=" + slot.InStatus + " message=" + slot.InMessage);
            Check("stage out idle updates the aggregate",
                slot.Status == "idle" && slot.Message == "",
                "status=" + slot.Status + " message=" + slot.Message);
            Check("stage out without a request emits no response",
                NoFrameOfType(server, "response", 400), "a response frame arrived");

            slot.RequestedAt = DateTime.UtcNow.AddSeconds(-1);
            int attempts = slot.ResolveAttempts;
            GhLink.RetryStaleSolves();
            Check("an idle stage out is not retried",
                slot.ResolveAttempts == attempts,
                "attempts=" + slot.ResolveAttempts);
        }

        /// <summary>A parameter shared by two Stage Out branches recomputes both
        /// during a request solve aimed at one stage. The other stage's answer
        /// must still reach Blender when its output changed: otherwise
        /// Grasshopper shows both results while only one Blender object updates.
        /// A stage with a newer request queued must stay quiet, because this
        /// solve would label older inputs with that request's rid.</summary>
        private static void RunStageOutDependentAnswer(FakeServer server, StageOutHarness component)
        {
            const string requested = "component-out-requested";
            const string requestedRid = "sha256:component-out-requested";
            const string dependent = "component-out-dependent";
            const string dependentRid = "sha256:component-out-dependent";
            const string queued = "component-out-queued";
            const string queuedRid = "sha256:component-out-queued";

            StageSlot requestedSlot = GhLink.Slot(requested);
            requestedSlot.Rid = requestedRid;
            requestedSlot.Status = "ok";
            Quiet(requestedSlot);
            StageSlot dependentSlot = GhLink.Slot(dependent);
            dependentSlot.Rid = dependentRid;
            dependentSlot.Status = "ok";
            Quiet(dependentSlot);

            // A request solve owns one key; the other branch is a dependent
            // that this solve happens to recompute.
            GhLink.RequestStage(requested, requestedRid);
            Check("a dependent answer test starts a request context",
                RequestScheduler.BeginRequestSolveForTest(), "");
            Check("the requested key answers", GhLink.ShouldAnswer(requested), "");
            Check("a dependent stage with no queued request may answer",
                GhLink.ShouldAnswer(dependent), "");
            Check("a dependent stage is not request-driven",
                !GhLink.IsRequestDriven(dependent), "");
            Check("a dependent stage answers its own rid",
                GhLink.AnswerRid(dependentSlot) == dependentRid,
                "rid=" + GhLink.AnswerRid(dependentSlot));

            // Its changed output is a real response for Blender, with its own
            // rid (never the requested stage's pinned rid).
            var da = new FakeDa(component);
            da.Inputs["Key"] = dependent;
            da.Inputs["Enabled"] = true;
            da.Inputs["Geometry"] = new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
            component.Run(da);
            Check("the dependent stage out sends its changed answer",
                (bool)OutputValue(da, "Sent"),
                "sent=" + OutputValue(da, "Sent") + " status=" + Output(da, "Status"));
            Dictionary<string, object> response = ReadUntil(server, "response");
            Check("the dependent answer names its stage",
                (string)Json.Get(response, "stage") == dependent,
                "stage=" + Json.Get(response, "stage"));
            Check("the dependent answer carries its own rid",
                (string)Json.Get(response, "rid") == dependentRid,
                "rid=" + Json.Get(response, "rid"));

            // A stage whose newer request is queued for the next solve must not
            // answer this one: its inputs for that rid have not been read yet.
            StageSlot queuedSlot = GhLink.Slot(queued);
            queuedSlot.Rid = queuedRid;
            queuedSlot.Status = "ok";
            Quiet(queuedSlot);
            GhLink.RequestStage(queued, queuedRid);
            Check("a stage with a queued request does not answer this solve",
                !GhLink.ShouldAnswer(queued), "");
            var queuedDa = new FakeDa(component);
            queuedDa.Inputs["Key"] = queued;
            queuedDa.Inputs["Enabled"] = true;
            queuedDa.Inputs["Geometry"] = new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
            component.Run(queuedDa);
            Check("the queued stage out stays quiet",
                !(bool)OutputValue(queuedDa, "Sent"),
                "sent=" + OutputValue(queuedDa, "Sent"));
            Check("the queued stage out emits no response",
                NoFrameOfType(server, "response", 400), "");

            // The queued request is the next batch, where it is requested and
            // may answer normally.
            RequestScheduler.EndRequestSolveForTest();
            Check("the queued request starts the next batch",
                RequestScheduler.BeginRequestSolveForTest(), "");
            Check("the queued key answers in its own batch",
                GhLink.ShouldAnswer(queued), "");
            RequestScheduler.EndRequestSolveForTest();
        }

        /// <summary>A slow solve with several components all read the pinned
        /// input snapshot captured when the batch began. A newer request that
        /// arrives mid-solve updates the accepted slot and queues the next
        /// batch (latest wins), but every remaining component in the old solve
        /// still sees the old rid, params and frame, and answers the old rid.
        /// No second solve starts until the first finishes, so each request
        /// advances a stateful graph exactly once.</summary>
        private static void RunSolveSnapshotComponents(FakeServer server,
                                                       StageInHarness stageIn,
                                                       StageOutHarness stageOut)
        {
            System.Console.WriteLine();
            System.Console.WriteLine("solve input snapshot components");

            const string key = "component-snapshot";
            const string ridA = "sha256:component-snapshot-a";
            const string ridB = "sha256:component-snapshot-b";
            var param = new ParamHarness();
            try
            {
                GhLink.Register(param);
                FieldInfo idField = typeof(ParamComponent).GetField("_paramId",
                    BindingFlags.NonPublic | BindingFlags.Instance);
                Guid paramId = (Guid)idField.GetValue(param);

                GhLink.PublishStageIn(stageIn, key, true);
                GhLink.PublishStageOut(stageOut, key, true);
                param.Run(ParamData(param, key));

                SendSnapshotRequest(server, key, ridA, "sha256:component-hash-a",
                    paramId, 1.0, "old_attr", Sections());
                StageSlot slot = WaitSlot(key, ridA);
                Check("snapshot component request A holds old inputs",
                    slot.Rid == ridA && slot.Frame.Rid == ridA
                    && SnapshotParam(slot, paramId, 1.0),
                    "rid=" + slot.Rid + " params=" + Json.WriteCanonical(slot.Params));
                Check("snapshot component batch A starts",
                    RequestScheduler.BeginRequestSolveForTest(), "no request context started");
                Check("snapshot component batch A pins A",
                    slot.SolveRid == ridA && GhLink.AnswerRid(slot) == ridA,
                    "solve rid=" + slot.SolveRid);

                // One component reads A before the newer request arrives.
                FakeDa firstIn = StageInData(stageIn, key);
                stageIn.Run(firstIn);
                Check("stage in before mid-solve reads A",
                    Output(firstIn, "Request ID") == ridA
                    && Output(firstIn, "Status") == "ok"
                    && OutputListContains(firstIn, "Attributes", "old_attr"),
                    "rid=" + Output(firstIn, "Request ID")
                    + " status=" + Output(firstIn, "Status"));
                FakeDa firstParam = ParamData(param, key);
                param.Run(firstParam);
                Check("param before mid-solve reads A",
                    ParamValue(firstParam) == 1.0,
                    "value=" + ParamValue(firstParam));

                // Request B lands while batch A is still running.
                SendSnapshotRequest(server, key, ridB, "sha256:component-hash-b",
                    paramId, 2.0, "new_attr", Sections());
                Check("mid-solve request B updates accepted state",
                    WaitSnapshotAccepted(key, ridB, paramId, 2.0),
                    "accepted state did not move");
                Check("mid-solve request B queues only the next solve",
                    !RequestScheduler.BeginRequestSolveForTest(), "a second solve started");

                // Components that run later in batch A still read A only.
                FakeDa lateIn = StageInData(stageIn, key);
                stageIn.Run(lateIn);
                Check("stage in after mid-solve still reads A",
                    Output(lateIn, "Request ID") == ridA
                    && Output(lateIn, "Status") == "ok"
                    && OutputListContains(lateIn, "Attributes", "old_attr")
                    && !OutputListContains(lateIn, "Attributes", "new_attr"),
                    "rid=" + Output(lateIn, "Request ID")
                    + " attrs=" + AttributeText(lateIn));
                FakeDa lateParam = ParamData(param, key);
                param.Run(lateParam);
                Check("param after mid-solve still reads A",
                    ParamValue(lateParam) == 1.0,
                    "value=" + ParamValue(lateParam));

                FakeDa oldOut = StageOutData(stageOut, key);
                oldOut.Inputs["Geometry"] =
                    new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
                stageOut.Run(oldOut);
                Dictionary<string, object> answerA = ReadUntil(server, "response");
                Check("stage out in batch A answers A",
                    (bool)OutputValue(oldOut, "Sent")
                    && Output(oldOut, "Status") == "ok"
                    && Json.GetString(answerA, "stage") == key
                    && Json.GetString(answerA, "rid") == ridA,
                    "sent=" + OutputValue(oldOut, "Sent")
                    + " answer=" + Json.WriteCanonical(answerA));
                Check("stale batch A status leaves B waiting",
                    slot.Status == "waiting" && slot.InStatus == "waiting"
                    && slot.OutStatus == "waiting",
                    "status=" + slot.Status + " in=" + slot.InStatus
                    + " out=" + slot.OutStatus);
                Check("still no second solve before A finishes",
                    !RequestScheduler.BeginRequestSolveForTest(), "");

                // SolutionEnd releases A and starts B's batch exactly once.
                RequestScheduler.EndRequestSolveForTest();
                Check("finishing A makes room for B",
                    string.IsNullOrEmpty(slot.SolveRid)
                    && RequestScheduler.BeginRequestSolveForTest(),
                    "B batch did not start");
                Check("next batch pins B",
                    slot.SolveRid == ridB && GhLink.AnswerRid(slot) == ridB,
                    "solve rid=" + slot.SolveRid);

                FakeDa newIn = StageInData(stageIn, key);
                stageIn.Run(newIn);
                Check("stage in in batch B reads B",
                    Output(newIn, "Request ID") == ridB
                    && Output(newIn, "Status") == "ok"
                    && OutputListContains(newIn, "Attributes", "new_attr")
                    && !OutputListContains(newIn, "Attributes", "old_attr"),
                    "rid=" + Output(newIn, "Request ID")
                    + " attrs=" + AttributeText(newIn));
                FakeDa newParam = ParamData(param, key);
                param.Run(newParam);
                Check("param in batch B reads B",
                    ParamValue(newParam) == 2.0,
                    "value=" + ParamValue(newParam));
                FakeDa newOut = StageOutData(stageOut, key);
                newOut.Inputs["Geometry"] =
                    new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
                stageOut.Run(newOut);
                Dictionary<string, object> answerB = ReadUntil(server, "response");
                Check("stage out in batch B answers B",
                    (bool)OutputValue(newOut, "Sent")
                    && Output(newOut, "Status") == "ok"
                    && Json.GetString(answerB, "stage") == key
                    && Json.GetString(answerB, "rid") == ridB,
                    "sent=" + OutputValue(newOut, "Sent")
                    + " answer=" + Json.WriteCanonical(answerB));
                Check("batch B writes its settled status",
                    slot.Status == "ok" && slot.InStatus == "ok"
                    && slot.OutStatus == "ok",
                    "status=" + slot.Status + " in=" + slot.InStatus
                    + " out=" + slot.OutStatus);

                RequestScheduler.EndRequestSolveForTest();
                Check("each request produced one solve",
                    !RequestScheduler.BeginRequestSolveForTest(),
                    "an extra solve was queued");
                Quiet(slot);
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL solve input snapshot components: " + ex);
            }
            finally
            {
                RequestScheduler.EndRequestSolveForTest();
                while (RequestScheduler.BeginRequestSolveForTest()) RequestScheduler.EndRequestSolveForTest();
                GhLink.Unregister(param);
            }
        }

        private static void SendSnapshotRequest(FakeServer server, string key,
            string rid, string hash, Guid paramId, double value, string attrName,
            List<Section> sections)
        {
            var header = new Dictionary<string, object>();
            header["type"] = "request";
            header["stage"] = key;
            header["rid"] = rid;
            var geom = new Dictionary<string, object>();
            geom["mode"] = "full";
            geom["hash"] = hash;
            header["geom"] = geom;
            var parameters = new Dictionary<string, object>();
            parameters[paramId.ToString()] = value;
            header["params"] = parameters;
            header["attributes"] = new List<object>
            {
                new Dictionary<string, object>
                {
                    { "group", "mesh" }, { "name", attrName },
                    { "type", "INT" }, { "domain", "POINT" },
                },
            };
            server.Send(FrameCodec.Encode(header, sections));
        }

        private static bool WaitSnapshotAccepted(string key, string rid,
            Guid paramId, double value)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                StageSlot slot = GhLink.FindSlot(key);
                if (slot != null && slot.Rid == rid && slot.Frame.Rid == rid
                    && SnapshotParam(slot, paramId, value))
                    return true;
                Thread.Sleep(20);
            }
            return false;
        }

        private static bool SnapshotParam(StageSlot slot, Guid paramId, double expected)
        {
            if (slot == null || slot.Params == null) return false;
            object raw;
            if (!slot.Params.TryGetValue(paramId.ToString(), out raw)) return false;
            return Convert.ToDouble(raw,
                System.Globalization.CultureInfo.InvariantCulture) == expected;
        }

        private static double ParamValue(FakeDa da)
        {
            object value = OutputValue(da, "Value");
            return Convert.ToDouble(value,
                System.Globalization.CultureInfo.InvariantCulture);
        }

        private static bool OutputListContains(FakeDa da, string name, string value)
        {
            IList list = OutputValue(da, name) as IList;
            if (list == null) return false;
            foreach (object item in list)
                if (item as string == value) return true;
            return false;
        }

        private static string AttributeText(FakeDa da)
        {
            IList list = OutputValue(da, "Attributes") as IList;
            if (list == null) return "(none)";
            var parts = new List<string>();
            foreach (object item in list) parts.Add(Convert.ToString(item));
            return string.Join(",", parts.ToArray());
        }

        /// <summary>The ok response carries the additive base-topology token
        /// (§4.4) and it tracks topology only: a moved vertex keeps it, a
        /// flipped quad changes it. Curves/points carry no token, and an error
        /// response carries no `geom` at all.</summary>
        private static void RunStageOutTopologyToken(FakeServer server, StageOutHarness component)
        {
            const string key = "component-out-topology";
            StageSlot slot = GhLink.Slot(key);

            List<Section> quad = TopologySections(new uint[] { 0, 1, 2, 3 });
            Dictionary<string, object> first = StageOutComponent.TopologyHeader(quad);
            string firstToken = first == null ? null : Json.GetString(first, "topology");
            Check("the ok header carries a topology token",
                firstToken != null && firstToken.StartsWith("sha256:")
                && firstToken.Length == 71,
                "token=" + (firstToken ?? "null"));

            List<Section> moved = TopologySections(new uint[] { 0, 1, 2, 3 });
            moved[0] = Section.Floats("mesh.verts",
                new float[] { 10, 0, 0, 11, 0, 0, 11, 1, 0, 10, 1, 0 });
            Dictionary<string, object> movedHeader = StageOutComponent.TopologyHeader(moved);
            Check("a position-only answer keeps the topology token",
                movedHeader != null
                && Json.GetString(movedHeader, "topology") == firstToken,
                "first=" + firstToken + " moved="
                + (movedHeader == null ? "null" : Json.GetString(movedHeader, "topology")));

            Dictionary<string, object> flipped =
                StageOutComponent.TopologyHeader(TopologySections(new uint[] { 0, 1, 3, 2 }));
            Check("a changed face order changes the topology token",
                flipped != null
                && Json.GetString(flipped, "topology") != firstToken,
                "first=" + firstToken + " flipped="
                + (flipped == null ? "null" : Json.GetString(flipped, "topology")));

            Check("a curve-only response carries no topology token",
                StageOutComponent.TopologyHeader(new Section[]
                {
                    Section.Floats("crv.points", new float[] { 0, 0, 0, 1 }),
                }) == null, "");

            // A goo that throws during dispatch reaches Stage Out's own error
            // answer: that response must stay shaped like every error (no geom).
            const string errorRid = "sha256:component-out-topology-error";
            slot.Rid = errorRid;
            slot.Status = "ok";
            Quiet(slot);
            GhLink.RequestStage(key, errorRid);
            Check("the error token test starts a request context",
                RequestScheduler.BeginRequestSolveForTest(), "");
            var errorDa = StageOutData(component, key);
            errorDa.Inputs["Geometry"] = new List<IGH_Goo> { new ThrowingGoo() };
            component.Run(errorDa);
            Dictionary<string, object> errorResponse = ReadUntil(server, "response");
            Check("a throwing solve emits an error response",
                Json.GetString(errorResponse, "status") == "error",
                "status=" + Json.GetString(errorResponse, "status"));
            Check("an error response carries no topology token",
                Json.Get(errorResponse, "geom") == null,
                "geom=" + Json.WriteCanonical(Json.Get(errorResponse, "geom")));
            RequestScheduler.EndRequestSolveForTest();
        }

        private static void RunWarningLevels()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("geometry warning levels");
            Check("geometry_invalid is a component warning",
                StageOutComponent.RuntimeLevelFor(
                    new WireWarning(WarningCodes.GeometryInvalid, "bad mesh"))
                    == GH_RuntimeMessageLevel.Warning, "");
            Check("conversion losses stay remarks",
                StageOutComponent.RuntimeLevelFor(
                    new WireWarning(WarningCodes.NgonHoles, "holey n-gon"))
                    == GH_RuntimeMessageLevel.Remark, "");
            Check("an absent warning code is a remark",
                StageOutComponent.RuntimeLevelFor(null) == GH_RuntimeMessageLevel.Remark, "");
        }

        private static List<Section> TopologySections(uint[] indices)
        {
            var sections = new List<Section>();
            sections.Add(Section.Floats("mesh.verts",
                new float[] { 0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0 }));
            sections.Add(Section.U32("mesh.face_counts", new uint[] { 4 }));
            sections.Add(Section.U32("mesh.face_indices", indices));
            return sections;
        }

        /// <summary>A goo whose dispatch cast fails, so Stage Out's own error
        /// path answers exactly as it would for a conversion failure.</summary>
        private sealed class ThrowingGoo : GH_Goo<object>
        {
            public override IGH_Goo Duplicate() { return new ThrowingGoo(); }
            public override bool IsValid { get { return true; } }
            public override string ToString() { return "throwing"; }
            public override string TypeName { get { return "Throwing"; } }
            public override string TypeDescription { get { return "A goo that fails dispatch"; } }
            public override bool CastTo<Q>(ref Q target)
            {
                throw new InvalidOperationException("topology error test");
            }
        }

        // ------------------------------------------------------- empty frame

        /// <summary>A full request with zero sections is a real frame, not the
        /// "no frame" sentinel: a later ref for it is accepted, and Stage In
        /// reports an empty geometry list with `ok`.</summary>
        private static void RunEmptyFrame(FakeServer server, StageInHarness component)
        {
            System.Console.WriteLine();
            System.Console.WriteLine("empty frame");

            const string key = "component-in-empty";
            const string fullRid = "sha256:component-in-empty-full";
            SendRequest(server, key, fullRid, new List<Section>());
            StageSlot slot = WaitSlot(key, fullRid);
            Check("a zero-section full request is a held frame",
                GhLink.HasFrame(slot.Frame) && slot.Frame.Sections.Count == 0,
                "frame=" + (GhLink.HasFrame(slot.Frame) ? "held" : "empty")
                + " sections=" + slot.Frame.Sections.Count);
            Check("the empty frame keeps the full rid", slot.Frame.Rid == fullRid,
                "rid=" + slot.Frame.Rid);

            const string refRid = "sha256:component-in-empty-ref";
            var refHeader = new Dictionary<string, object>();
            refHeader["type"] = "request";
            refHeader["stage"] = key;
            refHeader["rid"] = refRid;
            var refGeom = new Dictionary<string, object>();
            refGeom["mode"] = "ref";
            refGeom["hash"] = "sha256:hash-" + fullRid;
            refHeader["geom"] = refGeom;
            server.Send(FrameCodec.Encode(refHeader, null));

            StageSlot refSlot = WaitSlot(key, refRid);
            Check("a ref for a held empty frame is accepted",
                GhLink.HasFrame(refSlot.Frame) && refSlot.Frame.Sections.Count == 0
                && refSlot.Status == "waiting",
                "status=" + refSlot.Status + " sections=" + refSlot.Frame.Sections.Count);

            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Enabled"] = true;
            component.Run(da);
            Check("stage in reports ok for an empty frame",
                Output(da, "Status") == "ok", "status=" + Output(da, "Status"));
            Check("stage in outputs an empty geometry list",
                da.Outputs["Geometry"] is List<IGH_Goo>
                && ((List<IGH_Goo>)da.Outputs["Geometry"]).Count == 0,
                "geometry=" + (da.Outputs["Geometry"] == null
                    ? "(null)" : da.Outputs["Geometry"].GetType().Name));
            Check("stage in writes the empty frame verdict",
                slot.InStatus == "ok" && slot.InMessage == "",
                "in=" + slot.InStatus + " message=" + slot.InMessage);
            Check("the empty frame carries its request id",
                Output(da, "Request ID") == refRid,
                "rid=" + Output(da, "Request ID"));
            Quiet(slot);
        }

        // ---------------------------------------------------------- one-way

        /// <summary>A key with no enabled Stage Out is one-way: Stage In's
        /// verdict is terminal, and RetryStaleSolves never re-asks for it. A
        /// Param-only key has no stage at all and is equally never retried.</summary>
        private static void RunOneWayTests(FakeServer server)
        {
            System.Console.WriteLine();
            System.Console.WriteLine("one-way stages");

            var inOnly = new StageInHarness();
            var outDisabled = new StageOutHarness();
            var inForDisabled = new StageInHarness();
            var paramOnly = new ParamHarness();
            try
            {
                // 1. Stage In only: no Stage Out claim at all.
                const string inKey = "one-way-in";
                inOnly.Add(null);
                inOnly.Run(StageInData(inOnly, inKey));
                SendRequest(server, inKey, "sha256:one-way-in", Sections());
                StageSlot inSlot = WaitSlot(inKey, "sha256:one-way-in");
                Check("a Stage In only key has no answering Stage Out",
                    !GhLink.StageAnswers(inKey), "");
                RetryNoRequest(inSlot);
                Check("a Stage In only key is not retried",
                    inSlot.ResolveAttempts == 0,
                    "attempts=" + inSlot.ResolveAttempts);

                FakeDa inDa = StageInData(inOnly, inKey);
                inOnly.Run(inDa);
                Check("a Stage In only key reaches a terminal status",
                    Output(inDa, "Status") == "ok" && inSlot.Status == "ok",
                    "output=" + Output(inDa, "Status") + " slot=" + inSlot.Status);
                RetryNoRequest(inSlot);
                Check("the delivered one-way key is not retried",
                    inSlot.ResolveAttempts == 0,
                    "attempts=" + inSlot.ResolveAttempts);
                Quiet(inSlot);

                // 2. A Stage Out present but disabled cannot answer either.
                const string disabledKey = "one-way-disabled-out";
                outDisabled.Add(null);
                inForDisabled.Add(null);
                FakeDa disabledOut = StageOutData(outDisabled, disabledKey);
                disabledOut.Inputs["Enabled"] = false;
                outDisabled.Run(disabledOut);
                SendRequest(server, disabledKey, "sha256:one-way-disabled", Sections());
                StageSlot disabledSlot = WaitSlot(disabledKey, "sha256:one-way-disabled");
                Check("a disabled Stage Out does not answer",
                    !GhLink.StageAnswers(disabledKey), "");
                RetryNoRequest(disabledSlot);
                Check("a disabled Stage Out key is not retried",
                    disabledSlot.ResolveAttempts == 0,
                    "attempts=" + disabledSlot.ResolveAttempts);
                FakeDa disabledIn = StageInData(inForDisabled, disabledKey);
                inForDisabled.Run(disabledIn);
                Check("Stage In owns the status when Stage Out is disabled",
                    disabledSlot.Status == "ok" && disabledSlot.OutStatus == "waiting",
                    "status=" + disabledSlot.Status + " out=" + disabledSlot.OutStatus);
                Quiet(disabledSlot);

                // 3. Param only: the key has a schema, but no stage to answer.
                const string paramKey = "one-way-param";
                paramOnly.Add(null);
                paramOnly.Run(ParamData(paramOnly, paramKey));
                SendRequest(server, paramKey, "sha256:one-way-param", Sections());
                StageSlot paramSlot = WaitSlot(paramKey, "sha256:one-way-param");
                Check("a Param only key has no answering Stage Out",
                    !GhLink.StageAnswers(paramKey), "");
                RetryNoRequest(paramSlot);
                Check("a Param only key is not retried",
                    paramSlot.ResolveAttempts == 0,
                    "attempts=" + paramSlot.ResolveAttempts);
                Check("a Param only request stays waiting without a retry storm",
                    paramSlot.Status == "waiting" && paramSlot.ResolveAttempts == 0,
                    "status=" + paramSlot.Status + " attempts=" + paramSlot.ResolveAttempts);
                Quiet(paramSlot);
            }
            finally
            {
                // Consume any pending request these cases queued so the next
                // case does not inherit their document id.
                if (RequestScheduler.BeginRequestSolveForTest()) RequestScheduler.EndRequestSolveForTest();
                GhLink.Unregister(inOnly);
                GhLink.Unregister(outDisabled);
                GhLink.Unregister(inForDisabled);
                GhLink.Unregister(paramOnly);
            }
        }

        /// <summary>Make a slot look like a request that has waited much longer
        /// than the retry threshold, then run one retry pass.</summary>
        private static void RetryNoRequest(StageSlot slot)
        {
            slot.RequestedAt = DateTime.UtcNow.AddSeconds(-2);
            slot.ResolveAttempts = 0;
            slot.SolveInFlight = false;
            GhLink.RetryStaleSolves();
        }

        // ------------------------------------------------------ removed keys

        /// <summary>A key cleared from its component leaves the published view
        /// at once and is refused with unknown_stage, not kept as a provisional
        /// slot forever. Claiming the key again clears the tombstone.</summary>
        private static void RunRemovedKeyTests(FakeServer server)
        {
            System.Console.WriteLine();
            System.Console.WriteLine("removed keys");

            const string key = "component-removed";
            var component = new StageInHarness();
            try
            {
                component.Add(null);
                component.Run(StageInData(component, key));
                SendRequest(server, key, "sha256:removed-1", Sections());
                StageSlot slot = WaitSlot(key, "sha256:removed-1");
                Check("the claimed key holds a request",
                    slot.Rid == "sha256:removed-1", "rid=" + slot.Rid);
                RequestScheduler.BeginRequestSolveForTest();
                RequestScheduler.EndRequestSolveForTest();

                // Clear the key exactly as SolveInstance does when the Key
                // input is emptied.
                var cleared = new FakeDa(component);
                cleared.Inputs["Key"] = "";
                cleared.Inputs["Enabled"] = true;
                component.Run(cleared);
                Check("clearing the key drops its slot",
                    GhLink.FindSlot(key) == null, "slot still exists");

                SendRequest(server, key, "sha256:removed-2", Sections());
                Dictionary<string, object> refusal = ReadErrorFor(server, key, "sha256:removed-2");
                Check("a request for a removed key is refused",
                    Json.GetString(refusal, "code") == "unknown_stage"
                    && Json.GetString(refusal, "stage") == key
                    && Json.GetString(refusal, "rid") == "sha256:removed-2",
                    "error=" + Json.WriteCanonical(refusal));
                Check("a removed key does not become provisional",
                    GhLink.FindSlot(key) == null, "slot exists");

                // Re-claiming the key makes it live again.
                component.Run(StageInData(component, key));
                SendRequest(server, key, "sha256:removed-3", Sections());
                StageSlot restored = WaitSlot(key, "sha256:removed-3");
                Check("re-claiming a removed key accepts requests",
                    restored.Rid == "sha256:removed-3", "rid=" + restored.Rid);
                Quiet(restored);
                RequestScheduler.BeginRequestSolveForTest();
                RequestScheduler.EndRequestSolveForTest();
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL removed keys: " + ex);
            }
            finally
            {
                GhLink.Unregister(component);
            }
        }

        // --------------------------------------------------------- unit rows

        /// <summary>A placement transform's translation is a length. The wire
        /// is metres; a millimetre document's rows must come out 1000× larger,
        /// and Stage Out must divide them back. Instance geometry was already
        /// scaled in both directions, which is why a metres document hid this.</summary>
        private static void RunUnitTransforms()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("unit transforms");

            var header = new Dictionary<string, object>();
            var frame = DecodedFrame.FromSections(header, new List<Section>
            {
                Section.U32("inst.ref_def", new uint[] { 0 }),
                Section.Floats("inst.transforms", new float[]
                {
                    1, 0, 0, 5,
                    0, 1, 0, 4,
                    0, 0, 1, 3,
                    0, 0, 0, 1,
                }),
            });

            long[] refs;
            List<Transform> transforms;
            bool read = Instances.ReadRows(frame, "", 1000.0, out refs, out transforms);
            bool oneRow = read && refs.Length == 1 && transforms != null && transforms.Count == 1;
            Check("unit rows: a mm document scales the placement",
                oneRow
                && Near(transforms[0][0, 3], 5000) && Near(transforms[0][1, 3], 4000)
                && Near(transforms[0][2, 3], 3000),
                oneRow ? transforms[0].ToString() : "no rows");

            Transform millimetres = oneRow ? transforms[0] : new Transform(1.0);
            float[] wire = Conversion.TransformToWire(millimetres, 1000.0);
            Check("unit rows: Stage Out divides the placement back to metres",
                Near(wire[3], 5) && Near(wire[7], 4) && Near(wire[11], 3),
                wire.Length == 16 ? wire[3] + "," + wire[7] + "," + wire[11] : "bad wire");

            Instances.ReadRows(frame, "", 1.0, out refs, out transforms);
            bool metres = transforms != null && transforms.Count == 1;
            Check("unit rows: a metre document keeps the placement",
                metres && Near(transforms[0][0, 3], 5)
                && Near(transforms[0][1, 3], 4) && Near(transforms[0][2, 3], 3),
                metres ? transforms[0].ToString() : "no rows");
        }

        private static bool Near(double value, double expected)
        {
            double tolerance = Math.Max(1e-5, Math.Abs(expected) * 1e-5);
            return Math.Abs(value - expected) <= tolerance;
        }

        /// <summary>The base object's transform moves Stage In geometry into
        /// the document frame and Stage Out maps it back with a pure managed
        /// inverse (testable without the Rhino kernel).</summary>
        private static void RunBaseTransformTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("base transform round trip");
            var m = new float[]
            {
                0, -2, 0, 5,
                2, 0, 0, 4,
                0, 0, 1, 3,
                0, 0, 0, 1,
            };
            Transform root = Conversion.TransformFromWire(m);
            Transform inverse;
            bool inverted = Conversion.TryInvertAffine(root, out inverse);
            Point3d world = root * new Point3d(1, 0, 0);
            Point3d back = inverse * world;
            Check("affine inverse maps a transformed point back",
                inverted && Near(world.X, 5) && Near(world.Y, 6)
                && Near(back.X, 1) && Near(back.Y, 0) && Near(back.Z, 0),
                inverted ? back.ToString() : "singular");
            Check("identity transform is detected",
                StageObjectCarrier.IsIdentityTransform(Transform.Identity)
                && !StageObjectCarrier.IsIdentityTransform(root), "");
            var singular = new Transform(1.0);
            singular[0, 0] = 0;
            singular[1, 1] = 0;
            Transform ignored;
            Check("singular transform has no inverse",
                !Conversion.TryInvertAffine(singular, out ignored), "");
        }

        /// <summary>GH_Colour channels are direct 0-1 values with no sRGB
        /// transfer in either direction (protocol §5.1).</summary>
        private static void RunAttributeColourTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("attribute colour space");

            var values = new List<IGH_Goo>
            {
                new GH_Colour(System.Drawing.Color.FromArgb(255, 128, 64, 0)),
            };
            string type = AttributeValues.TypeOf(values);
            double[] flat = AttributeValues.Flatten(type, values) as double[];
            Check("attribute colour: GH_Colour flattens to direct 0-1 channels",
                type == "FLOAT_COLOR" && flat != null && flat.Length == 4
                && Math.Abs(flat[0] - 128.0 / 255.0) < 1e-12
                && Math.Abs(flat[1] - 64.0 / 255.0) < 1e-12
                && flat[2] == 0.0 && flat[3] == 1.0,
                flat == null ? "null" : string.Join(",", Array.ConvertAll(flat,
                    v => v.ToString("R", System.Globalization.CultureInfo.InvariantCulture))));

            List<IGH_Goo> back = AttributeValues.ToGoos(
                new double[] { 0.5, 0.25, 0.75, 1.0 }, "FLOAT_COLOR");
            GH_Colour colour = back.Count == 1 ? back[0] as GH_Colour : null;
            Check("attribute colour: ToGoos maps raw channels to 8-bit Color directly",
                colour != null
                && colour.Value.R == 128 && colour.Value.G == 64
                && colour.Value.B == 191 && colour.Value.A == 255,
                colour == null ? "missing" : colour.Value.ToString());
        }

        // ------------------------------------------------------ param visibility

        /// <summary>The Param node hides the optional inputs that carry no
        /// data and have no wire, the same "hide unused" rule as Rhino 8's
        /// native components. A value or a wire keeps an input visible.</summary>
        private static void RunParamVisibilityTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("param input visibility");

            var param = new ParamComponent();
            Check("param starts with every input before placement",
                param.Params.Input.Count == 9, "count=" + param.Params.Input.Count);

            param.ApplyInitialVisibility();
            Check("a new param node hides its unused inputs",
                InputNames(param) == "Key,Label,Type", InputNames(param));

            param.SetInputsCollapsed(false);
            Check("show all restores every input",
                InputNames(param) == "Key,Label,Type,Default,Min,Max,Step,Values,Group",
                InputNames(param));

            SetStringInput(param, "Default", "2.5");
            SetNumberInput(param, "Min", -1.0);
            param.SetInputsCollapsed(true);
            Check("inputs with data stay visible",
                InputNames(param) == "Key,Label,Type,Default,Min", InputNames(param));
            Check("empty optional inputs are hidden",
                FindInput(param, "Max") == null && FindInput(param, "Step") == null,
                InputNames(param));

            ClearStringInput(param, "Default");
            ClearNumberInput(param, "Min");
            param.SetInputsCollapsed(true);
            Check("cleared inputs hide again",
                InputNames(param) == "Key,Label,Type", InputNames(param));

            // A wire keeps an input visible even when it is empty.
            param.SetInputsCollapsed(false);
            var source = new Param_Number();
            IGH_Param maxInput = FindInput(param, "Max");
            maxInput.AddSource(source);
            param.SetInputsCollapsed(true);
            Check("a wired input stays visible",
                FindInput(param, "Max") != null, InputNames(param));
            param.SetInputsCollapsed(false);
            Check("show all still restores the rest",
                param.Params.Input.Count == 9, InputNames(param));

            // A loaded document keeps its saved parameter list; placement must
            // not hide an expanded node.
            var loaded = new ParamComponent();
            loaded.MarkLoaded();
            loaded.ApplyInitialVisibility();
            Check("a loaded document keeps its expanded inputs",
                loaded.Params.Input.Count == 9, InputNames(loaded));
        }

        // ------------------------------------------------------------ lifecycle

        /// <summary>Registration and deregistration are one pair. A removed
        /// Param drops its claim, schema declaration, slot and component entry;
        /// a remaining Stage In still answers. Removing the last component stops
        /// the worker and clears the slots; the next add starts it again.
        ///
        /// The console suite has no Rhino process, so the document is null:
        /// GH_Component's lifecycle hook tolerates it, exactly as
        /// OnPingDocument() returns null throughout these tests.</summary>
        private static void RunLifecycleTests(FakeServer server, StageInHarness stageIn,
                                              StageOutHarness stageOut)
        {
            System.Console.WriteLine();
            System.Console.WriteLine("component lifecycle");

            // The earlier cases registered these two directly; start from an
            // empty registry so the counts below describe only this case.
            GhLink.Unregister(stageIn);
            GhLink.Unregister(stageOut);
            Check("the last earlier unregister leaves an empty registry",
                GhLink.ComponentCount == 0 && GhLink.ClaimCount == 0 && !GhLink.Running,
                "components=" + GhLink.ComponentCount + " claims=" + GhLink.ClaimCount
                + " running=" + GhLink.Running);

            const string inKey = "lifecycle-in";
            const string outKey = "lifecycle-out";
            const string paramKey = "lifecycle-param";

            var inComponent = new StageInHarness();
            var outComponent = new StageOutHarness();
            // The last unregister stopped the worker; the next register starts a
            // fresh connection, so the scripted server accepts it again.
            server.ResetClient();
            inComponent.Add(null);
            outComponent.Add(null);
            server.Accept();
            ReadUntil(server, "hello");
            Check("AddedToDocument registers each stage component once",
                GhLink.ComponentCount == 2, "components=" + GhLink.ComponentCount);

            GhLink.Note("lifecycle note");
            inComponent.ClearRuntimeMessages();
            inComponent.Run(StageInData(inComponent, inKey));
            Check("the base drains link notes into runtime remarks",
                RuntimeText(inComponent, GH_RuntimeMessageLevel.Remark).Contains("lifecycle note"),
                RuntimeText(inComponent, GH_RuntimeMessageLevel.Remark));
            outComponent.Run(StageOutData(outComponent, outKey));
            Check("each stage component publishes one claim",
                GhLink.ClaimCount == 2, "claims=" + GhLink.ClaimCount);

            var param = new ParamHarness();
            param.Add(null);
            Check("adding a Param registers it",
                GhLink.ComponentCount == 3, "components=" + GhLink.ComponentCount);
            param.Run(ParamData(param, paramKey));
            Check("the Param publishes its declaration",
                GhLink.ClaimCount == 3 && GhLink.StageParamCount(paramKey) == 1,
                "claims=" + GhLink.ClaimCount + " params=" + GhLink.StageParamCount(paramKey));

            param.Remove(null);
            Check("removing the Param drops its component entry",
                GhLink.ComponentCount == 2, "components=" + GhLink.ComponentCount);
            Check("removing the Param drops its claim",
                GhLink.ClaimCount == 2, "claims=" + GhLink.ClaimCount);
            Check("removing the Param drops its schema declaration",
                GhLink.StageParamCount(paramKey) == 0,
                "params=" + GhLink.StageParamCount(paramKey));
            Check("removing the Param drops its slot",
                GhLink.FindSlot(paramKey) == null, "slot still exists");

            // A late publish from the removed component must not resurrect a
            // claim nothing can serve or remove. PublishParam is the exact path
            // SolveInstance uses; no slot is involved here.
            var stale = new Dictionary<string, object>();
            stale["id"] = Guid.NewGuid().ToString();
            stale["label"] = "late";
            stale["type"] = "float";
            stale["default"] = 1.0;
            stale["values"] = new List<object>();
            GhLink.PublishParam(param, paramKey, stale);
            Check("a late publish from a removed component leaves no claim",
                GhLink.ClaimCount == 2 && GhLink.StageParamCount(paramKey) == 0,
                "claims=" + GhLink.ClaimCount + " params=" + GhLink.StageParamCount(paramKey));

            // The remaining Stage In still works after the Param goes.
            const string inRid = "sha256:lifecycle-in";
            SendRequest(server, inKey, inRid, new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 1 }),
            });
            StageSlot inSlot = WaitSlot(inKey, inRid);
            FakeDa inDa = StageInData(inComponent, inKey);
            inComponent.Run(inDa);
            Check("the remaining Stage In still answers",
                Output(inDa, "Status") == "ok", "status=" + Output(inDa, "Status"));
            Quiet(inSlot);

            outComponent.Remove(null);
            Check("removing a Stage Out leaves the other component registered",
                GhLink.ComponentCount == 1 && GhLink.ClaimCount == 1,
                "components=" + GhLink.ComponentCount + " claims=" + GhLink.ClaimCount);
            Check("removing a Stage Out clears its slot",
                GhLink.FindSlot(outKey) == null, "slot still exists");

            inComponent.Remove(null);
            Check("removing the last component clears the registry",
                GhLink.ComponentCount == 0 && GhLink.ClaimCount == 0,
                "components=" + GhLink.ComponentCount + " claims=" + GhLink.ClaimCount);
            Check("removing the last component clears its slot",
                GhLink.FindSlot(inKey) == null, "slot still exists");
            Check("removing the last component stops the worker",
                !GhLink.Running && !GhLink.Connected,
                "running=" + GhLink.Running + " connected=" + GhLink.Connected);

            // The next add starts a fresh worker and can claim again.
            server.ResetClient();
            var restarted = new StageInHarness();
            restarted.Add(null);
            Check("a later add restarts the worker",
                GhLink.ComponentCount == 1 && GhLink.Running,
                "components=" + GhLink.ComponentCount + " running=" + GhLink.Running);
            server.Accept();
            ReadUntil(server, "hello");

            const string restartKey = "lifecycle-restart";
            const string restartRid = "sha256:lifecycle-restart";
            SendRequest(server, restartKey, restartRid, new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 1 }),
            });
            StageSlot restartSlot = WaitSlot(restartKey, restartRid);
            FakeDa restartDa = StageInData(restarted, restartKey);
            restarted.Run(restartDa);
            Check("the restarted component answers and claims again",
                Output(restartDa, "Status") == "ok" && GhLink.ClaimCount == 1,
                "status=" + Output(restartDa, "Status") + " claims=" + GhLink.ClaimCount);
            Quiet(restartSlot);

            // The original defect: a Param removed while it is the last
            // component must still unregister and stop the worker.
            restarted.Remove(null);
            const string lastParamKey = "lifecycle-param-last";
            var lastParam = new ParamHarness();
            lastParam.Add(null);
            lastParam.Run(ParamData(lastParam, lastParamKey));
            Check("a Param can be the only registered component",
                GhLink.ComponentCount == 1 && GhLink.StageParamCount(lastParamKey) == 1,
                "components=" + GhLink.ComponentCount
                + " params=" + GhLink.StageParamCount(lastParamKey));
            lastParam.Remove(null);
            Check("a removed last Param leaves nothing behind",
                GhLink.ComponentCount == 0 && GhLink.ClaimCount == 0
                && GhLink.StageParamCount(lastParamKey) == 0
                && GhLink.FindSlot(lastParamKey) == null && !GhLink.Running,
                "components=" + GhLink.ComponentCount + " claims=" + GhLink.ClaimCount
                + " params=" + GhLink.StageParamCount(lastParamKey)
                + " slot=" + (GhLink.FindSlot(lastParamKey) == null ? "gone" : "present")
                + " running=" + GhLink.Running);
        }

        /// <summary>A Param with non-finite Min/Max/Step must still publish:
        /// the declaration carries null bounds and the default step, the
        /// component warns, a later finite bound updates the schema, and a raw
        /// PublishParam declaration is sanitised at the ingress.</summary>
        private static void RunParamNonFiniteTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("param non-finite bounds");
            var server = new FakeServer();
            var stage = new StageInHarness();
            var param = new ParamHarness();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                stage.Add(null);
                server.Accept();
                ReadUntil(server, "hello");

                const string key = "param-nonfinite";
                GhLink.PublishStageIn(stage, key, true);
                param.Add(null);
                param.SetInputsCollapsed(false);

                var da = new FakeDa(param);
                da.Inputs["Key"] = key;
                da.Inputs["Label"] = "Radius";
                da.Inputs["Type"] = 0;
                da.Inputs["Default"] = "2.5";
                da.Inputs["Min"] = double.NaN;
                da.Inputs["Max"] = double.PositiveInfinity;
                da.Inputs["Step"] = double.NegativeInfinity;
                param.ClearRuntimeMessages();
                param.Run(da);

                Check("a Param with non-finite bounds publishes without throwing",
                    OutputValue(da, "Value") is double
                    && (double)OutputValue(da, "Value") == 2.5,
                    "value=" + OutputValue(da, "Value"));
                string warning = RuntimeText(param, GH_RuntimeMessageLevel.Warning);
                Check("a Param warns about non-finite Min/Max/Step",
                    warning.IndexOf("finite", StringComparison.OrdinalIgnoreCase) >= 0,
                    warning);

                Dictionary<string, object> hello = ReadUntil(server, "hello");
                Check("hello still publishes with the non-finite Param",
                    FindStage(hello, key) != null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));
                Dictionary<string, object> schema = ReadSchemaFor(server, key);
                var paramList = (List<object>)Json.Get(schema, "params");
                var first = paramList != null && paramList.Count == 1
                    ? paramList[0] as Dictionary<string, object> : null;
                Check("schema neutralises non-finite bounds and default step",
                    first != null && first.ContainsKey("min")
                    && first.ContainsKey("max")
                    && first["min"] == null && first["max"] == null
                    && first["step"] is double
                    && (double)first["step"] == ParamValues.DefaultStep
                    && first["default"] is double
                    && (double)first["default"] == 2.5,
                    "schema=" + Json.WriteCanonical(schema));

                var validDa = new FakeDa(param);
                validDa.Inputs["Key"] = key;
                validDa.Inputs["Label"] = "Radius";
                validDa.Inputs["Type"] = 0;
                validDa.Inputs["Default"] = "2.5";
                validDa.Inputs["Min"] = 0.0;
                validDa.Inputs["Max"] = 10.0;
                validDa.Inputs["Step"] = 0.5;
                param.ClearRuntimeMessages();
                param.Run(validDa);
                Check("a valid bound run has no non-finite warning",
                    RuntimeText(param, GH_RuntimeMessageLevel.Warning) == "",
                    RuntimeText(param, GH_RuntimeMessageLevel.Warning));
                schema = ReadSchemaFor(server, key);
                paramList = (List<object>)Json.Get(schema, "params");
                first = paramList != null && paramList.Count == 1
                    ? paramList[0] as Dictionary<string, object> : null;
                Check("a subsequent valid bound updates the schema",
                    first != null
                    && first["min"] is double && (double)first["min"] == 0.0
                    && first["max"] is double && (double)first["max"] == 10.0
                    && first["step"] is double && (double)first["step"] == 0.5,
                    "schema=" + Json.WriteCanonical(schema));

                // The ingress itself sanitises a caller's raw declaration and
                // leaves that caller's dictionary untouched.
                const string rawKey = "param-raw-nonfinite";
                var raw = new Dictionary<string, object>();
                raw["id"] = "raw-p";
                raw["label"] = "Raw";
                raw["type"] = "float";
                raw["default"] = double.NaN;
                raw["min"] = double.NaN;
                raw["max"] = double.NegativeInfinity;
                raw["step"] = double.PositiveInfinity;
                raw["values"] = new List<object>();
                raw["group"] = "";
                GhLink.PublishParam(param, rawKey, raw);
                GhLink.Publish(null);
                schema = ReadSchemaFor(server, rawKey);
                paramList = (List<object>)Json.Get(schema, "params");
                first = paramList != null && paramList.Count == 1
                    ? paramList[0] as Dictionary<string, object> : null;
                Check("raw PublishParam is sanitised at ingress",
                    first != null && first["min"] == null && first["max"] == null
                    && first["step"] is double
                    && (double)first["step"] == ParamValues.DefaultStep
                    && first["default"] is double
                    && (double)first["default"] == 0.0,
                    "schema=" + Json.WriteCanonical(schema));
                Check("ingress sanitisation does not mutate the caller declaration",
                    double.IsNaN((double)raw["min"])
                    && double.IsNegativeInfinity((double)raw["max"])
                    && double.IsPositiveInfinity((double)raw["step"])
                    && double.IsNaN((double)raw["default"]),
                    "raw declaration changed");
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL param non-finite bounds: " + ex);
            }
            finally
            {
                GhLink.Unregister(param);
                GhLink.Unregister(stage);
                GhLink.Stop();
                server.Dispose();
            }
        }

        /// <summary>hello advertises effective enabled capabilities, not raw
        /// component presence. Toggling a Stage Out/In Enabled input must
        /// republish hello with the flipped has_stage_out/has_stage_in value;
        /// a disabled Stage Out cannot answer and a disabled Stage In is
        /// generator-shaped, while a key with any enabled half stays enabled.</summary>
        private static void RunEffectiveCapabilityTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("enabled stage capabilities");
            var server = new FakeServer();
            var outComponent = new StageOutHarness();
            var inComponent = new StageInHarness();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                outComponent.Add(null);
                inComponent.Add(null);
                server.Accept();
                ReadUntil(server, "hello");

                const string key = "enabled-caps";

                FakeDa outDa = StageOutData(outComponent, key);
                outComponent.Run(outDa);
                Dictionary<string, object> hello = ReadUntil(server, "hello");
                Dictionary<string, object> row = FindStage(hello, key);
                Check("an enabled Stage Out advertises has_stage_out",
                    row != null
                    && Json.Get(row, "has_stage_out") is bool
                    && (bool)Json.Get(row, "has_stage_out")
                    && Json.Get(row, "has_stage_in") is bool
                    && !(bool)Json.Get(row, "has_stage_in")
                    && (bool)Json.Get(row, "enabled"),
                    "row=" + (row == null ? "(none)" : Json.WriteCanonical(row)));

                outDa = StageOutData(outComponent, key);
                outDa.Inputs["Enabled"] = false;
                outComponent.Run(outDa);
                hello = ReadUntil(server, "hello");
                row = FindStage(hello, key);
                Check("disabling Stage Out flips has_stage_out and republishes hello",
                    row != null
                    && Json.Get(row, "has_stage_out") is bool
                    && !(bool)Json.Get(row, "has_stage_out")
                    && Json.Get(row, "has_stage_in") is bool
                    && !(bool)Json.Get(row, "has_stage_in")
                    && !(bool)Json.Get(row, "enabled")
                    && !GhLink.StageAnswers(key),
                    "row=" + (row == null ? "(none)" : Json.WriteCanonical(row))
                    + " answers=" + GhLink.StageAnswers(key));

                // A Stage In on the disabled-Out key still receives geometry,
                // so the stage is listed enabled but remains one-way.
                FakeDa inDa = StageInData(inComponent, key);
                inComponent.Run(inDa);
                hello = ReadUntil(server, "hello");
                row = FindStage(hello, key);
                Check("a disabled Stage Out stays one-way beside an enabled Stage In",
                    row != null
                    && Json.Get(row, "has_stage_in") is bool
                    && (bool)Json.Get(row, "has_stage_in")
                    && Json.Get(row, "has_stage_out") is bool
                    && !(bool)Json.Get(row, "has_stage_out")
                    && (bool)Json.Get(row, "enabled")
                    && !GhLink.StageAnswers(key),
                    "row=" + (row == null ? "(none)" : Json.WriteCanonical(row))
                    + " answers=" + GhLink.StageAnswers(key));

                inDa = StageInData(inComponent, key);
                inDa.Inputs["Enabled"] = false;
                inComponent.Run(inDa);
                hello = ReadUntil(server, "hello");
                row = FindStage(hello, key);
                Check("disabling Stage In flips has_stage_in and republishes hello",
                    row != null
                    && Json.Get(row, "has_stage_in") is bool
                    && !(bool)Json.Get(row, "has_stage_in")
                    && Json.Get(row, "has_stage_out") is bool
                    && !(bool)Json.Get(row, "has_stage_out")
                    && !(bool)Json.Get(row, "enabled"),
                    "row=" + (row == null ? "(none)" : Json.WriteCanonical(row)));

                outDa = StageOutData(outComponent, key);
                outComponent.Run(outDa);
                hello = ReadUntil(server, "hello");
                row = FindStage(hello, key);
                Check("re-enabling Stage Out restores has_stage_out and republishes",
                    row != null
                    && Json.Get(row, "has_stage_out") is bool
                    && (bool)Json.Get(row, "has_stage_out")
                    && Json.Get(row, "has_stage_in") is bool
                    && !(bool)Json.Get(row, "has_stage_in")
                    && (bool)Json.Get(row, "enabled")
                    && GhLink.StageAnswers(key),
                    "row=" + (row == null ? "(none)" : Json.WriteCanonical(row))
                    + " answers=" + GhLink.StageAnswers(key));

                inDa = StageInData(inComponent, key);
                inComponent.Run(inDa);
                hello = ReadUntil(server, "hello");
                row = FindStage(hello, key);
                Check("re-enabling Stage In restores has_stage_in",
                    row != null
                    && Json.Get(row, "has_stage_in") is bool
                    && (bool)Json.Get(row, "has_stage_in")
                    && Json.Get(row, "has_stage_out") is bool
                    && (bool)Json.Get(row, "has_stage_out")
                    && (bool)Json.Get(row, "enabled"),
                    "row=" + (row == null ? "(none)" : Json.WriteCanonical(row)));
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL enabled stage capabilities: " + ex);
            }
            finally
            {
                GhLink.Unregister(inComponent);
                GhLink.Unregister(outComponent);
                GhLink.Stop();
                server.Dispose();
            }
        }

        private static Dictionary<string, object> ReadSchemaFor(FakeServer server, string stage)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                bool closed;
                byte[] frame = server.TryReadFrame(300, out closed);
                if (frame == null)
                {
                    if (closed) break;
                    continue;
                }
                DecodedFrame decoded = FrameCodec.Decode(frame);
                if (Json.GetString(decoded.Header, "type") == "schema"
                    && Json.GetString(decoded.Header, "stage") == stage)
                    return decoded.Header;
            }
            throw new Exception("timed out waiting for a schema for " + stage);
        }

        private static FakeDa StageInData(StageInHarness component, string key)
        {
            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Enabled"] = true;
            return da;
        }

        private static FakeDa StageOutData(StageOutHarness component, string key)
        {
            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Enabled"] = true;
            da.Inputs["Geometry"] = new List<IGH_Goo>();
            return da;
        }

        private static FakeDa ParamData(ParamHarness component, string key)
        {
            var da = new FakeDa(component);
            da.Inputs["Key"] = key;
            da.Inputs["Label"] = "Radius";
            da.Inputs["Type"] = 0;
            return da;
        }

        // ------------------------------------------------------ document scope

        /// <summary>Ownership is per document: a request for one document's
        /// key fills and pins only that document's slot, a key two documents
        /// claim is a strict conflict with no hello row, no schema and no
        /// answer, and removing one claimant restores the survivor. The
        /// console has no Rhino process, so documents are represented by their
        /// stable ids (the identity a real GH_Document would supply).</summary>
        private static void RunDocumentIsolationTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("document isolation");

            var server = new FakeServer();
            var docA = new Guid("11111111-1111-4111-8111-111111111111");
            var docB = new Guid("22222222-2222-4222-8222-222222222222");
            var docC = new Guid("33333333-3333-4333-8333-333333333333");
            var docD = new Guid("44444444-4444-4444-8444-444444444444");
            var docE = new Guid("55555555-5555-4555-8555-555555555555");
            var docF = new Guid("66666666-6666-4666-8666-666666666666");

            var inA = new StageInHarness();
            var outA = new StageOutHarness();
            var inB = new StageInHarness();
            var outB = new StageOutHarness();
            var outC = new StageOutHarness();
            var paramC = new ParamHarness();
            var outD = new StageOutHarness();
            var paramD = new ParamHarness();
            var outE1 = new StageOutHarness();
            var outE2 = new StageOutHarness();
            var paramE = new ParamHarness();
            var outF = new StageOutHarness();
            var outF2 = new StageOutHarness();
            var outG = new StageOutHarness();
            var outH = new StageOutHarness();

            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");

                // Two documents with different keys publish and solve apart.
                StageRegistry.RegisterInDocumentForTest(inA, docA);
                StageRegistry.RegisterInDocumentForTest(outA, docA);
                StageRegistry.RegisterInDocumentForTest(inB, docB);
                StageRegistry.RegisterInDocumentForTest(outB, docB);
                Check("each document has its own registration",
                    GhLink.DocumentCount == 2, "documents=" + GhLink.DocumentCount);
                GhLink.PublishStageIn(inA, "doc-a", true);
                GhLink.PublishStageOut(outA, "doc-a", true);
                GhLink.PublishStageIn(inB, "doc-b", true);
                GhLink.PublishStageOut(outB, "doc-b", true);
                GhLink.Publish(null);
                Dictionary<string, object> hello = ReadUntil(server, "hello");
                Check("two documents publish their own keys",
                    FindStage(hello, "doc-a") != null && FindStage(hello, "doc-b") != null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));

                SendRequest(server, "doc-a", "sha256:doc-a", Sections());
                StageSlot slotA = WaitSlotIn(docA, "doc-a", "sha256:doc-a");
                Check("a request fills the owning document's slot",
                    slotA != null && slotA.Rid == "sha256:doc-a",
                    "rid=" + (slotA == null ? "(none)" : slotA.Rid));
                Check("a request creates no slot in the other document",
                    GhLink.FindSlot(docB, "doc-a") == null, "slot exists");
                Guid requested;
                Check("the request solve names the owning document",
                    RequestScheduler.BeginRequestSolveForTest(out requested) && requested == docA,
                    "document=" + requested);
                Check("only the requested document's key is request-driven",
                    GhLink.IsRequestDriven("doc-a") && !GhLink.IsRequestDriven("doc-b"), "");
                Quiet(slotA);
                RequestScheduler.EndRequestSolveForTest();

                // The same key in two documents is a strict conflict.
                StageRegistry.RegisterInDocumentForTest(outC, docC);
                StageRegistry.RegisterInDocumentForTest(paramC, docC);
                StageRegistry.RegisterInDocumentForTest(outD, docD);
                StageRegistry.RegisterInDocumentForTest(paramD, docD);
                GhLink.PublishStageOut(outC, "doc-dup", true);
                GhLink.PublishParam(paramC, "doc-dup", ParamDeclaration("c"));
                GhLink.Publish(null);
                hello = ReadHello(server, "doc-dup", true);
                Check("one document can publish the key before the conflict",
                    hello != null, "no hello");
                GhLink.PublishStageOut(outD, "doc-dup", true);
                GhLink.PublishParam(paramD, "doc-dup", ParamDeclaration("d"));
                Check("two documents on one key are a strict conflict",
                    GhLink.IsStageConflicted("doc-dup")
                    && GhLink.StageConflict("doc-dup").IndexOf("duplicate stage key",
                        StringComparison.Ordinal) >= 0,
                    GhLink.StageConflict("doc-dup"));
                Check("a conflicted key has no schema declaration",
                    GhLink.StageParamCount("doc-dup") == 0,
                    "params=" + GhLink.StageParamCount("doc-dup"));

                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                Check("a conflicted key is withheld from hello",
                    FindStage(hello, "doc-dup") == null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));

                SendRequest(server, "doc-dup", "sha256:doc-dup", Sections());
                Dictionary<string, object> duplicate = ReadUntil(server, "error");
                Check("a request for a conflicted key is refused",
                    Json.GetString(duplicate, "code") == "duplicate_stage"
                    && Json.GetString(duplicate, "stage") == "doc-dup",
                    "error=" + Json.WriteCanonical(duplicate));
                Check("the conflict names both documents",
                    Json.GetString(duplicate, "message") != null
                    && Json.GetString(duplicate, "message").IndexOf("claimed by",
                        StringComparison.Ordinal) >= 0,
                    Json.GetString(duplicate, "message"));
                Check("a conflicted request touches neither document's slot",
                    GhLink.FindSlot(docC, "doc-dup") == null
                    && GhLink.FindSlot(docD, "doc-dup") == null, "slot exists");

                // A component on a conflicted key reports the duplication and
                // sends no response.
                outC.ClearRuntimeMessages();
                FakeDa duplicateDa = StageOutData(outC, "doc-dup");
                duplicateDa.Inputs["Geometry"] = new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
                outC.Run(duplicateDa);
                Check("a conflicted Stage Out explains the duplicate",
                    RuntimeText(outC, GH_RuntimeMessageLevel.Error).IndexOf("duplicate stage key",
                        StringComparison.Ordinal) >= 0,
                    RuntimeText(outC, GH_RuntimeMessageLevel.Error));
                Check("a conflicted Stage Out emits no response",
                    !(bool)OutputValue(duplicateDa, "Sent")
                    && NoFrameOfType(server, "response", 400), "");

                // Removing one duplicate document restores the survivor's stage
                // and schema.
                GhLink.Unregister(outD);
                GhLink.Unregister(paramD);
                Check("removing one claimant clears the conflict",
                    !GhLink.IsStageConflicted("doc-dup") && GhLink.ConflictCount == 0,
                    "conflicts=" + GhLink.ConflictCount);
                Check("the survivor's schema is restored",
                    GhLink.StageParamCount("doc-dup") == 1,
                    "params=" + GhLink.StageParamCount("doc-dup"));
                hello = ReadHello(server, "doc-dup", true);
                Check("the survivor's stage is republished",
                    hello != null && FindStage(hello, "doc-dup") != null,
                    hello == null ? "no hello" : Json.WriteCanonical(Json.Get(hello, "stages")));
                Dictionary<string, object> restoredSchema = ReadUntil(server, "schema");
                Check("the survivor's schema is republished alone",
                    Json.GetString(restoredSchema, "stage") == "doc-dup"
                    && ((List<object>)Json.Get(restoredSchema, "params")).Count == 1,
                    "schema=" + Json.WriteCanonical(restoredSchema));

                SendRequest(server, "doc-dup", "sha256:doc-dup-2", Sections());
                StageSlot survivor = WaitSlotIn(docC, "doc-dup", "sha256:doc-dup-2");
                Check("the survivor answers its own request",
                    survivor != null && GhLink.FindSlot(docD, "doc-dup") == null,
                    survivor == null ? "no slot" : "rid=" + survivor.Rid);
                FakeDa survivorDa = StageOutData(outC, "doc-dup");
                survivorDa.Inputs["Geometry"] = new List<IGH_Goo> { new GH_Point(new Point3d(0, 0, 0)) };
                Check("the survivor starts a request batch",
                    RequestScheduler.BeginRequestSolveForTest(), "");
                outC.Run(survivorDa);
                Dictionary<string, object> answer = ReadUntil(server, "response");
                Check("the survivor's answer carries the request",
                    Json.GetString(answer, "stage") == "doc-dup"
                    && Json.GetString(answer, "rid") == "sha256:doc-dup-2",
                    "response=" + Json.WriteCanonical(answer));
                Quiet(survivor);
                RequestScheduler.EndRequestSolveForTest();

                // If the earlier owner leaves, the later claimant becomes the
                // owner with a fresh slot: it must not inherit the departed
                // document's held frame.
                var docG = new Guid("77777777-7777-4777-8777-777777777777");
                var docH = new Guid("88888888-8888-4888-8888-888888888888");
                StageRegistry.RegisterInDocumentForTest(outG, docG);
                GhLink.PublishStageOut(outG, "doc-owner-drop", true);
                GhLink.Publish(null);
                ReadHello(server, "doc-owner-drop", true);
                SendRequest(server, "doc-owner-drop", "sha256:owner-g", Sections());
                StageSlot oldOwner = WaitSlotIn(docG, "doc-owner-drop", "sha256:owner-g");
                Check("the first owner holds its own frame",
                    oldOwner != null && oldOwner.Frame.GeometryHash == "sha256:hash-sha256:owner-g",
                    oldOwner == null ? "no slot" : oldOwner.Frame.GeometryHash);

                StageRegistry.RegisterInDocumentForTest(outH, docH);
                GhLink.PublishStageOut(outH, "doc-owner-drop", true);
                Check("the later claimant creates a conflict",
                    GhLink.IsStageConflicted("doc-owner-drop"), GhLink.StageConflict("doc-owner-drop"));
                GhLink.Unregister(outG);
                Check("the later claimant becomes the owner when the first leaves",
                    !GhLink.IsStageConflicted("doc-owner-drop")
                    && GhLink.FindSlot(docG, "doc-owner-drop") == null
                    && GhLink.FindSlot(docH, "doc-owner-drop") == null,
                    "conflict=" + GhLink.StageConflict("doc-owner-drop"));

                SendRequest(server, "doc-owner-drop", "sha256:owner-h", Sections());
                StageSlot newOwner = WaitSlotIn(docH, "doc-owner-drop", "sha256:owner-h");
                Check("the surviving owner answers with its own fresh frame",
                    newOwner != null && newOwner.Frame.GeometryHash == "sha256:hash-sha256:owner-h"
                    && GhLink.FindSlot(docG, "doc-owner-drop") == null,
                    newOwner == null ? "no slot" : newOwner.Frame.GeometryHash);
                Guid newOwnerDocument;
                Check("the surviving owner's request is routed to it",
                    RequestScheduler.BeginRequestSolveForTest(out newOwnerDocument)
                    && newOwnerDocument == docH, "document=" + newOwnerDocument);
                Quiet(newOwner);
                RequestScheduler.EndRequestSolveForTest();
                GhLink.Unregister(outH);

                // Duplicate roles within one document stay a strict conflict:
                // hello/schema must not keep the last writer's values.
                StageRegistry.RegisterInDocumentForTest(outE1, docE);
                StageRegistry.RegisterInDocumentForTest(outE2, docE);
                StageRegistry.RegisterInDocumentForTest(paramE, docE);
                GhLink.PublishStageOut(outE1, "doc-local-dup", true);
                GhLink.PublishParam(paramE, "doc-local-dup", ParamDeclaration("e"));
                GhLink.Publish(null);
                hello = ReadHello(server, "doc-local-dup", true);
                Check("one Stage Out can publish the key before the duplicate",
                    hello != null, "no hello");
                GhLink.PublishStageOut(outE2, "doc-local-dup", false);
                Check("duplicate Stage Outs in one document are a strict conflict",
                    GhLink.IsStageConflicted("doc-local-dup")
                    && GhLink.StageParamCount("doc-local-dup") == 0,
                    GhLink.StageConflict("doc-local-dup"));
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                Check("an in-document duplicate is withheld from hello",
                    FindStage(hello, "doc-local-dup") == null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));

                GhLink.Unregister(outE2);
                Check("removing the duplicate role clears the local conflict",
                    !GhLink.IsStageConflicted("doc-local-dup")
                    && GhLink.StageParamCount("doc-local-dup") == 1,
                    "conflict=" + GhLink.StageConflict("doc-local-dup")
                    + " params=" + GhLink.StageParamCount("doc-local-dup"));
                hello = ReadHello(server, "doc-local-dup", true);
                Dictionary<string, object> survivorRow = hello == null ? null : FindStage(hello, "doc-local-dup");
                Check("the remaining Stage Out republishes its stage",
                    survivorRow != null, hello == null ? "no hello" : Json.WriteCanonical(Json.Get(hello, "stages")));
                Check("the survivor restores its own enabled value",
                    survivorRow != null && (bool)Json.Get(survivorRow, "enabled"),
                    survivorRow == null ? "no row" : Json.WriteCanonical(survivorRow));

                // Removal removes the document's ownership; re-adding a
                // component recomputes it from the live claims.
                StageRegistry.RegisterInDocumentForTest(outF, docF);
                GhLink.PublishStageOut(outF, "doc-readd", true);
                GhLink.Publish(null);
                hello = ReadHello(server, "doc-readd", true);
                Check("a new document claims its key", hello != null, "no hello");

                GhLink.Unregister(outF);
                hello = ReadHello(server, "doc-readd", false);
                Check("removing the last component releases the key",
                    hello != null && FindStage(hello, "doc-readd") == null,
                    hello == null ? "no hello" : Json.WriteCanonical(Json.Get(hello, "stages")));

                StageRegistry.RegisterInDocumentForTest(outF2, docF);
                GhLink.PublishStageOut(outF2, "doc-readd", true);
                GhLink.Publish(null);
                hello = ReadHello(server, "doc-readd", true);
                Check("re-adding the component reclaims the key",
                    hello != null && FindStage(hello, "doc-readd") != null,
                    hello == null ? "no hello" : Json.WriteCanonical(Json.Get(hello, "stages")));
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL document isolation: " + ex);
            }
            finally
            {
                GhLink.Unregister(outA);
                GhLink.Unregister(inA);
                GhLink.Unregister(outB);
                GhLink.Unregister(inB);
                GhLink.Unregister(outC);
                GhLink.Unregister(paramC);
                GhLink.Unregister(outE1);
                GhLink.Unregister(outE2);
                GhLink.Unregister(paramE);
                GhLink.Unregister(outF);
                GhLink.Unregister(outF2);
                GhLink.Unregister(outG);
                GhLink.Unregister(outH);
                GhLink.Stop();
                server.Dispose();
            }
        }

        /// <summary>Read migration handles arbitrary inserted declarations,
        /// keeps saved parameter IDs/data, and gives new parameters the current
        /// declaration metadata and default data. Dynamic Param lists keep
        /// their saved optional visibility state.</summary>
        private static void RunComponentMigrationTests()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("component Read migration");

            var legacy = new LegacyMigrationComponent();
            ((Param_String)legacy.Params.Input[0]).PersistentData.Append(new GH_String("kept"));
            ((Param_Number)legacy.Params.Input[1]).PersistentData.Append(new GH_Number(7.0));
            Guid firstId = legacy.Params.Input[0].InstanceGuid;
            Guid lastId = legacy.Params.Input[1].InstanceGuid;
            Guid resultId = legacy.Params.Output[0].InstanceGuid;
            var archive = new GH_Archive();
            Check("migration archive serializes", archive.AppendObject(legacy, "Component"), "");

            var current = new CurrentMigrationComponent();
            Check("migration archive reads",
                archive.ExtractObject(current, "Component"), "");
            Check("migration emits no archive corrupt note",
                archive.MessageCount() == 0, "messages=" + archive.MessageCount());
            Check("migration inserts the new input in declaration order",
                InputNames(current) == "First,Middle,Last", InputNames(current));
            Check("migration keeps saved input IDs and data",
                current.Params.Input[0].InstanceGuid == firstId
                && current.Params.Input[2].InstanceGuid == lastId
                && PersistentText(current.Params.Input[0]) == "kept"
                && PersistentText(current.Params.Input[2]) == "7",
                "first=" + PersistentText(current.Params.Input[0])
                + " last=" + PersistentText(current.Params.Input[2]));
            IGH_Param middle = current.Params.Input[1];
            Check("migrated input carries its declaration default",
                middle is Param_Number && middle.Optional
                && PersistentText(middle) == "5.5"
                && middle.NickName == "M",
                middle.GetType().Name + " optional=" + middle.Optional
                + " default=" + PersistentText(middle));
            var outputs = new List<string>();
            foreach (IGH_Param output in current.Params.Output) outputs.Add(output.Name);
            Check("migration appends the new output",
                string.Join(",", outputs.ToArray()) == "Result,Extra"
                && current.Params.Output[0].InstanceGuid == resultId
                && current.Params.Output[1] is Param_String
                && current.Params.Output[1].Access == GH_ParamAccess.list,
                string.Join(",", outputs.ToArray()));

            // Saving the migrated component and reading it again must preserve
            // every declaration (including the new ones) and their saved IDs.
            Guid newInputId = current.Params.Input[1].InstanceGuid;
            Guid newOutputId = current.Params.Output[1].InstanceGuid;
            var saved = new GH_Archive();
            Check("migrated component serializes", saved.AppendObject(current, "Component"), "");
            var again = new CurrentMigrationComponent();
            Check("migrated component reads again", saved.ExtractObject(again, "Component"), "");
            Check("migrated parameters round-trip with their IDs",
                InputNames(again) == "First,Middle,Last"
                && again.Params.Input[1].InstanceGuid == newInputId
                && again.Params.Output[1].InstanceGuid == newOutputId
                && PersistentText(again.Params.Input[0]) == "kept"
                && PersistentText(again.Params.Input[2]) == "7", "");

            // Param's optional inputs are saved visibility state. Reconciling a
            // collapsed old list restores only the fixed Key/Label/Type prefix,
            // while a loaded expanded list stays expanded.
            var collapsed = new ParamHarness();
            for (int i = collapsed.Params.Input.Count - 1; i >= 3; i--)
                collapsed.Params.UnregisterInputParameter(collapsed.Params.Input[i], false);
            collapsed.Params.UnregisterInputParameter(collapsed.Params.Input[2], false);
            ((Param_String)collapsed.Params.Input[0]).PersistentData.Clear();
            ((Param_String)collapsed.Params.Input[0]).PersistentData.Append(new GH_String("param-key"));
            collapsed.Reconcile();
            Check("Param migration restores only fixed inputs",
                InputNames(collapsed) == "Key,Label,Type", InputNames(collapsed));
            Check("Param migration preserves saved fixed data and declaration default",
                PersistentText(collapsed.Params.Input[0]) == "param-key"
                && collapsed.Params.Input[2] is Param_Integer
                && PersistentText(collapsed.Params.Input[2]) == "0",
                PersistentText(collapsed.Params.Input[0]) + "/"
                + PersistentText(collapsed.Params.Input[2]));
            var expanded = new ParamHarness();
            expanded.Reconcile();
            Check("Param migration keeps an expanded saved list",
                expanded.Params.Input.Count == 9
                && InputNames(expanded) == "Key,Label,Type,Default,Min,Max,Step,Values,Group",
                InputNames(expanded));
        }

        private static string PersistentText(IGH_Param param)
        {
            var text = param as Param_String;
            if (text != null && text.PersistentDataCount > 0)
                return text.PersistentData.get_FirstItem(false).ScriptVariable().ToString();
            var number = param as Param_Number;
            if (number != null && number.PersistentDataCount > 0)
                return number.PersistentData.get_FirstItem(false).ScriptVariable().ToString();
            var boolean = param as Param_Boolean;
            if (boolean != null && boolean.PersistentDataCount > 0)
                return boolean.PersistentData.get_FirstItem(false).ScriptVariable().ToString();
            var integer = param as Param_Integer;
            if (integer != null && integer.PersistentDataCount > 0)
                return integer.PersistentData.get_FirstItem(false).ScriptVariable().ToString();
            return "";
        }

        private static Dictionary<string, object> ParamDeclaration(string id)
        {
            var declaration = new Dictionary<string, object>();
            declaration["id"] = id;
            declaration["label"] = "Value";
            declaration["type"] = "float";
            declaration["default"] = 1.0;
            declaration["min"] = null;
            declaration["max"] = null;
            declaration["step"] = 0.1;
            declaration["values"] = new List<object>();
            declaration["group"] = "";
            return declaration;
        }

        private static List<Section> Sections()
        {
            return new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 1 }),
            };
        }

        private static StageSlot WaitSlotIn(Guid documentId, string key, string rid)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                StageSlot slot = GhLink.FindSlot(documentId, key);
                if (slot != null && slot.Frame.Rid == rid) return slot;
                Thread.Sleep(20);
            }
            throw new Exception("timed out waiting for stage " + key + " in document " + documentId);
        }

        /// <summary>Read hellos until one carries (or does not carry) a key.
        /// Reconcile publishes immediately after a removal; an older heartbeat
        /// may still be ahead of it in the server's receive queue.</summary>
        private static Dictionary<string, object> ReadHello(FakeServer server, string key, bool present)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                bool closed;
                byte[] frame = server.TryReadFrame(250, out closed);
                if (frame == null)
                {
                    if (closed) break;
                    continue;
                }
                var decoded = FrameCodec.Decode(frame);
                if (Json.GetString(decoded.Header, "type") != "hello") continue;
                bool found = FindStage(decoded.Header, key) != null;
                if (found == present) return decoded.Header;
            }
            return null;
        }

        // ------------------------------------------------------ connection node

        /// <summary>The Stageloom Connection component: bad input is a runtime
        /// message (never a dialog), a valid port moves the link and is saved
        /// globally, and the outputs show the canonical endpoint and state.</summary>
        private static void RunConnectionComponent()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("connection component");
            var server = new FakeServer();
            var component = new ConnectionHarness();
            try
            {
                string error;
                Check("connection settings save", EndpointSettings.SavePort(61234, out error),
                    error ?? "");
                int stored;
                Check("connection settings reload",
                    EndpointSettings.TryLoadPort(out stored, out error) && stored == 61234,
                    "stored=" + stored + " " + (error ?? ""));
                Check("connection settings clear", EndpointSettings.ClearPort(out error),
                    error ?? "");

                var da = new FakeDa(component);
                da.Inputs["Port"] = 80;
                component.ClearRuntimeMessages();
                component.Run(da);
                Check("connection rejects a port below the range",
                    Output(da, "Status") == "invalid port",
                    "status=" + Output(da, "Status"));
                Check("connection reports the validation failure",
                    RuntimeText(component, GH_RuntimeMessageLevel.Error).Contains("1024"),
                    RuntimeText(component, GH_RuntimeMessageLevel.Error));
                Check("connection keeps the current endpoint on bad input",
                    Output(da, "Endpoint") == GhLink.Endpoint,
                    "endpoint=" + Output(da, "Endpoint"));
                Check("connection host output is loopback",
                    Output(da, "Host") == "127.0.0.1", "host=" + Output(da, "Host"));

                da = new FakeDa(component);
                da.Inputs["Port"] = server.Port;
                component.ClearRuntimeMessages();
                component.Run(da);
                string expected = "ws://127.0.0.1:" + server.Port + "/";
                Check("connection accepts a valid port",
                    Output(da, "Endpoint") == expected, "endpoint=" + Output(da, "Endpoint"));
                Check("connection reports connecting",
                    Output(da, "Status") == "connecting", "status=" + Output(da, "Status"));
                Check("connection has no runtime error on success",
                    RuntimeText(component, GH_RuntimeMessageLevel.Error) == "",
                    RuntimeText(component, GH_RuntimeMessageLevel.Error));

                server.Accept();
                ReadUntil(server, "hello");
                da = new FakeDa(component);
                da.Inputs["Port"] = server.Port;
                component.ClearRuntimeMessages();
                component.Run(da);
                Check("connection reports connected",
                    Output(da, "Status") == "connected", "status=" + Output(da, "Status"));
                Check("connection endpoint matches the link",
                    Output(da, "Endpoint") == GhLink.Endpoint,
                    "endpoint=" + Output(da, "Endpoint"));
                Check("connection port is saved globally",
                    EndpointSettings.TryLoadPort(out stored, out error) && stored == server.Port,
                    "stored=" + stored + " " + (error ?? ""));

                // A differing-but-compatible add-on version keeps the link
                // connected and surfaces a persistent runtime warning.
                var welcome = new Dictionary<string, object>();
                welcome["type"] = "welcome";
                welcome["app"] = "9.9.9";
                server.Send(FrameCodec.Encode(welcome, null));
                Check("connection records a newer add-on warning",
                    WaitFor(delegate { return GhLink.VersionWarning.Length > 0; }), "");
                da = new FakeDa(component);
                da.Inputs["Port"] = server.Port;
                component.ClearRuntimeMessages();
                component.Run(da);
                Check("version warning keeps the connected status",
                    Output(da, "Status") == "connected",
                    "status=" + Output(da, "Status"));
                Check("connection raises the version warning",
                    RuntimeText(component, GH_RuntimeMessageLevel.Warning).Contains("newer than plugin"),
                    RuntimeText(component, GH_RuntimeMessageLevel.Warning));

                // A terminal version_mismatch changes the status and error
                // channel instead of looking like an ordinary disconnect.
                var refusal = new Dictionary<string, object>();
                refusal["type"] = "error";
                refusal["code"] = "version_mismatch";
                refusal["message"] = "add-on 0.6.0 is too old";
                server.Send(FrameCodec.Encode(refusal, null));
                Check("connection records a terminal version mismatch",
                    WaitFor(delegate { return GhLink.VersionError.Length > 0; }), "");
                server.ResetClient();
                WaitFor(delegate { return !GhLink.Running; });
                da = new FakeDa(component);
                da.Inputs["Port"] = server.Port;
                component.ClearRuntimeMessages();
                component.Run(da);
                Check("version mismatch status is explicit",
                    Output(da, "Status") == "version mismatch",
                    "status=" + Output(da, "Status"));
                Check("connection raises the version mismatch as an error",
                    RuntimeText(component, GH_RuntimeMessageLevel.Error).Contains("too old"),
                    RuntimeText(component, GH_RuntimeMessageLevel.Error));
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL connection component: " + ex);
            }
            finally
            {
                GhLink.Unregister(component);
                server.Dispose();
            }
        }

        private static bool WaitFor(Func<bool> condition)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                if (condition()) return true;
                Thread.Sleep(20);
            }
            return condition();
        }

        private static string RuntimeText(GH_Component component, GH_RuntimeMessageLevel level)
        {
            var parts = new List<string>();
            foreach (string message in component.RuntimeMessages(level)) parts.Add(message);
            return string.Join(" | ", parts.ToArray());
        }

        private static IGH_Param FindInput(IGH_Component component, string name)
        {
            int index = component.Params.IndexOfInputParam(name);
            return index < 0 ? null : component.Params.Input[index];
        }

        private static string InputNames(IGH_Component component)
        {
            var names = new List<string>();
            foreach (IGH_Param param in component.Params.Input) names.Add(param.Name);
            return string.Join(",", names.ToArray());
        }

        private static void SetStringInput(IGH_Component component, string name, string value)
        {
            var param = (Param_String)FindInput(component, name);
            param.PersistentData.Clear();
            param.PersistentData.Append(new GH_String(value));
        }

        private static void SetNumberInput(IGH_Component component, string name, double value)
        {
            var param = (Param_Number)FindInput(component, name);
            param.PersistentData.Clear();
            param.PersistentData.Append(new GH_Number(value));
        }

        private static void ClearStringInput(IGH_Component component, string name)
        {
            ((Param_String)FindInput(component, name)).PersistentData.Clear();
        }

        private static void ClearNumberInput(IGH_Component component, string name)
        {
            ((Param_Number)FindInput(component, name)).PersistentData.Clear();
        }

        // ------------------------------------------------------------ helpers

        private static Dictionary<string, object> FindStage(Dictionary<string, object> hello, string key)
        {
            var stages = Json.Get(hello, "stages") as List<object>;
            if (stages == null) return null;
            foreach (object entry in stages)
            {
                var row = entry as Dictionary<string, object>;
                if (row != null && (string)Json.Get(row, "key") == key) return row;
            }
            return null;
        }

        private static void SendRequest(FakeServer server, string key, string rid,
                                        List<Section> sections)
        {
            var header = new Dictionary<string, object>();
            header["type"] = "request";
            header["stage"] = key;
            header["rid"] = rid;
            var geom = new Dictionary<string, object>();
            geom["mode"] = "full";
            geom["hash"] = "sha256:hash-" + rid;
            header["geom"] = geom;
            server.Send(FrameCodec.Encode(header, sections));
        }

        private static StageSlot WaitSlot(string key, string rid)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                StageSlot slot = GhLink.FindSlot(key);
                if (slot != null && slot.Frame.Rid == rid) return slot;
                Thread.Sleep(20);
            }
            throw new Exception("timed out waiting for stage " + key + " rid " + rid);
        }

        private static StageSlot WaitStatus(string key, string rid, string status)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                StageSlot slot = GhLink.FindSlot(key);
                if (slot != null && slot.Rid == rid && slot.Status == status) return slot;
                Thread.Sleep(20);
            }
            throw new Exception("timed out waiting for stage " + key + " status " + status);
        }

        private static StageSlot WaitSlotStatus(string key, string status)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                StageSlot slot = GhLink.FindSlot(key);
                if (slot != null && slot.Status == status) return slot;
                Thread.Sleep(20);
            }
            throw new Exception("timed out waiting for stage " + key
                + " status " + status);
        }

        private static object OutputValue(FakeDa da, string name)
        {
            object value;
            return da.Outputs.TryGetValue(name, out value) ? value : null;
        }

        private static string Output(FakeDa da, string name)
        {
            return OutputValue(da, name) as string;
        }

        /// <summary>Stop the retry loop re-asking for a slot the test is done
        /// with, without changing the status fields under assertion.</summary>
        private static void Quiet(StageSlot slot)
        {
            slot.ResolveAttempts = 8;
        }

        private static Dictionary<string, object> ReadUntil(FakeServer server, string type)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                bool closed;
                byte[] frame = server.TryReadFrame(300, out closed);
                if (frame == null)
                {
                    if (closed) break;
                    continue;
                }
                var decoded = FrameCodec.Decode(frame);
                if (Json.GetString(decoded.Header, "type") == type) return decoded.Header;
            }
            throw new Exception("timed out waiting for a " + type + " frame");
        }

        /// <summary>Reads until the error for one exact stage/rid arrives,
        /// skipping older errors other cases left in the stream.</summary>
        private static Dictionary<string, object> ReadErrorFor(
            FakeServer server, string stage, string rid)
        {
            DateTime end = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < end)
            {
                bool closed;
                byte[] frame = server.TryReadFrame(300, out closed);
                if (frame == null)
                {
                    if (closed) break;
                    continue;
                }
                var decoded = FrameCodec.Decode(frame);
                if (Json.GetString(decoded.Header, "type") != "error") continue;
                if (Json.GetString(decoded.Header, "stage") == stage
                    && Json.GetString(decoded.Header, "rid") == rid)
                    return decoded.Header;
            }
            throw new Exception("timed out waiting for an error for " + stage + " " + rid);
        }

        private static bool NoFrameOfType(FakeServer server, string type, int windowMs)
        {
            DateTime end = DateTime.UtcNow.AddMilliseconds(windowMs);
            while (DateTime.UtcNow < end)
            {
                bool closed;
                byte[] frame = server.TryReadFrame(100, out closed);
                if (frame == null)
                {
                    if (closed) return false;
                    continue;
                }
                var decoded = FrameCodec.Decode(frame);
                if (Json.GetString(decoded.Header, "type") == type) return false;
            }
            return true;
        }

        private static void Check(string what, bool ok, string detail)
        {
            if (ok)
            {
                System.Console.WriteLine("PASS " + what);
                return;
            }
            _failures++;
            System.Console.WriteLine("FAIL " + what + (detail.Length > 0 ? ": " + detail : ""));
        }

        private sealed class GetAttributeHarness : GetAttributeComponent
        {
            public void Run(IGH_DataAccess da) { SolveInstance(da); }
        }

        private sealed class StoreAttributeHarness : StoreAttributeComponent
        {
            public void Run(IGH_DataAccess da) { SolveInstance(da); }
        }

        private sealed class StageInHarness : StageInComponent
        {
            public void Run(IGH_DataAccess da) { SolveInstance(da); }
            public void Add(GH_Document document) { AddedToDocument(document); }
            public void Remove(GH_Document document) { RemovedFromDocument(document); }
        }

        private sealed class StageOutHarness : StageOutComponent
        {
            public void Run(IGH_DataAccess da) { SolveInstance(da); }
            public void Add(GH_Document document) { AddedToDocument(document); }
            public void Remove(GH_Document document) { RemovedFromDocument(document); }
        }

        private sealed class ParamHarness : ParamComponent
        {
            public void Run(IGH_DataAccess da) { SolveInstance(da); }
            public void Add(GH_Document document) { AddedToDocument(document); }
            public void Remove(GH_Document document) { RemovedFromDocument(document); }
            public void Reconcile() { ReconcileLoadedParameters(); }
        }

        /// <summary>The 0.7/0.8 Stage In declaration before Attributes existed.</summary>
        private sealed class LegacyStageIn : GH_Component
        {
            public LegacyStageIn()
                : base("Stage In", "Stage In",
                       "Receives geometry from Blender for one stage key.",
                       "Stageloom", "Stack")
            {
            }

            public override Guid ComponentGuid
            {
                get { return new Guid("a1f0c2d4-1b2e-4c3a-9d4f-5e6a7b8c9d01"); }
            }

            protected override void RegisterInputParams(GH_InputParamManager p)
            {
                p.AddTextParameter("Key", "K", "Stage key", GH_ParamAccess.item);
                p.AddBooleanParameter("Enabled", "On", "Report", GH_ParamAccess.item);
            }

            protected override void RegisterOutputParams(GH_OutputParamManager p)
            {
                p.AddGenericParameter("Geometry", "G", "Geometry", GH_ParamAccess.list);
                p.AddTextParameter("Request ID", "R", "Rid", GH_ParamAccess.item);
                p.AddTextParameter("Status", "S", "Status", GH_ParamAccess.item);
                p.AddTextParameter("Message", "M", "Message", GH_ParamAccess.item);
            }

            protected override void SolveInstance(IGH_DataAccess da) { }
        }

        /// <summary>An old fixed-declaration layout with First and Last inputs
        /// and a Result output; the current declaration adds Middle between
        /// them and Extra after Result to exercise insertion and defaults.</summary>
        private sealed class LegacyMigrationComponent : GH_Component
        {
            public LegacyMigrationComponent()
                : base("Migrate", "Migrate", "Migration source", "Tests", "Migration")
            {
            }

            public override Guid ComponentGuid
            {
                get { return new Guid("7a000001-0000-4000-8000-000000000001"); }
            }

            protected override void RegisterInputParams(GH_InputParamManager p)
            {
                p.AddTextParameter("First", "F", "First", GH_ParamAccess.item);
                p.AddNumberParameter("Last", "L", "Last", GH_ParamAccess.item);
            }

            protected override void RegisterOutputParams(GH_OutputParamManager p)
            {
                p.AddTextParameter("Result", "R", "Result", GH_ParamAccess.item);
            }

            protected override void SolveInstance(IGH_DataAccess da) { }
        }

        private sealed class CurrentMigrationComponent : MigratingComponentBase
        {
            public CurrentMigrationComponent()
                : base("Migrate", "Migrate", "Migration target", "Tests", "Migration")
            {
            }

            public override Guid ComponentGuid
            {
                get { return new Guid("7a000002-0000-4000-8000-000000000002"); }
            }

            protected override void RegisterInputParams(GH_InputParamManager p)
            {
                p.AddTextParameter("First", "F", "First", GH_ParamAccess.item);
                p.AddNumberParameter("Middle", "M", "Middle", GH_ParamAccess.item);
                p.AddNumberParameter("Last", "L", "Last", GH_ParamAccess.item);
                p[1].Optional = true;
                ((Param_Number)p[1]).PersistentData.Append(new GH_Number(5.5));
            }

            protected override void RegisterOutputParams(GH_OutputParamManager p)
            {
                p.AddTextParameter("Result", "R", "Result", GH_ParamAccess.item);
                p.AddTextParameter("Extra", "E", "Extra", GH_ParamAccess.list);
            }

            protected override void SolveInstance(IGH_DataAccess da) { }
        }

        private sealed class ConnectionHarness : ConnectionComponent
        {
            public void Run(IGH_DataAccess da) { SolveInstance(da); }
        }

        /// <summary>The IGH_DataAccess calls the two components make, backed by
        /// dictionaries. Inputs use the parameter names the product passes.</summary>
        private sealed class FakeDa : IGH_DataAccess
        {
            public readonly Dictionary<string, object> Inputs = new Dictionary<string, object>();
            public readonly Dictionary<string, object> Outputs = new Dictionary<string, object>();
            private readonly List<string> _inputNames = new List<string>();

            public FakeDa(IGH_Component component)
            {
                foreach (IGH_Param p in component.Params.Input) _inputNames.Add(p.Name);
            }

            public int Iteration { get { return 0; } }
            public void IncrementIteration() { }
            public void DisableGapLogic() { }
            public void DisableGapLogic(int paramIndex) { }
            public GH_Path ParameterTargetPath(int paramIndex) { return null; }
            public int ParameterTargetIndex(int paramIndex) { return paramIndex; }
            public void AbortComponentSolution() { }
            public List<T> Util_RemoveNullRefs<T>(List<T> L) { return L; }
            public int Util_CountNullRefs<T>(List<T> L) { return 0; }
            public int Util_CountNonNullRefs<T>(List<T> L) { return L == null ? 0 : L.Count; }
            public bool Util_EnsureNonNullCount<T>(List<T> L, int N) { return true; }
            public int Util_FirstNonNullItem<T>(List<T> L) { return -1; }
            public bool SetData(int paramIndex, object data)
            {
                return SetData(_inputNames.Count > paramIndex ? _inputNames[paramIndex] : "out" + paramIndex, data);
            }
            public bool SetData(int paramIndex, object data, int itemIndexOverride)
            {
                return SetData(paramIndex, data);
            }
            public bool SetData(string paramName, object data)
            {
                Outputs[paramName] = data;
                return true;
            }
            public bool SetDataList(int paramIndex, IEnumerable data)
            {
                return SetDataList(_inputNames.Count > paramIndex ? _inputNames[paramIndex] : "out" + paramIndex, data);
            }
            public bool SetDataList(int paramIndex, IEnumerable data, int listIndexOverride)
            {
                return SetDataList(paramIndex, data);
            }
            public bool SetDataList(string paramName, IEnumerable data)
            {
                Outputs[paramName] = data;
                return true;
            }
            public bool SetDataTree(int paramIndex, IGH_DataTree tree) { return false; }
            public bool SetDataTree(int paramIndex, IGH_Structure tree) { return false; }
            public bool BlitData<T>(int paramIndex, GH_Structure<T> tree, bool overwrite)
                where T : IGH_Goo
            {
                return false;
            }
            public bool GetData<T>(int index, ref T destination)
            {
                return GetData(_inputNames.Count > index ? _inputNames[index] : "", ref destination);
            }
            public bool GetData<T>(string name, ref T destination)
            {
                object value;
                if (!Inputs.TryGetValue(name, out value)) return false;
                if (value is T)
                {
                    destination = (T)value;
                    return true;
                }
                return false;
            }
            public bool GetDataList<T>(int index, List<T> list)
            {
                return GetDataList(_inputNames.Count > index ? _inputNames[index] : "", list);
            }
            public bool GetDataList<T>(string name, List<T> list)
            {
                object value;
                if (!Inputs.TryGetValue(name, out value)) return false;
                var source = value as IEnumerable;
                if (source == null) return false;
                foreach (object item in source)
                    if (item is T) list.Add((T)item);
                return true;
            }
            public bool GetDataTree<T>(int index, out GH_Structure<T> tree)
                where T : IGH_Goo
            {
                tree = null;
                return false;
            }
            public bool GetDataTree<T>(string name, out GH_Structure<T> tree)
                where T : IGH_Goo
            {
                tree = null;
                return false;
            }
        }
    }
}
