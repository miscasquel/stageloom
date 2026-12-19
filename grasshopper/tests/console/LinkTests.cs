// Layer C, link half: one round trip against the real GhLink.
//
//     StageloomLinkTests.exe
//
// Drives the product GhLink over a scripted fake WebSocket server: hello and
// schema content (including has_stage_in), slot bookkeeping, the unknown_ref
// refusal, the error path, a same-rid re-send, the queued request context and
// retry path, and the frames the receive path answers for a version mismatch
// and an oversized frame. GhLink only needs Grasshopper types for its solve
// trigger; a component that is not on a GH_Document makes OnPingDocument()
// return null, so no GH solve machinery (and no Rhino) is exercised here. The
// pending-to-active handoff is driven through the internal test hooks, which
// run the product context code without faking a document solve. The
// connection, decoder, slots, notes and outbox are all the product's.
//
// Exit code 0 all pass, 1 any failure.

using System;
using System.Collections.Generic;
using System.Reflection;
using System.Text;
using System.Threading;
using Grasshopper.Kernel;
using Grasshopper.Kernel.Types;
using Rhino.Geometry;
using Stageloom.Core;

namespace Stageloom.Tests.Console
{
    public static class LinkTests
    {
        private static int _failures;
        private static readonly List<string> Notes = new List<string>();

        public static int Main(string[] args)
        {
            // Keep the suite out of the user's persisted endpoint. This must
            // happen before the first GhLink access, which resolves settings.
            EndpointSettings.DatabaseName = "StageloomLinkTests";

            System.Console.WriteLine("link round-trip");

            // A saved port must be in effect on the first GhLink access, before
            // any component registers. This is the document-with-only-stages
            // case, without a settings component on the canvas.
            string settingsError;
            if (!EndpointSettings.SavePort(61234, out settingsError))
            {
                _failures++;
                System.Console.WriteLine("FAIL persisted endpoint seed: " + settingsError);
            }
            else
            {
                Check("persisted endpoint is read before the first register",
                    GhLink.Port == 61234
                    && GhLink.Endpoint == "ws://127.0.0.1:61234/",
                    "port=" + GhLink.Port + " endpoint=" + (GhLink.Endpoint ?? ""));
                EndpointSettings.ClearPort(out settingsError);
            }

            var server = new FakeServer();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                Check("connect accepted", true, "");

                // 1. hello on connect: no components, so no stages; the client
                //    string is the one release version bump to keep in sync.
                Dictionary<string, object> hello = ReadUntil(server, "hello");
                Check("hello client", (string)Json.Get(hello, "client") == "Stageloom 0.9.0",
                    "client=" + Json.Get(hello, "client"));
                Check("hello doc", (string)Json.Get(hello, "doc") == "(unsaved)",
                    "doc=" + Json.Get(hello, "doc"));
                Check("hello units", !string.IsNullOrEmpty((string)Json.Get(hello, "doc_units")),
                    "doc_units=" + Json.Get(hello, "doc_units"));
                Check("hello stages empty", ((List<object>)Json.Get(hello, "stages")).Count == 0, "");
                var helloCaps = Json.Get(hello, "caps") as List<object>;
                Check("hello advertises blocks/2",
                    helloCaps != null && helloCaps.Contains(GhLink.Blocks2Capability),
                    "caps=" + Json.WriteCanonical(Json.Get(hello, "caps")));
                Check("hello advertises handshake/1",
                    helloCaps != null && helloCaps.Contains(Compatibility.HandshakeCapability),
                    "caps=" + Json.WriteCanonical(Json.Get(hello, "caps")));
                Check("hello carries the app version",
                    (string)Json.Get(hello, "app") == Compatibility.AppVersion,
                    "app=" + Json.Get(hello, "app"));
                server.Send(Frame(WelcomeHeader(Compatibility.AppVersion), null));
                Check("a same-version welcome connects silently",
                    WaitFor(delegate
                    {
                        return GhLink.PeerApp == Compatibility.AppVersion
                            && GhLink.VersionWarning == ""
                            && GhLink.VersionError == "";
                    }),
                    "peer=" + GhLink.PeerApp + " warning=" + GhLink.VersionWarning
                    + " error=" + GhLink.VersionError);

                // 2. a request before any component: no slot, a note, no growth.
                server.Send(Frame(Header("request", "k0", "r0"), null));
                DateTime noteDeadline = DateTime.UtcNow.AddSeconds(2);
                while (DateTime.UtcNow < noteDeadline && !HasNote("no Stageloom component"))
                {
                    CollectNotes();
                    Thread.Sleep(20);
                }
                Check("foreign request makes no slot", GhLink.FindSlot("k0") == null, "slot exists");

                // 3. components register and publish; hello follows.
                var stage = new TestComponent();
                GhLink.Register(stage);
                // PublishStageOut claims a Stage Out, so this key has no Stage
                // In yet.
                GhLink.PublishStageOut(stage, "k1", true);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                var stages = (List<object>)Json.Get(hello, "stages");
                Dictionary<string, object> stageRow = FindStage(hello, "k1");
                Check("hello carries the published stage",
                    stageRow != null && (bool)Json.Get(stageRow, "enabled"),
                    "stages=" + Json.WriteCanonical(stages));
                object hasStageIn = stageRow == null ? null : Json.Get(stageRow, "has_stage_in");
                object hasStageOut = stageRow == null ? null : Json.Get(stageRow, "has_stage_out");
                Check("a stage out alone has no stage in",
                    hasStageIn is bool && !(bool)hasStageIn,
                    "row=" + (stageRow == null ? "(none)" : Json.WriteCanonical(stageRow)));
                Check("a stage out alone has a stage out",
                    hasStageOut is bool && (bool)hasStageOut,
                    "row=" + (stageRow == null ? "(none)" : Json.WriteCanonical(stageRow)));

                // A Stage In on the same key flips has_stage_in. The stage set
                // does not change, so this is the republish-on-presence case.
                var stageIn = new TestComponent();
                GhLink.Register(stageIn);
                GhLink.PublishStageIn(stageIn, "k1", true);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                stageRow = FindStage(hello, "k1");
                hasStageIn = stageRow == null ? null : Json.Get(stageRow, "has_stage_in");
                hasStageOut = stageRow == null ? null : Json.Get(stageRow, "has_stage_out");
                Check("a stage in republishes hello",
                    hasStageIn is bool && (bool)hasStageIn
                    && hasStageOut is bool && (bool)hasStageOut,
                    "row=" + (stageRow == null ? "(none)" : Json.WriteCanonical(stageRow)));

                // Removing it returns the key to generator status.
                GhLink.Unregister(stageIn);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                stageRow = FindStage(hello, "k1");
                hasStageIn = stageRow == null ? null : Json.Get(stageRow, "has_stage_in");
                Check("removing a stage in republishes hello",
                    hasStageIn is bool && !(bool)hasStageIn,
                    "row=" + (stageRow == null ? "(none)" : Json.WriteCanonical(stageRow)));

                // A different key with a Stage In reports true in the same
                // hello that still reports k1 false.
                var stageInOnly = new TestComponent();
                GhLink.Register(stageInOnly);
                GhLink.PublishStageIn(stageInOnly, "k1-in", true);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                Dictionary<string, object> inRow = FindStage(hello, "k1-in");
                stageRow = FindStage(hello, "k1");
                Check("hello reports has_stage_in per key",
                    inRow != null && (bool)Json.Get(inRow, "has_stage_in")
                    && stageRow != null && !(bool)Json.Get(stageRow, "has_stage_in"),
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));
                Check("a stage in alone is one-way",
                    inRow != null && Json.Get(inRow, "has_stage_out") is bool
                    && !(bool)Json.Get(inRow, "has_stage_out"),
                    "row=" + (inRow == null ? "(none)" : Json.WriteCanonical(inRow)));

                // Adding a Stage Out for the same key flips it back to a
                // two-way stage and republishes hello on presence alone.
                var stageOutOnly = new TestComponent();
                GhLink.Register(stageOutOnly);
                GhLink.PublishStageOut(stageOutOnly, "k1-in", true);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                inRow = FindStage(hello, "k1-in");
                Check("a stage out republishes one-way status",
                    inRow != null && Json.Get(inRow, "has_stage_out") is bool
                    && (bool)Json.Get(inRow, "has_stage_out"),
                    "row=" + (inRow == null ? "(none)" : Json.WriteCanonical(inRow)));
                GhLink.Unregister(stageOutOnly);
                GhLink.Unregister(stageInOnly);

                // 4. a parameter declaration becomes a schema frame.
                var declaration = new Dictionary<string, object>();
                declaration["id"] = "p1";
                declaration["label"] = "Radius";
                declaration["type"] = "float";
                declaration["default"] = 2.0;
                declaration["step"] = 0.01;
                declaration["values"] = new List<object>();
                declaration["group"] = "";
                GhLink.PublishParam(stage, "k1", declaration);
                GhLink.Publish(null);
                Dictionary<string, object> schema = ReadUntil(server, "schema");
                Check("schema stage", (string)Json.Get(schema, "stage") == "k1",
                    "stage=" + Json.Get(schema, "stage"));
                var schemaParams = (List<object>)Json.Get(schema, "params");
                var first = schemaParams.Count == 1 ? (Dictionary<string, object>)schemaParams[0] : null;
                Check("schema declaration", first != null
                    && (string)Json.Get(first, "id") == "p1"
                    && Convert.ToDouble(Json.Get(first, "default"), System.Globalization.CultureInfo.InvariantCulture) == 2.0,
                    "params=" + Json.WriteCanonical(schemaParams));

                // 4b. an unchanged schema is quiet; a changed declaration is
                //     sent again. A clean publication sends neither schema nor
                //     hello, and a dirty generation forces the next publish.
                GhLink.Publish(null);
                Check("unchanged schema is quiet", NoFrameOfType(server, "schema", 600), "");
                // A clean publication must also stay quiet for hello: the
                // heartbeat is allowed to skip its snapshot and schema encodes
                // when no owner marked a change.
                Check("a clean publication sends no hello", NoFrameOfType(server, "hello", 600), "");
                declaration["default"] = 3.0;
                GhLink.PublishParam(stage, "k1", declaration);
                GhLink.Publish(null);
                schema = ReadUntil(server, "schema");
                var changedParams = (List<object>)Json.Get(schema, "params");
                Check("changed schema is sent",
                    changedParams.Count == 1
                    && Convert.ToDouble(Json.Get(changedParams[0], "default"),
                        System.Globalization.CultureInfo.InvariantCulture) == 3.0,
                    "params=" + Json.WriteCanonical(changedParams));

                // 5. a full request lands in the slot with its parameter
                //    snapshot and geometry hash.
                var requestHeader = Header("request", "k1", "sha256:r1");
                requestHeader["geom"] = Geom("full", "sha256:h1");
                var parameters = new Dictionary<string, object>();
                parameters["p1"] = 2.5;
                requestHeader["params"] = parameters;
                requestHeader["caps"] = new List<object> { GhLink.Blocks2Capability };
                server.Send(Frame(requestHeader, MeshSections()));
                Check("request fills the slot", WaitFor(delegate { return GhLink.FindSlot("k1") != null; }), "");
                StageSlot slot = GhLink.FindSlot("k1");
                Check("slot rid", slot.Rid == "sha256:r1", "rid=" + slot.Rid);
                Check("slot waiting", slot.Status == "waiting", "status=" + slot.Status);
                Check("slot geometry hash", slot.Frame.GeometryHash == "sha256:h1",
                    "hash=" + slot.Frame.GeometryHash);
                Check("slot params snapshot", slot.Params != null && slot.Params.ContainsKey("p1")
                    && Convert.ToDouble(slot.Params["p1"], System.Globalization.CultureInfo.InvariantCulture) == 2.5,
                    "params=" + Json.WriteCanonical(slot.Params));
                Check("slot sections kept", slot.Frame.Sections.Count == 3, "");
                Check("the peer's blocks/2 capability is retained",
                    GhLink.PeerSupports(GhLink.Blocks2Capability), "");

                // 6. a ref for geometry the slot does not hold is refused with
                //    unknown_ref before any timeout can start. It carries no
                //    caps, so the retained capability is cleared: absence is
                //    never read as support. The refused rid/params are not
                //    accepted, and the held geometry is invalidated so no
                //    later solve can answer from it under any rid.
                var refHeader = Header("request", "k1", "sha256:r2");
                refHeader["geom"] = Geom("ref", "sha256:h2");
                var refusedParams = new Dictionary<string, object>();
                refusedParams["p1"] = 9.0;
                refHeader["params"] = refusedParams;
                server.Send(Frame(refHeader, null));
                Check("a request without caps clears the peer capability",
                    WaitFor(delegate { return !GhLink.PeerSupports(GhLink.Blocks2Capability); }), "");
                Dictionary<string, object> refusal = ReadUntil(server, "error");
                Check("unknown_ref code", (string)Json.Get(refusal, "code") == "unknown_ref",
                    "code=" + Json.Get(refusal, "code"));
                Check("unknown_ref stage", (string)Json.Get(refusal, "stage") == "k1", "");
                Check("unknown_ref rid", (string)Json.Get(refusal, "rid") == "sha256:r2", "");
                Check("refusal status on the slot",
                    WaitFor(delegate { return GhLink.FindSlot("k1").Status == "unknown_ref"; }), "");
                Check("a refused ref is not accepted as the slot rid",
                    slot.Rid == "sha256:r1", "rid=" + slot.Rid);
                Check("a refused ref is not accepted as slot params",
                    slot.Params != null && slot.Params.ContainsKey("p1")
                    && Convert.ToDouble(slot.Params["p1"], System.Globalization.CultureInfo.InvariantCulture) == 2.5,
                    "params=" + Json.WriteCanonical(slot.Params));
                Check("a refused ref invalidates the held geometry",
                    !GhLink.HasFrame(slot.Frame), "frame still held");
                Check("a refused ref has no answer rid",
                    GhLink.AnswerRid(slot) == "", "rid=" + GhLink.AnswerRid(slot));
                Check("a refused ref cannot answer a later solve",
                    !GhLink.ShouldAnswer("k1"), "slot still answers");

                // 7. the client re-sends on its own, same rid: the slot must
                //    come back to waiting and keep answering that rid.
                server.Send(Frame(requestHeader, MeshSections()));
                Check("same-rid re-send returns to waiting",
                    WaitFor(delegate { return GhLink.FindSlot("k1").Status == "waiting"; }), "");
                Check("same-rid re-send keeps the rid", GhLink.FindSlot("k1").Rid == "sha256:r1", "");
                Check("a full resend restores the held frame and answerability",
                    GhLink.HasFrame(slot.Frame) && GhLink.AnswerRid(slot) == "sha256:r1"
                    && slot.Params != null && slot.Params.ContainsKey("p1")
                    && Convert.ToDouble(slot.Params["p1"], System.Globalization.CultureInfo.InvariantCulture) == 2.5
                    && GhLink.ShouldAnswer("k1"),
                    "frame=" + (GhLink.HasFrame(slot.Frame) ? "held" : "empty")
                    + " answer=" + GhLink.AnswerRid(slot));

                // 7a. a held frame is one immutable snapshot: publishing a new
                //     request replaces it whole, and a reader that took the old
                //     reference still sees the old sections, attributes, hash
                //     and rid together.
                HeldFrame firstFrame = GhLink.FindSlot("k1").Frame;
                var secondHeader = Header("request", "k1", "sha256:r1b");
                secondHeader["geom"] = Geom("full", "sha256:h1b");
                secondHeader["attributes"] = new List<object>
                {
                    new Dictionary<string, object>
                    {
                        { "group", "mesh" }, { "name", "panel_id" },
                        { "type", "INT" }, { "domain", "POINT" },
                    },
                };
                secondHeader["definitions"] = new List<object>
                {
                    new Dictionary<string, object> { { "name", "block" } },
                };
                server.Send(Frame(secondHeader, MeshSections()));
                Check("new full request replaces the frame",
                    WaitFor(delegate { return GhLink.FindSlot("k1").Frame.GeometryHash == "sha256:h1b"; }), "");
                Check("old frame stays coherent", firstFrame.Rid == "sha256:r1"
                    && firstFrame.GeometryHash == "sha256:h1"
                    && firstFrame.Attributes.Count == 0
                    && firstFrame.Definitions.Count == 0, "");
                Check("new frame carries its own header",
                    GhLink.FindSlot("k1").Frame.Rid == "sha256:r1b"
                    && GhLink.FindSlot("k1").Frame.Attributes.Count == 1
                    && GhLink.FindSlot("k1").Frame.Definitions.Count == 1, "");

                // A ref keeps the geometry but carries the new rid in a fresh
                // snapshot, so Stage In can label the same output correctly.
                HeldFrame fullFrame = GhLink.FindSlot("k1").Frame;
                var refFrameHeader = Header("request", "k1", "sha256:r1c");
                refFrameHeader["geom"] = Geom("ref", "sha256:h1b");
                server.Send(Frame(refFrameHeader, null));
                Check("ref publishes a new rid",
                    WaitFor(delegate { return GhLink.FindSlot("k1").Frame.Rid == "sha256:r1c"; }), "");
                HeldFrame refFrame = GhLink.FindSlot("k1").Frame;
                Check("ref reuses the geometry snapshot",
                    object.ReferenceEquals(refFrame.Sections, fullFrame.Sections)
                    && object.ReferenceEquals(refFrame.Attributes, fullFrame.Attributes)
                    && object.ReferenceEquals(refFrame.Definitions, fullFrame.Definitions)
                    && refFrame.GeometryHash == "sha256:h1b", "");

                // 7b. the solve pins its rid: a request landing mid-solve must
                //     not relabel the answer, and outside a solve the slot's
                //     own rid is the answer. (The snapshot itself happens on
                //     the GH UI thread; this locks the choice of rid.)
                var pin = new StageSlot();
                pin.Rid = "sha256:latest";
                Check("answer rid falls back to the slot", GhLink.AnswerRid(pin) == "sha256:latest", "");
                pin.SolveRid = "sha256:solving";
                Check("answer rid uses the pinned rid", GhLink.AnswerRid(pin) == "sha256:solving", "");
                // No request context is active here: this is the user-driven
                // solve path, which still answers any stage with a current rid.
                pin.SolveRid = "";
                Check("a user solve answers any stage", GhLink.ShouldAnswer("k1"), "");
                Check("a user solve keeps the slot rid",
                    GhLink.AnswerRid(pin) == "sha256:latest", "rid=" + GhLink.AnswerRid(pin));

                // 8. a standalone error from Blender lands on the stage, and a
                //    later request with a new rid recovers it.
                var error = new Dictionary<string, object>();
                error["type"] = "error";
                error["code"] = "bad_frame";
                error["message"] = "test detail";
                error["stage"] = "k1";
                server.Send(FrameCodec.Encode(error, null));
                Check("inbound error sets the stage",
                    WaitFor(delegate { return GhLink.FindSlot("k1").Status == "error"; }), "");
                Check("inbound error message",
                    GhLink.FindSlot("k1").Message == "bad_frame: test detail",
                    "message=" + GhLink.FindSlot("k1").Message);
                var nextHeader = Header("request", "k1", "sha256:r3");
                nextHeader["geom"] = Geom("full", "sha256:h3");
                server.Send(Frame(nextHeader, MeshSections()));
                Check("request after an error recovers the slot",
                    WaitFor(delegate { return GhLink.FindSlot("k1").Rid == "sha256:r3"
                                              && GhLink.FindSlot("k1").Status == "waiting"; }), "");

                // 9. the receive path answers a version mismatch and an
                //    oversized frame, and notes a bad frame without answering.
                // The encoder now refuses a caller-supplied v other than the
                // integer 2, so a mis-versioned *peer* frame is built raw.
                server.Send(FrameWithHeader("{\"type\":\"ping\",\"v\":3}"));
                Dictionary<string, object> mismatch = ReadUntil(server, "error");
                Check("proto_mismatch code", (string)Json.Get(mismatch, "code") == "proto_mismatch",
                    "code=" + Json.Get(mismatch, "code"));

                long cap = FrameCodec.MaxHeaderBytes + 1;
                var overCap = new byte[4];
                overCap[0] = (byte)(cap & 0xFF);
                overCap[1] = (byte)((cap >> 8) & 0xFF);
                overCap[2] = (byte)((cap >> 16) & 0xFF);
                overCap[3] = (byte)((cap >> 24) & 0xFF);
                server.Send(overCap);
                Dictionary<string, object> tooLarge = ReadUntil(server, "error");
                Check("too_large code", (string)Json.Get(tooLarge, "code") == "too_large",
                    "code=" + Json.Get(tooLarge, "code"));

                server.Send(FrameWithHeader("{\"type\":\"ping\",\"v\":1"));
                Check("bad_frame is noted, not answered", NoErrorFrame(server, 500), "");

                // 10. a foreign key while components exist is provisional; the
                //     next reconcile refuses it with unknown_stage and prunes it.
                //     A second component keeps the link alive across that
                //     reconcile, so the refusal actually goes out.
                var other = new TestComponent();
                GhLink.Register(other);
                GhLink.PublishStageOut(other, "k-other", true);
                GhLink.Publish(null);
                ReadUntil(server, "hello");

                var foreignHeader = Header("request", "k2", "sha256:r4");
                foreignHeader["geom"] = Geom("full", "sha256:h4");
                server.Send(Frame(foreignHeader, MeshSections()));
                Check("foreign request holds a provisional slot",
                    WaitFor(delegate { return GhLink.FindSlot("k2") != null; }), "");

                GhLink.Unregister(other);
                Dictionary<string, object> unknownStage = ReadUntil(server, "error");
                Check("unknown_stage code", (string)Json.Get(unknownStage, "code") == "unknown_stage",
                    "code=" + Json.Get(unknownStage, "code"));
                Check("unknown_stage stage", (string)Json.Get(unknownStage, "stage") == "k2", "");
                Check("unknown_stage rid", (string)Json.Get(unknownStage, "rid") == "sha256:r4", "");
                Check("refused slot pruned", GhLink.FindSlot("k2") == null, "");
                Check("claimed slot survives a sibling unregister", GhLink.FindSlot("k1") != null, "");

                // 11. the last component leaving stops the worker and closes
                //     the connection.
                GhLink.Unregister(stage);
                Check("last unregister closes the socket", server.DrainClosed(2000), "");
                GhLink.Stop();  // idempotent

                CollectNotes();
                Check("note about the pre-component request",
                    HasNote("no Stageloom component"), string.Join(" | ", Notes));
                Check("note about the held request",
                    HasNote("no active document; held in the slot"), string.Join(" | ", Notes));
                Check("note about the bad frame", HasNote("bad frame (bad_frame)"), "");
                Check("note about the connection", HasNote("connected to"), "");
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL link round-trip: " + ex);
            }
            finally
            {
                GhLink.Stop();
                server.Dispose();
            }

            RunSenderLifecycle();
            RunSendFailure();
            RunReconfigure();
            RunUnitsSnapshot();
            RunStopDuringHandshake();
            RunSolveRetry();
            RunRequestContext();
            RunSolveSnapshotIsolation();
            RunRefusedRefState();
            RunTransportGuards();
            RunOwnerGuards();
            RunSlotStatus();
            RunDefinitionContentGuard();
            RunPublicationFailureRecovery();
            RunVersionHandshake();

            System.Console.WriteLine();
            if (_failures == 0)
            {
                System.Console.WriteLine("RESULT: link round-trip PASS");
                return 0;
            }
            System.Console.WriteLine("RESULT: link round-trip FAIL (" + _failures + ")");
            return 1;
        }

        /// <summary>A refused ref does not replace the accepted rid/params;
        /// it invalidates the held geometry and blocks answer paths, including
        /// active and dependent solves, until a full request arrives. The full
        /// resend can reuse the refused rid and restores answerability without
        /// disturbing a sibling stage.</summary>
        private static void RunRefusedRefState()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("refused ref state");
            var server = new FakeServer();
            var inOwner = new TestComponent();
            var outOwner = new TestComponent();
            var siblingOwner = new TestComponent();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");

                const string key = "refused-state";
                const string sibling = "refused-sibling";
                const string fullRid = "sha256:refused-full";
                const string refusedRid = "sha256:refused-ref";
                const string siblingRid = "sha256:refused-sibling";
                GhLink.Register(inOwner);
                GhLink.Register(outOwner);
                GhLink.Register(siblingOwner);
                GhLink.PublishStageIn(inOwner, key, true);
                GhLink.PublishStageOut(outOwner, key, true);
                GhLink.PublishStageOut(siblingOwner, sibling, true);

                var fullHeader = Header("request", key, fullRid);
                fullHeader["geom"] = Geom("full", "sha256:refused-hash");
                var fullParams = new Dictionary<string, object>();
                fullParams["p"] = 1.0;
                fullHeader["params"] = fullParams;
                server.Send(Frame(fullHeader, MeshSections()));
                Check("refused-ref setup fills the slot",
                    WaitFor(delegate
                    {
                        StageSlot current = GhLink.FindSlot(key);
                        return current != null && current.Frame.Rid == fullRid
                            && GhLink.HasFrame(current.Frame);
                    }), "slot not filled");
                StageSlot slot = GhLink.FindSlot(key);
                HeldFrame oldFrame = slot.Frame;

                var siblingHeader = Header("request", sibling, siblingRid);
                siblingHeader["geom"] = Geom("full", "sha256:sibling-hash");
                server.Send(Frame(siblingHeader, MeshSections()));
                Check("refused-ref setup fills the sibling slot",
                    WaitFor(delegate
                    {
                        StageSlot current = GhLink.FindSlot(sibling);
                        return current != null && current.Frame.Rid == siblingRid;
                    }), "sibling slot not filled");
                StageSlot siblingSlot = GhLink.FindSlot(sibling);

                // A forced/request solve is active for both stages when the ref
                // is refused. Only this key's solve is dropped.
                Check("a request batch pins both stages",
                    RequestScheduler.BeginRequestSolveForTest(), "no request context started");
                Check("the refused stage is pinned before the refusal",
                    slot.SolveRid == fullRid && GhLink.IsRequestDriven(key),
                    "solve rid=" + slot.SolveRid);

                var refHeader = Header("request", key, refusedRid);
                refHeader["geom"] = Geom("ref", "sha256:not-held");
                var refusedParams = new Dictionary<string, object>();
                refusedParams["p"] = 9.0;
                refHeader["params"] = refusedParams;
                server.Send(Frame(refHeader, null));
                Dictionary<string, object> error = ReadUntil(server, "error");
                Check("the refused ref still answers unknown_ref",
                    (string)Json.Get(error, "code") == "unknown_ref"
                    && (string)Json.Get(error, "stage") == key
                    && (string)Json.Get(error, "rid") == refusedRid,
                    "error=" + Json.WriteCanonical(error));
                Check("the refused ref marks the slot unknown_ref",
                    WaitFor(delegate { return slot.Status == "unknown_ref"; }),
                    "status=" + slot.Status);

                Check("a refused ref keeps the old accepted rid",
                    slot.Rid == fullRid, "rid=" + slot.Rid);
                Check("a refused ref keeps the old accepted params",
                    slot.Params != null && slot.Params.ContainsKey("p")
                    && Convert.ToDouble(slot.Params["p"], System.Globalization.CultureInfo.InvariantCulture) == 1.0,
                    "params=" + Json.WriteCanonical(slot.Params));
                Check("a refused ref clears and invalidates the held frame",
                    !GhLink.HasFrame(slot.Frame) && object.ReferenceEquals(slot.Frame, HeldFrame.Empty)
                    && slot.GeometryInvalid,
                    "frame=" + (GhLink.HasFrame(slot.Frame) ? "held" : "empty")
                    + " invalid=" + slot.GeometryInvalid);
                Check("the old frame snapshot stays coherent",
                    oldFrame.Rid == fullRid && oldFrame.Sections.Count == 3, "");
                Check("a refused ref clears the solve and blocks answers",
                    slot.SolveRid == "" && GhLink.AnswerRid(slot) == ""
                    && !GhLink.ShouldAnswer(key) && !GhLink.IsRequestDriven(key),
                    "solve=" + slot.SolveRid + " answer=" + GhLink.AnswerRid(slot)
                    + " should=" + GhLink.ShouldAnswer(key)
                    + " driven=" + GhLink.IsRequestDriven(key));
                Check("the sibling stage stays valid and request-driven",
                    GhLink.HasFrame(siblingSlot.Frame)
                    && GhLink.AnswerRid(siblingSlot) == siblingRid
                    && GhLink.ShouldAnswer(sibling) && GhLink.IsRequestDriven(sibling),
                    "sibling answer=" + GhLink.AnswerRid(siblingSlot));

                // A forced queue attempt for the refused rid must not schedule
                // a solve from the invalidated slot.
                GhLink.RequestStage(key, refusedRid);
                RequestScheduler.EndRequestSolveForTest();
                Check("an invalidated stage queues no forced solve",
                    !RequestScheduler.BeginRequestSolveForTest(),
                    "a solve was queued for the invalidated stage");
                Check("the unchanged old geometry still has no answer",
                    GhLink.AnswerRid(slot) == "" && !GhLink.ShouldAnswer(key),
                    "rid=" + GhLink.AnswerRid(slot));

                // Blender resends full, reusing the refused request's rid.
                var recoveredHeader = Header("request", key, refusedRid);
                recoveredHeader["geom"] = Geom("full", "sha256:recovered-hash");
                var recoveredParams = new Dictionary<string, object>();
                recoveredParams["p"] = 2.0;
                recoveredHeader["params"] = recoveredParams;
                server.Send(Frame(recoveredHeader, MeshSections()));
                Check("a full resend reinstates the frame",
                    WaitFor(delegate
                    {
                        return GhLink.HasFrame(slot.Frame) && slot.Frame.Rid == refusedRid;
                    }), "frame not restored");
                Check("a full resend clears the refusal",
                    !slot.GeometryInvalid && slot.Status == "waiting"
                    && slot.Rid == refusedRid
                    && slot.Params != null && slot.Params.ContainsKey("p")
                    && Convert.ToDouble(slot.Params["p"], System.Globalization.CultureInfo.InvariantCulture) == 2.0
                    && GhLink.AnswerRid(slot) == refusedRid && GhLink.ShouldAnswer(key),
                    "status=" + slot.Status + " rid=" + slot.Rid
                    + " answer=" + GhLink.AnswerRid(slot));
                Check("the full resend queues a fresh solve",
                    RequestScheduler.BeginRequestSolveForTest() && slot.SolveRid == refusedRid
                    && GhLink.IsRequestDriven(key),
                    "solve rid=" + slot.SolveRid);
                RequestScheduler.EndRequestSolveForTest();
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL refused ref state: " + ex);
            }
            finally
            {
                GhLink.Unregister(inOwner);
                GhLink.Unregister(outOwner);
                GhLink.Unregister(siblingOwner);
                GhLink.Stop();
                server.Dispose();
            }
        }

        /// <summary>Public guards around the link entry points: null snapshots,
        /// empty-frame semantics, configure validation, the outbox cap and
        /// idempotent Stop. The link is stopped, so nothing here races a
        /// sender.</summary>
        private static void RunTransportGuards()
        {
            System.Console.WriteLine("link transport guards");

            // A missing slot/frame is an empty snapshot, not an exception. A
            // real zero-section frame is not the sentinel: only the shared
            // HeldFrame.Empty means "no frame" (protocol §8.8).
            int epoch;
            HeldFrame noFrame = GhLink.ReadFrame(null, out epoch);
            Check("a null slot reads as the empty frame",
                object.ReferenceEquals(noFrame, HeldFrame.Empty) && epoch == 0,
                "frame=" + (noFrame == null ? "null" : "set") + " epoch=" + epoch);
            Check("a null slot has no answer rid",
                GhLink.AnswerRid(null) == "", "rid was not empty");
            bool nullWriterThrew = false;
            try { GhLink.SetInStatus(null, null, 0, "ok", ""); }
            catch (Exception) { nullWriterThrew = true; }
            Check("a null slot is not written by the in-status writer",
                !nullWriterThrew, "threw");
            Check("the empty sentinel is not confused with an empty full frame",
                !GhLink.HasFrame(null) && !GhLink.HasFrame(HeldFrame.Empty)
                && GhLink.HasFrame(new HeldFrame("sha256:empty",
                    new List<Section>(), new List<Dictionary<string, object>>(),
                    new List<object>(), "sha256:h")),
                "empty full frame and no frame collapsed");

            // Configure validates before it moves a live endpoint.
            GhLink.Stop();
            string error;
            int beforePort = GhLink.Port;
            Check("configure rejects an out-of-range port",
                !GhLink.Configure("127.0.0.1", 70000, false, out error)
                && !string.IsNullOrEmpty(error), "error=" + (error ?? ""));
            Check("a rejected port keeps the endpoint",
                GhLink.Port == beforePort, "port=" + GhLink.Port);

            // The outbox cap is private and has no public drain observer while
            // disconnected. Reflection is the only deterministic way to prove
            // the drop-oldest policy; T6 moved these fields into the
            // LinkConnection outbox and this test moved with them.
            FieldInfo maxField = typeof(LinkOutbox).GetField("MaxOutboxBytes",
                BindingFlags.NonPublic | BindingFlags.Static);
            FieldInfo bytesField = typeof(LinkOutbox).GetField("OutboxBytes",
                BindingFlags.NonPublic | BindingFlags.Static);
            FieldInfo outboxField = typeof(LinkOutbox).GetField("Outbox",
                BindingFlags.NonPublic | BindingFlags.Static);
            bool fieldsPresent = maxField != null && bytesField != null && outboxField != null;
            Check("the outbox cap has a deterministic observer", fieldsPresent,
                "field missing");
            if (fieldsPresent)
            {
                long cap = Convert.ToInt64(maxField.GetRawConstantValue());
                Queue<byte[]> outbox = outboxField.GetValue(null) as Queue<byte[]>;
                bytesField.SetValue(null, cap);
                byte[] oldest = new byte[] { 1, 2, 3 };
                byte[] newest = new byte[] { 4, 5, 6 };
                GhLink.Enqueue(oldest);
                GhLink.Enqueue(newest);
                Check("the outbox drops the oldest frame over its byte cap",
                    outbox != null && outbox.Count == 1
                    && object.ReferenceEquals(outbox.Peek(), newest),
                    "count=" + (outbox == null ? "null" : outbox.Count.ToString()));
                if (outbox != null) outbox.Clear();
                bytesField.SetValue(null, 0L);
            }

            GhLink.Stop();
            GhLink.Stop();
            Check("Stop is idempotent",
                !GhLink.Running && !GhLink.Connected,
                "running=" + GhLink.Running + " connected=" + GhLink.Connected);
        }

        /// <summary>Direct guards for the owner units that moved out of the
        /// god class: the protocol error frame and the worker generation token.
        /// They do not need a socket or a GH document.</summary>
        private static void RunOwnerGuards()
        {
            System.Console.WriteLine("link owner guards");

            DecodedFrame bareError = FrameCodec.Decode(
                ProtocolHandler.ErrorFrame("bad_frame", "boom", null, null));
            Check("an error frame carries its code and message",
                (string)Json.Get(bareError.Header, "type") == "error"
                && (string)Json.Get(bareError.Header, "code") == "bad_frame"
                && (string)Json.Get(bareError.Header, "message") == "boom",
                Json.WriteCanonical(bareError.Header));
            Check("an absent stage and rid are omitted from an error frame",
                Json.Get(bareError.Header, "stage") == null
                && Json.Get(bareError.Header, "rid") == null,
                Json.WriteCanonical(bareError.Header));

            DecodedFrame stagedError = FrameCodec.Decode(
                ProtocolHandler.ErrorFrame("unknown_stage", "gone", "k9", "sha256:r9"));
            Check("a named error frame keeps its stage and rid",
                (string)Json.Get(stagedError.Header, "stage") == "k9"
                && (string)Json.Get(stagedError.Header, "rid") == "sha256:r9",
                Json.WriteCanonical(stagedError.Header));

            bool current;
            bool stale;
            lock (LinkSync.State)
            {
                LinkWorker worker = LinkWorker.BeginLocked();
                current = LinkWorker.IsCurrentLocked(worker);
                LinkWorker.ClearLocked();
                stale = !LinkWorker.IsCurrentLocked(worker)
                        && !LinkWorker.IsCurrentLocked(null);
            }
            Check("a worker token is current only while it owns the link",
                current && stale, "current=" + current + " stale=" + stale);
        }

        private static void RunSlotStatus()
        {
            var slot = new StageSlot();
            Check("slot starts waiting",
                slot.InStatus == "waiting" && slot.OutStatus == "waiting",
                "in=" + slot.InStatus + " out=" + slot.OutStatus);

            slot.InStatus = "ok";
            StageSlot.SetOutStatus(slot, "error", "boom");
            Check("out status reaches the out half",
                slot.OutStatus == "error" && slot.OutMessage == "boom",
                "out=" + slot.OutStatus + " message=" + slot.OutMessage);
            Check("out status leaves the in half alone",
                slot.InStatus == "ok" && slot.InMessage == "",
                "in=" + slot.InStatus + " message=" + slot.InMessage);
            Check("out status updates the aggregate",
                slot.Status == "error" && slot.Message == "boom",
                "status=" + slot.Status + " message=" + slot.Message);

            var empty = new StageSlot();
            Check("answer rid is empty with no request", StageSlot.AnswerRid(empty) == "",
                "rid=" + StageSlot.AnswerRid(empty));
            empty.Rid = "sha256:latest";
            Check("answer rid falls back to the slot", StageSlot.AnswerRid(empty) == "sha256:latest",
                "rid=" + StageSlot.AnswerRid(empty));
            empty.SolveRid = "sha256:solving";
            Check("answer rid uses the pinned rid", StageSlot.AnswerRid(empty) == "sha256:solving",
                "rid=" + StageSlot.AnswerRid(empty));

            // Stage In owns only the In half; a Stage Out failure must survive a
            // successful import on the same slot.
            var split = new StageSlot();
            var inFrame = new HeldFrame("sha256:in", new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 1 }),
            }, new List<Dictionary<string, object>>(), new List<object>(), "sha256:in");
            split.Frame = inFrame;
            int inEpoch = split.StatusEpoch;
            StageSlot.SetOutStatus(split, "error", "stage out failed");
            StageRegistry.SetInStatus(split, inFrame, inEpoch, "ok", "");
            Check("in status reaches the in half",
                split.InStatus == "ok" && split.InMessage == "",
                "in=" + split.InStatus + " message=" + split.InMessage);
            Check("in status leaves the out half alone",
                split.OutStatus == "error" && split.OutMessage == "stage out failed",
                "out=" + split.OutStatus + " message=" + split.OutMessage);
            Check("in status leaves the aggregate with stage out",
                split.Status == "error" && split.Message == "stage out failed",
                "status=" + split.Status + " message=" + split.Message);

            // A request arriving while the frame builds replaces the held
            // frame. The late Stage In verdict must not overwrite the newer
            // request's waiting state.
            var newerFrame = new HeldFrame("sha256:newer", new List<Section>
            {
                Section.U32("test.unknown", new uint[] { 2 }),
            }, new List<Dictionary<string, object>>(), new List<object>(), "sha256:newer");
            split.Frame = newerFrame;
            split.InStatus = "waiting";
            split.InMessage = "";
            split.StatusEpoch++;
            StageRegistry.SetInStatus(split, inFrame, inEpoch, "error", "late verdict");
            Check("a late in status does not clobber a newer frame",
                split.InStatus == "waiting" && split.InMessage == "",
                "in=" + split.InStatus + " message=" + split.InMessage);

            // An unservable ref bumps the epoch without replacing the frame;
            // the late verdict must still lose to the newer event.
            var epochSlot = new StageSlot();
            epochSlot.Frame = inFrame;
            int epochBefore = epochSlot.StatusEpoch;
            epochSlot.InStatus = "unknown_ref";
            epochSlot.InMessage = "refused";
            epochSlot.StatusEpoch++;
            StageRegistry.SetInStatus(epochSlot, inFrame, epochBefore, "ok", "");
            Check("a late in status does not clobber a newer epoch",
                epochSlot.InStatus == "unknown_ref" && epochSlot.InMessage == "refused",
                "in=" + epochSlot.InStatus + " message=" + epochSlot.InMessage);

            // A refused ref leaves the accepted rid/params alone, invalidates
            // the held geometry and clears any pinned solve; a full request
            // commits both the frame and request state again.
            var refusedSlot = new StageSlot();
            var accepted = new Dictionary<string, object>();
            accepted["p"] = 1.0;
            refusedSlot.AcceptRequest("sha256:accepted", accepted, inFrame);
            Check("an accepted request holds its frame",
                StageSlot.HasFrame(refusedSlot.Frame)
                && StageSlot.AnswerRid(refusedSlot) == "sha256:accepted"
                && refusedSlot.CanServeRef("sha256:in") && !refusedSlot.CanServeRef("sha256:other"),
                "frame=" + (StageSlot.HasFrame(refusedSlot.Frame) ? "held" : "empty"));
            refusedSlot.BeginSolve("sha256:accepted", DateTime.UtcNow);
            int acceptedEpoch = refusedSlot.StatusEpoch;
            refusedSlot.RefuseRef("Not holding");
            Check("refusing a ref invalidates the frame but keeps accepted state",
                !StageSlot.HasFrame(refusedSlot.Frame) && refusedSlot.GeometryInvalid
                && refusedSlot.Rid == "sha256:accepted" && accepted.ContainsKey("p")
                && object.ReferenceEquals(refusedSlot.Params, accepted)
                && refusedSlot.SolveRid == "" && !refusedSlot.SolveInFlight
                && StageSlot.AnswerRid(refusedSlot) == ""
                && refusedSlot.StatusEpoch > acceptedEpoch,
                "rid=" + refusedSlot.Rid + " solve=" + refusedSlot.SolveRid);
            refusedSlot.AcceptRequest("sha256:recovered", accepted, inFrame);
            Check("a full request clears the geometry invalidation",
                !refusedSlot.GeometryInvalid && StageSlot.HasFrame(refusedSlot.Frame)
                && refusedSlot.CanServeRef("sha256:in")
                && StageSlot.AnswerRid(refusedSlot) == "sha256:recovered"
                && refusedSlot.Status == "waiting",
                "invalid=" + refusedSlot.GeometryInvalid + " status=" + refusedSlot.Status);

            // L3: saved script components call the old public name.
            StageSlot.SetOutStatus(split, "idle", "out-only");
            Check("SetOutStatus reaches the out half",
                split.OutStatus == "idle" && split.OutMessage == "out-only",
                "out=" + split.OutStatus + " message=" + split.OutMessage);
            Check("SetOutStatus updates the aggregate",
                split.Status == "idle" && split.Message == "out-only",
                "status=" + split.Status + " message=" + split.Message);
            Check("SetOutStatus leaves the in half alone",
                split.InStatus == "waiting" && split.InMessage == "",
                "in=" + split.InStatus + " message=" + split.InMessage);
        }

        /// <summary>A definition whose objects all vanished must not become an
        /// empty block: Stage Out drops the row and warns. The input lists are
        /// all that decides this, so no Rhino/GH native object is needed.</summary>
        private static void RunDefinitionContentGuard()
        {
            System.Console.WriteLine("instance definition content guard");
            var empty = new InstanceEmit.DefinitionContent();
            empty.Parts.Add(new InstanceEmit.GeometryPart());
            Check("all-null definition has no content", !empty.HasContent, "");
            var nullRow = new InstanceEmit.DefinitionContent();
            nullRow.Nested.Add(null);
            Check("a null nested row is not content", !nullRow.HasContent, "");
        }

        /// <summary>Encoding failures must not commit publication markers, and
        /// an unexpected sender-tick failure must be noted without killing the
        /// sender. The failure is injected through the same private state the
        /// sender reads (as RunTransportGuards reflects over the outbox).</summary>
        private static void RunPublicationFailureRecovery()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("publication failure recovery");
            var server = new FakeServer();
            var stage = new TestComponent();
            var param = new TestComponent();
            var tickStage = new TestComponent();
            object savedDocName = PublicationField("_lastDocName");
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                Publication.SetUnitsSnapshotForTest("Meters", 1.0);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");

                GhLink.Register(stage);
                GhLink.PublishStageOut(stage, "pub-hello", true);
                GhLink.Publish(null);
                Dictionary<string, object> hello = ReadUntil(server, "hello");
                Check("failure-recovery baseline hello published",
                    FindStage(hello, "pub-hello") != null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));

                // A hello encode failure (a lone surrogate in the doc name) is
                // thrown to the caller but leaves the previous unit marker
                // and dirty generation pending, so the next publish retries.
                Publication.SetUnitsSnapshotForTest("Millimeters", 1000.0);
                SetPublicationField("_lastDocName", "\ud800");
                bool helloFailed = false;
                try { GhLink.Publish(null); }
                catch (Exception) { helloFailed = true; }
                Check("a hello encode failure throws before committing",
                    helloFailed && GhLink.Connected,
                    "threw=" + helloFailed + " connected=" + GhLink.Connected);
                Check("a failed hello leaves the previous unit marker intact",
                    (string)PublicationField("_lastUnits") == "Meters",
                    "units=" + PublicationField("_lastUnits"));
                Check("a failed hello leaves dirty state pending",
                    Convert.ToInt64(PublicationField("_dirtyGeneration"))
                    != Convert.ToInt64(PublicationField("_publishedGeneration")),
                    "generation not pending");

                SetPublicationField("_lastDocName", savedDocName);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                Check("a failed hello retries after the cause is fixed",
                    (string)Json.Get(hello, "doc_units") == "Millimeters"
                    && FindStage(hello, "pub-hello") != null,
                    "hello=" + Json.WriteCanonical(hello));

                // A schema encode failure (invalid stage key) happens before
                // the frame is encoded; the signature must not be recorded.
                const string badKey = "schema-\ud800";
                GhLink.Register(param);
                var declaration = new Dictionary<string, object>();
                declaration["id"] = "bad-p";
                declaration["label"] = "Bad";
                declaration["type"] = "float";
                declaration["default"] = 1.0;
                declaration["min"] = null;
                declaration["max"] = null;
                declaration["step"] = 0.1;
                declaration["values"] = new List<object>();
                declaration["group"] = "";
                GhLink.PublishParam(param, badKey, declaration);
                bool schemaFailed = false;
                try { GhLink.Publish(null); }
                catch (Exception) { schemaFailed = true; }
                Check("a schema encode failure throws before committing",
                    schemaFailed && GhLink.Connected,
                    "threw=" + schemaFailed + " connected=" + GhLink.Connected);
                Check("a failed schema is not marked published",
                    !LastSchemaContains(badKey), "bad schema signature recorded");
                Check("a failed schema leaves dirty state pending",
                    Convert.ToInt64(PublicationField("_dirtyGeneration"))
                    != Convert.ToInt64(PublicationField("_publishedGeneration")),
                    "generation not pending");

                const string goodKey = "pub-schema";
                GhLink.PublishParam(param, goodKey, declaration);
                GhLink.Publish(null);
                Dictionary<string, object> schema = ReadUntil(server, "schema");
                Check("a later publish sends the schema after a failed encode",
                    (string)Json.Get(schema, "stage") == goodKey
                    && ((List<object>)Json.Get(schema, "params")).Count == 1,
                    "schema=" + Json.WriteCanonical(schema));
                Check("a successful publication clears the dirty generation",
                    Convert.ToInt64(PublicationField("_dirtyGeneration"))
                    == Convert.ToInt64(PublicationField("_publishedGeneration")),
                    "generation still dirty");

                // A failing heartbeat publication runs on the sender thread;
                // the tick boundary must note it and keep the sender alive.
                Notes.Clear();
                GhLink.Register(tickStage);
                GhLink.PublishStageOut(tickStage, "sender-tick", true);
                SetPublicationField("_lastDocName", "\ud800");
                SetPublicationField("_lastPublishTicks",
                    DateTime.UtcNow.AddSeconds(-3).Ticks);
                bool noted = WaitFor(delegate
                {
                    CollectNotes();
                    return HasNote("sender tick failed") && HasNote("FrameException");
                });
                Check("a sender tick failure is reported in LinkNotes",
                    noted, string.Join(" | ", Notes));
                Check("a sender tick failure leaves the sender running",
                    WaitFor(delegate { return GhLink.ActiveSenders == 1; })
                    && GhLink.Running && GhLink.Connected,
                    "senders=" + GhLink.ActiveSenders + " running=" + GhLink.Running
                    + " connected=" + GhLink.Connected);
                Thread.Sleep(350);
                Check("the sender is still alive after the failed tick",
                    GhLink.ActiveSenders == 1 && GhLink.Running && GhLink.Connected,
                    "senders=" + GhLink.ActiveSenders + " running=" + GhLink.Running
                    + " connected=" + GhLink.Connected);

                SetPublicationField("_lastDocName", savedDocName);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                Check("the socket still publishes after a sender tick failure",
                    FindStage(hello, "sender-tick") != null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL publication failure recovery: " + ex);
            }
            finally
            {
                SetPublicationField("_lastDocName", savedDocName);
                GhLink.Unregister(tickStage);
                GhLink.Unregister(param);
                GhLink.Unregister(stage);
                GhLink.Stop();
                server.Dispose();
            }
        }

        private static object PublicationField(string name)
        {
            FieldInfo field = typeof(Publication).GetField(name,
                BindingFlags.NonPublic | BindingFlags.Static);
            if (field == null) throw new Exception("missing Publication." + name);
            return field.GetValue(null);
        }

        private static void SetPublicationField(string name, object value)
        {
            FieldInfo field = typeof(Publication).GetField(name,
                BindingFlags.NonPublic | BindingFlags.Static);
            if (field == null) throw new Exception("missing Publication." + name);
            field.SetValue(null, value);
        }

        private static bool LastSchemaContains(string key)
        {
            lock (LinkSync.State)
            {
                var schema = PublicationField("_lastSchema")
                    as Dictionary<string, string>;
                return schema != null && schema.ContainsKey(key);
            }
        }

        // ------------------------------------------------------------ helpers

        /// <summary>A receive-loop exception must stop the sender with its
        /// connection. Without the finally in GhLink.Loop the old sender stays
        /// alive across the reconnect and can steal the new connection's first
        /// publication.</summary>
        private static void RunSenderLifecycle()
        {
            System.Console.WriteLine("link sender lifecycle");
            Notes.Clear();
            var server = new FakeServer();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");
                Check("one sender after connect",
                    WaitFor(delegate { return GhLink.ActiveSenders == 1; }),
                    "senders=" + GhLink.ActiveSenders);
                // A reset, not a clean close: ReceiveBinary throws and Loop takes
                // its catch path, which must still stop the sender.
                server.ResetClient();
                Check("reset took the exception path",
                    WaitFor(delegate
                    {
                        CollectNotes();
                        return HasNote("connect failed");
                    }),
                    string.Join(" | ", Notes));
                Check("sender stops with the failed connection",
                    WaitFor(delegate { return GhLink.ActiveSenders == 0; }),
                    "senders=" + GhLink.ActiveSenders);
                server.Accept();
                ReadUntil(server, "hello");
                Check("one sender after reconnect",
                    WaitFor(delegate { return GhLink.ActiveSenders == 1; }),
                    "senders=" + GhLink.ActiveSenders);
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL sender lifecycle: " + ex);
            }
            finally
            {
                GhLink.Stop();
                server.Dispose();
            }
        }

        /// <summary>A write failure on the sender must tear this connection
        /// down, not just drop one frame: the blocked reader unblocks, the
        /// sender exits, the link reports disconnected, and the normal backoff
        /// reconnect starts a fresh connection with one sender.</summary>
        private static void RunSendFailure()
        {
            System.Console.WriteLine("link send failure");
            Notes.Clear();
            var server = new FakeServer();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");
                Check("one sender before the write failure",
                    WaitFor(delegate { return GhLink.ActiveSenders == 1; }),
                    "senders=" + GhLink.ActiveSenders);

                MiniWsClient client = null;
                lock (LinkSync.State)
                {
                    FieldInfo field = typeof(LinkConnection).GetField("_client",
                        BindingFlags.NonPublic | BindingFlags.Static);
                    client = field == null ? null : field.GetValue(null) as MiniWsClient;
                }
                Check("the connected client is available for the write fault",
                    client != null, "client missing");
                if (client == null) return;
                MiniWsTestFaults.FailWrites(client);

                GhLink.Enqueue(Frame(Header("request", "send-failure", "sha256:r1"),
                    MeshSections()));
                Check("a write failure is noted on the link",
                    WaitFor(delegate
                    {
                        CollectNotes();
                        return HasNote("send failed");
                    }),
                    string.Join(" | ", Notes));
                Check("a write failure clears the connected state",
                    WaitFor(delegate { return !GhLink.Connected; }),
                    "connected=" + GhLink.Connected);
                Check("a write failure stops the sender thread",
                    WaitFor(delegate { return GhLink.ActiveSenders == 0; }),
                    "senders=" + GhLink.ActiveSenders);
                Check("a write failure closes the failed socket",
                    server.DrainClosed(2000), "");

                // The normal backoff retry is now waiting in Connect for the
                // server's handshake. Accept it on a background thread so a
                // regression fails the check instead of hanging the suite.
                var acceptDone = new ManualResetEvent(false);
                Exception acceptError = null;
                var acceptThread = new Thread(delegate()
                {
                    try { server.Accept(); }
                    catch (Exception ex) { acceptError = ex; }
                    finally { acceptDone.Set(); }
                });
                acceptThread.IsBackground = true;
                acceptThread.Start();
                bool accepted = acceptDone.WaitOne(5000);
                Check("the link reconnects after the write failure",
                    accepted,
                    "error=" + (acceptError == null ? "(none)" : acceptError.Message));
                if (!accepted) return;

                ReadUntil(server, "hello");
                Check("the reconnected link is connected with one sender",
                    WaitFor(delegate { return GhLink.Connected && GhLink.Running; })
                    && WaitFor(delegate { return GhLink.ActiveSenders == 1; }),
                    "connected=" + GhLink.Connected + " running=" + GhLink.Running
                    + " senders=" + GhLink.ActiveSenders);
                CollectNotes();
                Check("the reconnect reports closure and the new link",
                    HasNote("connection closed; retrying") && HasNote("connected to"),
                    string.Join(" | ", Notes));
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL send failure: " + ex);
            }
            finally
            {
                GhLink.Stop();
                server.Dispose();
            }
        }

        /// <summary>Configure must move a live link: the old socket closes, the
        /// new one connects, and the first publication on it carries the same
        /// hello and schemas again. A settings component is not required for
        /// this path.</summary>
        private static void RunReconfigure()
        {
            System.Console.WriteLine("link reconfigure");
            var first = new FakeServer();
            var second = new FakeServer();
            var stageComponent = new TestComponent();
            var paramComponent = new TestComponent();
            try
            {
                GhLink.Configure("127.0.0.1", first.Port, false);
                GhLink.Start();
                first.Accept();
                ReadUntil(first, "hello");

                GhLink.Register(stageComponent);
                GhLink.Register(paramComponent);
                GhLink.PublishStageOut(stageComponent, "reconfigure", true);
                var declaration = new Dictionary<string, object>();
                declaration["id"] = "p1";
                declaration["label"] = "Port";
                declaration["type"] = "int";
                declaration["default"] = 1L;
                declaration["step"] = 1L;
                declaration["values"] = new List<object>();
                declaration["group"] = "";
                GhLink.PublishParam(paramComponent, "reconfigure", declaration);
                GhLink.Publish(null);
                ReadUntil(first, "hello");
                ReadUntil(first, "schema");

                string error;
                Check("configure accepts the new loopback port",
                    GhLink.Configure("127.0.0.1", second.Port, false, out error), error ?? "");
                Check("the old link closes", first.DrainClosed(3000), "");
                Check("configure updates the endpoint",
                    GhLink.Endpoint == "ws://127.0.0.1:" + second.Port + "/",
                    "endpoint=" + GhLink.Endpoint);
                Check("configure updates the port", GhLink.Port == second.Port,
                    "port=" + GhLink.Port);

                second.Accept();
                Dictionary<string, object> hello = ReadUntil(second, "hello");
                Check("the new link connects",
                    WaitFor(delegate { return GhLink.Connected; }),
                    "connected=" + GhLink.Connected);
                Check("hello is republished on the new link",
                    FindStage(hello, "reconfigure") != null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));
                Dictionary<string, object> schema = ReadUntil(second, "schema");
                Check("schema is republished on the new link",
                    (string)Json.Get(schema, "stage") == "reconfigure",
                    "stage=" + Json.Get(schema, "stage"));

                // An invalid host must not move the link off loopback.
                Check("configure rejects a remote host",
                    !GhLink.Configure("example.com", second.Port, false, out error),
                    "remote host was accepted");
                Check("a rejected configure keeps the endpoint",
                    GhLink.Endpoint == "ws://127.0.0.1:" + second.Port + "/",
                    "endpoint=" + GhLink.Endpoint);
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL link reconfigure: " + ex);
            }
            finally
            {
                GhLink.Unregister(stageComponent);
                GhLink.Unregister(paramComponent);
                GhLink.Stop();
                first.Dispose();
                second.Dispose();
            }
        }

        /// <summary>Publication reads a UI-thread units snapshot; the socket
        /// and sender never touch RhinoDoc. A unit change republishes hello.
        /// The thread id captured at registration is the one the UI-only
        /// methods assert on in debug builds.</summary>
        private static void RunUnitsSnapshot()
        {
            System.Console.WriteLine("link units snapshot");
            var server = new FakeServer();
            var component = new TestComponent();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");

                GhLink.Register(component);
                GhLink.PublishStageOut(component, "units-snapshot", true);
                GhLink.Publish(null);
                ReadUntil(server, "hello");

                Check("registration captures the UI thread",
                    GhLink.UiThreadId == Thread.CurrentThread.ManagedThreadId
                    && GhLink.IsUiThread,
                    "captured=" + GhLink.UiThreadId + " current="
                    + Thread.CurrentThread.ManagedThreadId);
                bool workerIsUi = true;
                var worker = new Thread(delegate() { workerIsUi = GhLink.IsUiThread; });
                worker.IsBackground = true;
                worker.Start();
                worker.Join();
                Check("a socket-like thread is not the UI thread", !workerIsUi, "");

                Publication.SetUnitsSnapshotForTest("Millimeters", 1000.0);
                GhLink.Publish(null);
                Dictionary<string, object> hello = ReadUntil(server, "hello");
                Check("hello publishes the cached unit name",
                    (string)Json.Get(hello, "doc_units") == "Millimeters",
                    "doc_units=" + Json.Get(hello, "doc_units"));
                Check("the cached document scale is returned",
                    GhLink.DocumentScale() == 1000.0,
                    "scale=" + GhLink.DocumentScale());

                Publication.SetUnitsSnapshotForTest("Meters", 1.0);
                GhLink.Publish(null);
                hello = ReadUntil(server, "hello");
                Check("a unit change republishes hello",
                    (string)Json.Get(hello, "doc_units") == "Meters"
                    && GhLink.DocumentScale() == 1.0,
                    "doc_units=" + Json.Get(hello, "doc_units")
                    + " scale=" + GhLink.DocumentScale());
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL units snapshot: " + ex);
            }
            finally
            {
                GhLink.Unregister(component);
                GhLink.Stop();
                server.Dispose();
            }
        }

        /// <summary>Stop during a blocked WebSocket handshake, then an
        /// immediate restart. When the stale handshake finally completes it
        /// must not adopt the socket, revive the connection, publish, or clear
        /// the new worker's outbox.</summary>
        private static void RunStopDuringHandshake()
        {
            System.Console.WriteLine("link stop during handshake");
            var stalled = new FakeServer();
            var live = new FakeServer();
            var component = new TestComponent();
            try
            {
                GhLink.Configure("127.0.0.1", stalled.Port, false);
                GhLink.Start();
                GhLink.Register(component);
                GhLink.PublishStageOut(component, "stop-handshake", true);
                stalled.AcceptHandshakeOnly();
                Thread.Sleep(150);

                GhLink.Stop();
                Check("stop returns while the handshake is blocked",
                    !GhLink.Running && !GhLink.Connected,
                    "running=" + GhLink.Running + " connected=" + GhLink.Connected);

                // Immediate restart against a fresh server while the old
                // worker is still blocked in its handshake.
                string error;
                Check("configure after stop accepts the new endpoint",
                    GhLink.Configure("127.0.0.1", live.Port, false, out error),
                    error ?? "");
                GhLink.Start();
                live.Accept();
                Dictionary<string, object> hello = ReadUntil(live, "hello");
                Check("the restarted link publishes hello",
                    FindStage(hello, "stop-handshake") != null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));
                Check("the restarted link has one sender",
                    WaitFor(delegate { return GhLink.ActiveSenders == 1; }),
                    "senders=" + GhLink.ActiveSenders);

                // Complete the handshake the stopped worker is blocked on.
                // Its Connect returns now; the worker token must reject it.
                stalled.CompleteHandshake();
                Check("the stale connect publishes no hello",
                    NoFrameOfTypeBeforeClose(stalled, "hello", 800), "");
                Thread.Sleep(150);
                Check("the stale connect leaves the new link connected",
                    GhLink.Connected && GhLink.Running && GhLink.ActiveSenders == 1,
                    "connected=" + GhLink.Connected + " running=" + GhLink.Running
                    + " senders=" + GhLink.ActiveSenders);
                Check("the stale socket closes",
                    stalled.DrainClosed(3000), "");

                // The new session's outbox is intact: a new claim republishes.
                GhLink.PublishStageOut(component, "stop-handshake-2", true);
                GhLink.Publish(null);
                hello = ReadUntil(live, "hello");
                Check("the new link still publishes after the stale connect",
                    FindStage(hello, "stop-handshake-2") != null,
                    "stages=" + Json.WriteCanonical(Json.Get(hello, "stages")));
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL stop during handshake: " + ex);
            }
            finally
            {
                GhLink.Unregister(component);
                GhLink.Stop();
                stalled.Dispose();
                live.Dispose();
            }
        }

        /// <summary>A slow solve must not be scheduled a second time by the
        /// 250 ms retry loop; the attempt budget stays for a delegate that never
        /// starts, and a lost SolutionEnd is recovered by the watchdog.</summary>
        private static void RunSolveRetry()
        {
            System.Console.WriteLine("link solve retry");
            // Retry belongs to a key an enabled Stage Out can answer; a
            // one-way key is never retried. Give the harness stages a real
            // Stage Out claim so this case still exercises the retry path.
            var retryOut = new TestComponent();
            var idleOut = new TestComponent();
            GhLink.Register(retryOut);
            GhLink.Register(idleOut);
            GhLink.PublishStageOut(retryOut, "retry-test", true);
            GhLink.PublishStageOut(idleOut, "no-request-retry-test", true);
            try
            {
                RunSolveRetryChecks();
            }
            finally
            {
                GhLink.Unregister(retryOut);
                GhLink.Unregister(idleOut);
            }
        }

        private static void RunSolveRetryChecks()
        {
            StageSlot slot = GhLink.Slot("retry-test");
            slot.Rid = "sha256:retry-test";
            slot.Status = "waiting";
            slot.RequestedAt = DateTime.UtcNow.AddSeconds(-1);
            slot.ResolveAttempts = 0;
            slot.SolveInFlight = true;
            slot.SolveStartedAt = DateTime.UtcNow;
            int retries = GhLink.RetryRequests;
            GhLink.RetryStaleSolves();
            Check("in-flight solve is not retried",
                slot.ResolveAttempts == 0 && GhLink.RetryRequests == retries,
                "attempts=" + slot.ResolveAttempts + " retries=" + GhLink.RetryRequests);

            slot.SolveInFlight = false;
            GhLink.RetryStaleSolves();
            Check("waiting solve is retried once",
                slot.ResolveAttempts == 1 && GhLink.RetryRequests == retries + 1,
                "attempts=" + slot.ResolveAttempts + " retries=" + GhLink.RetryRequests);

            slot.ResolveAttempts = 0;
            slot.RequestedAt = DateTime.UtcNow.AddSeconds(-1);
            slot.SolveInFlight = true;
            slot.SolveStartedAt = DateTime.UtcNow.AddSeconds(-31);
            GhLink.RetryStaleSolves();
            Check("a lost SolutionEnd does not block the retry",
                slot.ResolveAttempts == 1, "attempts=" + slot.ResolveAttempts);

            // A stage with no request (a document-wide solve ran it before any
            // request named it) must not look like a stalled request.
            StageSlot idle = GhLink.Slot("no-request-retry-test");
            idle.Rid = "";
            idle.Status = "waiting";
            idle.RequestedAt = DateTime.UtcNow.AddSeconds(-1);
            idle.ResolveAttempts = 0;
            idle.SolveInFlight = false;
            retries = GhLink.RetryRequests;
            GhLink.RetryStaleSolves();
            Check("a slot without a request is not retried",
                idle.ResolveAttempts == 0 && GhLink.RetryRequests == retries,
                "attempts=" + idle.ResolveAttempts + " retries=" + GhLink.RetryRequests);

            // The retry path queues the waiting (key, rid) pair; the next
            // scheduled delegate consumes it as the active request context.
            Check("a retried request is queued",
                RequestScheduler.BeginRequestSolveForTest(), "no request context started");
            Check("the retried rid is pinned",
                slot.SolveRid == "sha256:retry-test", "solve rid=" + slot.SolveRid);
            Check("the retried stage is request-driven",
                GhLink.ShouldAnswer("retry-test"), "");
            RequestScheduler.EndRequestSolveForTest();
        }

        /// <summary>The scheduled delegate's pending-to-active handoff without
        /// a GH document: requests coalesce, only named keys are pinned and
        /// answer, and finishing the batch clears only those keys.</summary>
        private static void RunRequestContext()
        {
            System.Console.WriteLine("link request context");
            StageSlot first = GhLink.Slot("context-a");
            first.Rid = "sha256:context-a1";
            first.Status = "waiting";
            StageSlot second = GhLink.Slot("context-b");
            second.Rid = "sha256:context-b1";
            second.Status = "waiting";
            StageSlot bystander = GhLink.Slot("context-idle");
            bystander.Rid = "sha256:context-idle";
            bystander.Status = "waiting";
            StageSlot queued = GhLink.Slot("context-queued");
            queued.Rid = "sha256:context-queued";
            queued.Status = "waiting";

            // Two requests for one key collapse to the latest rid before the
            // delegate starts; the other key joins the same batch. Each
            // RequestStage follows the slot update the receive path makes.
            GhLink.RequestStage("context-a", "sha256:context-a1");
            first.Rid = "sha256:context-a2";
            GhLink.RequestStage("context-a", "sha256:context-a2");
            GhLink.RequestStage("context-b", "sha256:context-b1");

            // A retry captured before the slot moved on must not overwrite the
            // newer rid in the pending map.
            first.Rid = "sha256:context-a3";
            GhLink.RequestStage("context-a", "sha256:context-a2");
            first.Rid = "sha256:context-a2";

            Check("a request batch starts", RequestScheduler.BeginRequestSolveForTest(), "");
            Check("a second delegate finds no batch",
                !RequestScheduler.BeginRequestSolveForTest(), "");
            Check("the requested key is pinned", first.SolveRid == "sha256:context-a2",
                "solve rid=" + first.SolveRid);
            Check("the other requested key is pinned", second.SolveRid == "sha256:context-b1",
                "solve rid=" + second.SolveRid);
            Check("an unrelated key is not pinned",
                string.IsNullOrEmpty(bystander.SolveRid), "solve rid=" + bystander.SolveRid);
            Check("a requested key answers",
                GhLink.ShouldAnswer("context-a") && GhLink.ShouldAnswer("context-b"), "");
            // A source shared with a requested stage can recompute another
            // Stage Out in this solve. It may answer (with its own rid) when it
            // has no newer request queued, so Blender sees a changed dependent
            // output instead of Grasshopper updating alone.
            Check("a dependent key with no queued request may answer",
                GhLink.ShouldAnswer("context-idle"), "");
            GhLink.RequestStage("context-queued", "sha256:context-queued");
            Check("a key with a newer request queued does not answer",
                !GhLink.ShouldAnswer("context-queued"), "");
            Check("only a requested key is request-driven",
                GhLink.IsRequestDriven("context-a") && !GhLink.IsRequestDriven("context-idle"), "");
            Check("the answer rid is the pinned request",
                GhLink.AnswerRid(first) == "sha256:context-a2", "rid=" + GhLink.AnswerRid(first));

            // A user-driven Stage Out whose answer is unchanged is quiet; a
            // request-driven one always answers.
            first.MarkSent("sha256:context-a2", "sha256:out");
            Check("an unchanged user answer is not re-sent",
                !first.ShouldSend("sha256:context-a2", "sha256:out", false), "");
            Check("a changed user answer is sent",
                first.ShouldSend("sha256:context-a2", "sha256:out2", false), "");
            Check("a request-driven answer is always sent",
                first.ShouldSend("sha256:context-a2", "sha256:out", true), "");

            bystander.SolveInFlight = true;
            bystander.SolveStartedAt = DateTime.UtcNow;
            RequestScheduler.EndRequestSolveForTest();
            Check("finishing clears the first requested key",
                string.IsNullOrEmpty(first.SolveRid) && !first.SolveInFlight, "");
            Check("finishing clears the second requested key",
                string.IsNullOrEmpty(second.SolveRid) && !second.SolveInFlight, "");
            Check("finishing leaves an unrelated key alone",
                bystander.SolveInFlight, "");
            Check("after the batch a user solve answers any stage",
                GhLink.ShouldAnswer("context-idle")
                && GhLink.AnswerRid(bystander) == "sha256:context-idle",
                "rid=" + GhLink.AnswerRid(bystander));
            bystander.SolveInFlight = false;
            bystander.SolveStartedAt = DateTime.MinValue;

            // The queued request is the next batch: there it is requested and
            // pins its own rid, so its answer is not mislabeled.
            Check("the queued request starts the next batch",
                RequestScheduler.BeginRequestSolveForTest(), "");
            Check("the queued key answers in its own batch",
                GhLink.ShouldAnswer("context-queued")
                && GhLink.AnswerRid(queued) == "sha256:context-queued",
                "rid=" + GhLink.AnswerRid(queued));
            RequestScheduler.EndRequestSolveForTest();
        }

        /// <summary>A solve batch reads one immutable input snapshot per key.
        /// A newer request updates the accepted slot and queues the next batch
        /// (latest wins) without changing the in-flight rid, params or frame;
        /// no second solve starts before SolutionEnd. A refused ref cancels the
        /// active snapshot, and a full resend before the batch ends waits for
        /// its own next batch instead of leaking into the cancelled solve.</summary>
        private static void RunSolveSnapshotIsolation()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("solve input snapshot");
            var server = new FakeServer();
            var inOwner = new TestComponent();
            var outOwner = new TestComponent();
            try
            {
                GhLink.Configure("127.0.0.1", server.Port, false);
                GhLink.Start();
                server.Accept();
                ReadUntil(server, "hello");

                const string key = "snapshot-state";
                const string ridA = "sha256:snapshot-a";
                const string ridB = "sha256:snapshot-b";
                const string ridC = "sha256:snapshot-c";
                const string ridD = "sha256:snapshot-d";
                const string ridE = "sha256:snapshot-refused";
                const string ridF = "sha256:snapshot-f";
                GhLink.Register(inOwner);
                GhLink.Register(outOwner);
                GhLink.PublishStageIn(inOwner, key, true);
                GhLink.PublishStageOut(outOwner, key, true);
                GhLink.Publish(null);
                ReadUntil(server, "hello");

                SendSnapshotFull(server, key, ridA, "sha256:hash-a", 1.0);
                Check("snapshot request A fills the slot",
                    WaitFor(delegate
                    {
                        StageSlot current = GhLink.FindSlot(key);
                        return current != null && current.Frame.Rid == ridA
                            && SnapshotParam(current, 1.0);
                    }), "slot not filled");
                StageSlot slot = GhLink.FindSlot(key);

                Check("snapshot batch A starts", RequestScheduler.BeginRequestSolveForTest(), "");
                Check("snapshot batch A pins its full input",
                    slot.SolveRid == ridA && GhLink.AnswerRid(slot) == ridA
                    && SnapshotInputIs(slot, ridA, 1.0, "sha256:hash-a"),
                    "rid=" + slot.SolveRid + " answer=" + GhLink.AnswerRid(slot));

                // Request B arrives while A is still solving: accepted state
                // moves on, the in-flight snapshot does not.
                SendSnapshotFull(server, key, ridB, "sha256:hash-b", 2.0);
                Check("mid-solve request B updates the accepted slot",
                    WaitFor(delegate
                    {
                        return slot.Rid == ridB && slot.Frame.Rid == ridB
                            && slot.Frame.GeometryHash == "sha256:hash-b"
                            && SnapshotParam(slot, 2.0)
                            && slot.Status == "waiting";
                    }), "accepted state did not move");
                Check("mid-solve request B leaves batch A's input untouched",
                    slot.SolveRid == ridA && GhLink.AnswerRid(slot) == ridA
                    && SnapshotInputIs(slot, ridA, 1.0, "sha256:hash-a"),
                    "input changed");
                Check("mid-solve request B queues but starts no second solve",
                    !RequestScheduler.BeginRequestSolveForTest(), "a second batch started");

                // Request C supersedes B for the next batch (latest wins). The
                // active solve still reads A.
                SendSnapshotFull(server, key, ridC, "sha256:hash-c", 3.0);
                Check("a later mid-solve request C replaces the next batch",
                    WaitFor(delegate
                    {
                        return slot.Rid == ridC && slot.Frame.Rid == ridC
                            && SnapshotParam(slot, 3.0);
                    }), "accepted state did not move to C");
                Check("mid-solve requests B and C leave batch A pinned",
                    slot.SolveRid == ridA && GhLink.AnswerRid(slot) == ridA
                    && SnapshotInputIs(slot, ridA, 1.0, "sha256:hash-a")
                    && GhLink.ShouldAnswer(key) && GhLink.IsRequestDriven(key)
                    && !RequestScheduler.BeginRequestSolveForTest(),
                    "batch A changed");

                RequestScheduler.EndRequestSolveForTest();
                Check("finishing batch A releases its snapshot",
                    string.IsNullOrEmpty(slot.SolveRid)
                    && !GhLink.IsRequestDriven(key)
                    && SnapshotAcceptedIs(slot, ridC, 3.0, "sha256:hash-c"),
                    "rid=" + slot.SolveRid);
                Check("the next batch starts only after A finishes",
                    RequestScheduler.BeginRequestSolveForTest(), "batch C did not start");
                Check("next batch C pins C's full input, not B",
                    slot.SolveRid == ridC && GhLink.AnswerRid(slot) == ridC
                    && SnapshotInputIs(slot, ridC, 3.0, "sha256:hash-c"),
                    "rid=" + slot.SolveRid);
                RequestScheduler.EndRequestSolveForTest();
                Check("one solve per queued request",
                    !RequestScheduler.BeginRequestSolveForTest(), "an extra solve was queued");

                // A refused ref drops the active solve. A full resend before
                // the old batch ends must not leak the new frame into it; the
                // resend still gets its own batch after SolutionEnd.
                SendSnapshotFull(server, key, ridD, "sha256:hash-d", 4.0);
                Check("refusal setup accepts D",
                    WaitFor(delegate
                    {
                        return slot.Rid == ridD && slot.Frame.Rid == ridD
                            && SnapshotParam(slot, 4.0);
                    }), "D not accepted");
                Check("refusal setup starts batch D",
                    RequestScheduler.BeginRequestSolveForTest(), "");
                SendSnapshotRef(server, key, ridE, "sha256:not-held", 9.0);
                Dictionary<string, object> refusal = ReadUntil(server, "error");
                Check("refused ref still answers unknown_ref",
                    (string)Json.Get(refusal, "code") == "unknown_ref"
                    && (string)Json.Get(refusal, "stage") == key
                    && (string)Json.Get(refusal, "rid") == ridE,
                    "error=" + Json.WriteCanonical(refusal));
                Check("refused ref cancels active solve D",
                    WaitFor(delegate
                    {
                        return slot.Status == "unknown_ref"
                            && string.IsNullOrEmpty(slot.SolveRid)
                            && GhLink.AnswerRid(slot) == ""
                            && !GhLink.ShouldAnswer(key);
                    }), "solve did not drop");

                SendSnapshotFull(server, key, ridF, "sha256:hash-f", 5.0);
                Check("full resend mid-batch restores accepted F",
                    WaitFor(delegate
                    {
                        return slot.Rid == ridF && slot.Frame.Rid == ridF
                            && SnapshotParam(slot, 5.0)
                            && !slot.GeometryInvalid && slot.Status == "waiting";
                    }), "F not accepted");
                int cancelledEpoch;
                HeldFrame cancelledFrame = GhLink.ReadFrame(slot, out cancelledEpoch);
                Check("cancelled batch D stays empty, not F",
                    !GhLink.HasFrame(cancelledFrame)
                    && !GhLink.ShouldAnswer(key)
                    && GhLink.AnswerRid(slot) == ridF
                    && !GhLink.IsRequestDriven(key)
                    && !RequestScheduler.BeginRequestSolveForTest(),
                    "frame=" + (GhLink.HasFrame(cancelledFrame) ? "held" : "empty")
                    + " answer=" + GhLink.AnswerRid(slot));

                RequestScheduler.EndRequestSolveForTest();
                Check("finishing cancelled batch clears its marker",
                    SnapshotAcceptedIs(slot, ridF, 5.0, "sha256:hash-f")
                    && RequestScheduler.BeginRequestSolveForTest(),
                    "F batch did not start");
                Check("recovered batch F pins F's full input",
                    slot.SolveRid == ridF && GhLink.AnswerRid(slot) == ridF
                    && SnapshotInputIs(slot, ridF, 5.0, "sha256:hash-f"),
                    "rid=" + slot.SolveRid);
                RequestScheduler.EndRequestSolveForTest();
            }
            catch (Exception ex)
            {
                _failures++;
                System.Console.WriteLine("FAIL solve input snapshot: " + ex);
            }
            finally
            {
                GhLink.Unregister(inOwner);
                GhLink.Unregister(outOwner);
                GhLink.Stop();
                server.Dispose();
            }
        }

        private static Dictionary<string, object> WelcomeHeader(string app)
        {
            var header = new Dictionary<string, object>();
            header["type"] = "welcome";
            header["app"] = app;
            return header;
        }

        private static Dictionary<string, object> VersionErrorHeader(string detail)
        {
            var header = new Dictionary<string, object>();
            header["type"] = "error";
            header["code"] = "version_mismatch";
            header["message"] = detail;
            return header;
        }

        /// <summary>The Grasshopper half of the protocol §8 version handshake:
        /// forward-compatible newer and 2-minor-backwards older peers warn,
        /// identical versions are silent, legacy peers without welcome warn,
        /// malformed welcome and version_mismatch are terminal and stop retry.</summary>
        private static void RunVersionHandshake()
        {
            System.Console.WriteLine();
            System.Console.WriteLine("version handshake");

            // Compatible same-version welcome was checked on the main link.
            // Newer and two-minor-older peers both connect with a warning.
            string[] peers = new string[]
            {
                "9.9.9", Compatibility.FloorVersion(Compatibility.AppVersion),
            };
            string[] warningFragments = new string[]
            {
                "newer than plugin", "older than plugin",
            };
            string[] warningChecks = new string[]
            {
                "behavior may differ", "within 2 minor versions",
            };
            for (int i = 0; i < peers.Length; i++)
            {
                var server = new FakeServer();
                try
                {
                    GhLink.Configure("127.0.0.1", server.Port, false);
                    GhLink.Start();
                    server.Accept();
                    ReadUntil(server, "hello");
                    server.Send(Frame(WelcomeHeader(peers[i]), null));
                    Check("welcome " + peers[i] + ": connects with warning",
                        WaitFor(delegate
                        {
                            return GhLink.PeerApp == peers[i]
                                && GhLink.VersionWarning.IndexOf(warningFragments[i],
                                    StringComparison.Ordinal) >= 0
                                && GhLink.VersionWarning.IndexOf(warningChecks[i],
                                    StringComparison.Ordinal) >= 0
                                && GhLink.VersionError == "";
                        }),
                        "peer=" + GhLink.PeerApp + " warning=" + GhLink.VersionWarning
                        + " error=" + GhLink.VersionError);
                }
                catch (Exception ex)
                {
                    _failures++;
                    System.Console.WriteLine("FAIL version handshake peer warning: " + ex);
                }
                finally
                {
                    GhLink.Stop();
                    server.Dispose();
                }
            }

            // A legacy add-on sends no welcome; the first valid frame marks the
            // connection as a legacy peer and warns.
            {
                var server = new FakeServer();
                try
                {
                    GhLink.Configure("127.0.0.1", server.Port, false);
                    GhLink.Start();
                    server.Accept();
                    ReadUntil(server, "hello");
                    server.Send(FrameWithHeader("{\"type\":\"ping\",\"v\":1}"));
                    Check("a legacy add-on warns without a welcome",
                        WaitFor(delegate
                        {
                            return GhLink.VersionWarning.IndexOf(
                                "did not complete the version handshake",
                                StringComparison.Ordinal) >= 0
                                && GhLink.VersionWarning.IndexOf("behavior may differ",
                                    StringComparison.Ordinal) >= 0
                                && GhLink.VersionError == "";
                        }),
                        "warning=" + GhLink.VersionWarning + " error=" + GhLink.VersionError);
                }
                catch (Exception ex)
                {
                    _failures++;
                    System.Console.WriteLine("FAIL version handshake legacy warning: " + ex);
                }
                finally
                {
                    GhLink.Stop();
                    server.Dispose();
                }
            }

            // A malformed welcome is terminal: the error is visible and the
            // worker stops instead of reconnecting.
            {
                var server = new FakeServer();
                try
                {
                    GhLink.Configure("127.0.0.1", server.Port, false);
                    GhLink.Start();
                    server.Accept();
                    ReadUntil(server, "hello");
                    server.Send(Frame(WelcomeHeader("not-a-version"), null));
                    Check("a malformed welcome is a terminal version error",
                        WaitFor(delegate
                        {
                            return GhLink.VersionError.IndexOf("invalid handshake version",
                                StringComparison.Ordinal) >= 0;
                        }),
                        "error=" + GhLink.VersionError);
                    server.ResetClient();
                    Check("a malformed welcome stops the worker",
                        WaitFor(delegate { return !GhLink.Running; }),
                        "running=" + GhLink.Running);
                }
                catch (Exception ex)
                {
                    _failures++;
                    System.Console.WriteLine("FAIL version handshake malformed welcome: " + ex);
                }
                finally
                {
                    GhLink.Stop();
                    server.Dispose();
                }
            }

            // version_mismatch from Blender is terminal and persistent.
            {
                var server = new FakeServer();
                try
                {
                    GhLink.Configure("127.0.0.1", server.Port, false);
                    GhLink.Start();
                    server.Accept();
                    ReadUntil(server, "hello");
                    server.Send(Frame(VersionErrorHeader("plugin 0.6.0 is too old"), null));
                    Check("version_mismatch is reported as a terminal error",
                        WaitFor(delegate
                        {
                            return GhLink.VersionError.IndexOf("too old",
                                StringComparison.Ordinal) >= 0
                                && GhLink.VersionWarning == "";
                        }),
                        "error=" + GhLink.VersionError);
                    server.ResetClient();
                    Check("version_mismatch stops the worker",
                        WaitFor(delegate { return !GhLink.Running; }),
                        "running=" + GhLink.Running);
                    GhLink.Start();
                    Thread.Sleep(150);
                    Check("terminal mismatch does not restart on Start",
                        GhLink.Running == false
                        && GhLink.VersionError.IndexOf("too old", StringComparison.Ordinal) >= 0,
                        "a blocked link restarted");
                    GhLink.Stop();
                    Check("explicit Stop clears the version error",
                        GhLink.VersionError == "", "error=" + GhLink.VersionError);
                }
                catch (Exception ex)
                {
                    _failures++;
                    System.Console.WriteLine("FAIL version handshake mismatch: " + ex);
                }
                finally
                {
                    GhLink.Stop();
                    server.Dispose();
                }
            }
        }

        private static void SendSnapshotFull(FakeServer server, string key, string rid,
                                             string hash, double parameter)
        {
            var header = Header("request", key, rid);
            header["geom"] = Geom("full", hash);
            var parameters = new Dictionary<string, object>();
            parameters["p"] = parameter;
            header["params"] = parameters;
            server.Send(Frame(header, MeshSections()));
        }

        private static void SendSnapshotRef(FakeServer server, string key, string rid,
                                            string hash, double parameter)
        {
            var header = Header("request", key, rid);
            header["geom"] = Geom("ref", hash);
            var parameters = new Dictionary<string, object>();
            parameters["p"] = parameter;
            header["params"] = parameters;
            server.Send(Frame(header, null));
        }

        private static bool SnapshotParam(StageSlot slot, double expected)
        {
            if (slot == null || slot.Params == null) return false;
            object raw;
            if (!slot.Params.TryGetValue("p", out raw)) return false;
            return Convert.ToDouble(raw,
                System.Globalization.CultureInfo.InvariantCulture) == expected;
        }

        private static bool SnapshotInputIs(StageSlot slot, string rid,
            double parameter, string hash)
        {
            SolveInput input = GhLink.ReadSolveInput(slot);
            if (input == null || input.Rid != rid || input.Frame == null
                || input.Frame.Rid != rid || input.Frame.GeometryHash != hash)
                return false;
            object raw;
            if (!input.Parameters.TryGetValue("p", out raw)) return false;
            return Convert.ToDouble(raw,
                System.Globalization.CultureInfo.InvariantCulture) == parameter;
        }

        private static bool SnapshotAcceptedIs(StageSlot slot, string rid,
            double parameter, string hash)
        {
            int epoch;
            HeldFrame frame = GhLink.ReadFrame(slot, out epoch);
            if (frame == null || frame.Rid != rid || frame.GeometryHash != hash
                || !SnapshotParam(slot, parameter))
                return false;
            SolveInput input = GhLink.ReadSolveInput(slot);
            return input.Rid == rid && input.Frame.GeometryHash == hash;
        }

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

        private static Dictionary<string, object> Header(string type, string stage, string rid)
        {
            var header = new Dictionary<string, object>();
            header["type"] = type;
            header["stage"] = stage;
            header["rid"] = rid;
            return header;
        }

        private static Dictionary<string, object> Geom(string mode, string hash)
        {
            var geom = new Dictionary<string, object>();
            geom["mode"] = mode;
            geom["hash"] = hash;
            return geom;
        }

        private static byte[] Frame(Dictionary<string, object> header, List<Section> sections)
        {
            return FrameCodec.Encode(header, sections);
        }

        private static List<Section> MeshSections()
        {
            return new List<Section>
            {
                Section.Floats("mesh.verts", new float[] { 0, 0, 0, 1, 0, 0, 0, 1, 0 }),
                Section.U32("mesh.face_counts", new uint[] { 3 }),
                Section.U32("mesh.face_indices", new uint[] { 0, 1, 2 }),
            };
        }

        private static byte[] FrameWithHeader(string text)
        {
            byte[] head = Encoding.UTF8.GetBytes(text);
            var frame = new byte[4 + head.Length];
            frame[0] = (byte)(head.Length & 0xFF);
            frame[1] = (byte)((head.Length >> 8) & 0xFF);
            frame[2] = (byte)((head.Length >> 16) & 0xFF);
            frame[3] = (byte)((head.Length >> 24) & 0xFF);
            Buffer.BlockCopy(head, 0, frame, 4, head.Length);
            return frame;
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

        private static void CollectNotes()
        {
            Notes.AddRange(GhLink.TakeNotes());
        }

        private static bool HasNote(string fragment)
        {
            foreach (string note in Notes)
                if (note.IndexOf(fragment, StringComparison.Ordinal) >= 0) return true;
            return false;
        }

        /// <summary>Reads frames until one of the wanted type arrives, skipping
        /// the sender's heartbeat republishes (hello/schema). Throws when the
        /// deadline passes, so a broken exchange stops the script loudly
        /// instead of cascading null dereferences.</summary>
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
                string got = Json.GetString(decoded.Header, "type");
                if (got == type) return decoded.Header;
            }
            throw new Exception("timed out waiting for a " + type + " frame");
        }

        /// <summary>True when no `error` frame arrives within the window; the
        /// heartbeat's hello/schema frames are ignored.</summary>
        private static bool NoErrorFrame(FakeServer server, int windowMs)
        {
            return NoFrameOfType(server, "error", windowMs);
        }

        /// <summary>True when no frame of one type arrives within the window.</summary>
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

        /// <summary>Like <see cref="NoFrameOfType"/>, but a close without the
        /// frame counts as success: a stale worker that correctly rejects its
        /// socket closes it without publishing anything.</summary>
        private static bool NoFrameOfTypeBeforeClose(FakeServer server, string type, int windowMs)
        {
            DateTime end = DateTime.UtcNow.AddMilliseconds(windowMs);
            while (DateTime.UtcNow < end)
            {
                bool closed;
                byte[] frame = server.TryReadFrame(100, out closed);
                if (frame == null)
                {
                    if (closed) return true;
                    continue;
                }
                var decoded = FrameCodec.Decode(frame);
                if (Json.GetString(decoded.Header, "type") == type) return false;
            }
            return true;
        }

        // -------------------------------------------------------- fake server

        /// <summary>A GH_Component that does nothing, for registration only:
        /// pulling in the product components would pull their whole dependency
        /// set into this exe, and GhLink only needs a component to name as the
        /// solve origin.</summary>
        private sealed class TestComponent : GH_Component
        {
            public TestComponent()
                : base("Link Test", "Link Test", "test double", "Stageloom", "Tests")
            {
            }

            public override Guid ComponentGuid
            {
                get { return new Guid("c5d6e7f8-0000-4000-8000-00000000ffff"); }
            }

            protected override void RegisterInputParams(GH_InputParamManager p) { }

            protected override void RegisterOutputParams(GH_OutputParamManager p) { }

            protected override void SolveInstance(IGH_DataAccess da) { }
        }
    }
}
