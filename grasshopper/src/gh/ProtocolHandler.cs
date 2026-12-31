// Inbound protocol: frame decode, request/error dispatch and capability state.
// Bad frames never tear down a healthy connection: bad_frame is a local note,
// proto_mismatch/too_large are answered with an error frame, and a full request
// replaces the frame atomically while a ref reuses it with a new rid.

using System;
using System.Collections.Generic;
using Stageloom.Core;

namespace Stageloom
{
    internal static class ProtocolHandler
    {
        // The capabilities this client advertises in hello (protocol §4.1, §8).
        internal const string Blocks2Capability = "blocks/2";
        internal const string Objects1Capability = ObjectMetadata.Objects1Capability;
        internal const string Handshake1Capability = Compatibility.HandshakeCapability;

        private static HashSet<string> _peerCaps = new HashSet<string>();

        internal static bool PeerSupports(string capability)
        {
            lock (LinkSync.State) { return _peerCaps.Contains(capability); }
        }

        internal static void ResetPeerCapsLocked()
        {
            _peerCaps = new HashSet<string>();
        }

        internal static void HandleFrame(byte[] frame, LinkWorker worker)
        {
            DecodedFrame decoded;
            try
            {
                decoded = FrameCodec.Decode(frame);
            }
            catch (FrameException ex)
            {
                LinkNotes.Add("bad frame (" + ex.Code + "): " + ex.Message);
                if (ex.Code == "proto_mismatch")
                    LinkConnection.NoteProtocolMismatch(
                        "protocol version mismatch: " + ex.Message, worker);
                // The two failures the peer can act on are answered before the
                // frame is dropped. bad_frame stays a local note.
                if (ex.Code == "proto_mismatch" || ex.Code == "too_large") LinkOutbox.Enqueue(ErrorFrame(ex.Code, ex.Message, null, null));
                return;
            }
            catch (JsonException ex)
            {
                LinkNotes.Add("bad frame json: " + ex.Message);
                return;
            }
            catch (Exception ex)
            {
                // Anything reaching here is a decoder gap; note and keep reading.
                LinkNotes.Add("bad frame (" + ex.GetType().Name + "): "
                    + ErrorText.FirstLine(ex));
                return;
            }
            Handle(decoded, worker);
        }

        private static void Handle(DecodedFrame decoded, LinkWorker worker)
        {
            Dictionary<string, object> header = decoded.Header;
            string type = Json.GetString(header, "type");

            if (type == "welcome")
            {
                LinkConnection.HandleWelcome(header, worker);
                return;
            }

            if (type == "error")
            {
                // A protocol error from Blender (protocol §4.6). Surface it on
                // the stage, not only in the log.
                string stageKey = Json.GetString(header, "stage");
                string problem = Json.GetString(header, "code");
                string detail = Json.GetString(header, "message");
                if (problem == "version_mismatch")
                {
                    string refusal = string.IsNullOrEmpty(detail)
                        ? "version mismatch"
                        : "version mismatch: " + detail;
                    LinkConnection.FailVersion(refusal, worker);
                    return;
                }
                LinkConnection.NoteLegacyIfNeeded(worker);
                StageSlot target = string.IsNullOrEmpty(stageKey)
                    ? null
                    : StageRegistry.FindSlot(stageKey);
                if (target != null)
                {
                    lock (LinkSync.State) { target.ApplyProtocolError(problem + ": " + detail); }
                }
                LinkNotes.Add("protocol error " + problem + ": " + detail);
                return;
            }

            if (type != "request")
            {
                LinkConnection.NoteLegacyIfNeeded(worker);
                LinkNotes.Add("ignoring message type " + type);
                return;
            }
            LinkConnection.NoteLegacyIfNeeded(worker);

            HashSet<string> peerCaps = ReadCaps(header);
            lock (LinkSync.State) { _peerCaps = peerCaps; }

            string key = Json.GetString(header, "stage");
            string rid = Json.GetString(header, "rid");
            if (string.IsNullOrEmpty(key))
            {
                LinkNotes.Add("request without a stage key");
                return;
            }
            var geom = Json.Get(header, "geom") as Dictionary<string, object>;
            string mode = geom == null ? null : Json.GetString(geom, "mode");
            string hash = geom == null ? null : Json.GetString(geom, "hash");

            StageSlot slot = null;
            bool noComponents = false;
            bool removedKey = false;
            string conflict = "";
            lock (LinkSync.State)
            {
                // A key two documents claim has no proven owner. Refuse it
                // before a slot is touched.
                if (StageRegistry.TryGetConflictLocked(key, out conflict))
                {
                }
                else if (!StageRegistry.HasOwnerLocked(key)
                         && StageRegistry.IsRemovedLocked(key))
                {
                    removedKey = true;
                }
                else
                {
                    Guid ownerId = Guid.Empty;
                    bool owned = StageRegistry.TryGetOwnerLocked(key, out ownerId);
                    slot = StageRegistry.FindSlotLocked(ownerId, key);
                    if (slot == null)
                    {
                        // No component means no key can ever be claimed; do not
                        // grow the registry for a request nothing can answer.
                        if (!StageRegistry.HasComponentsLocked()) { noComponents = true; }
                        else
                        {
                            slot = StageRegistry.GetOrCreateSlotLocked(ownerId, key);
                            slot.Provisional = !owned;
                        }
                    }
                    else if (!owned) { slot.Provisional = true; }
                }
            }
            if (!string.IsNullOrEmpty(conflict))
            {
                LinkNotes.Add(conflict);
                LinkOutbox.Enqueue(ErrorFrame("duplicate_stage", conflict, key, rid));
                return;
            }
            if (removedKey)
            {
                const string message = "no Stageloom component claims this stage key";
                LinkNotes.Add("request for removed stage " + key + " refused");
                LinkOutbox.Enqueue(ErrorFrame("unknown_stage", message, key, rid));
                return;
            }
            if (noComponents)
            {
                LinkNotes.Add("request for stage " + key
                    + ", but no Stageloom component is on the canvas");
                return;
            }

            const string refusalMessage =
                "Not holding this geometry; asking Blender to resend it";
            bool full = mode == "full";
            bool refused = false;
            bool unknownMode = false;
            lock (LinkSync.State)
            {
                // Validate the request against the accepted state before any
                // field of that state changes. A ref is servable for any frame
                // we hold, including a zero-section full request; only Empty
                // and an invalidated frame mean "no geometry".
                if (full)
                {
                    var incoming = CopyParams(header);
                    List<Dictionary<string, object>> objects, collections, materials, indices;
                    try
                    {
                        ObjectMetadata.Validate(header,
                            HeaderObjects(header, "definitions"),
                            delegate(string note) { LinkNotes.Add(note); },
                            out objects, out collections, out materials, out indices);
                    }
                    catch (FrameException ex)
                    {
                        LinkNotes.Add("objects/1 metadata rejected (" + ex.Code + "): " + ex.Message);
                        LinkOutbox.Enqueue(ErrorFrame("bad_frame", ex.Message, key, rid));
                        return;
                    }
                    slot.AcceptRequest(rid, incoming, new HeldFrame(
                        rid, decoded.Sections, AttributeList(header),
                        HeaderObjects(header, "definitions"), hash ?? "",
                        objects, collections, materials, indices));
                }
                else if (slot.CanServeRef(hash))
                {
                    var incoming = CopyParams(header);
                    HeldFrame current = slot.Frame;
                    slot.AcceptRequest(rid, incoming, new HeldFrame(
                        rid, current.Sections, current.Attributes,
                        current.Definitions, current.GeometryHash,
                        current.Objects, current.Collections,
                        current.Materials, current.MaterialIndices));
                }
                else if (mode == "ref")
                {
                    // A refused ref never becomes the accepted rid/params. It
                    // invalidates the held geometry so no later solve can answer
                    // stale geometry under the refused rid or the previous one
                    // until a full request arrives. The last accepted rid/params
                    // stay as history only and GeometryInvalid blocks answers.
                    slot.RefuseRef(refusalMessage);
                    RequestScheduler.DropKeyLocked(key);
                    refused = true;
                }
                else
                {
                    unknownMode = true;
                }
            }

            if (refused)
            {
                // Say so (protocol §4.3) so Blender resends in full. Silently
                // dropping it leaves Blender waiting out its timeout, and its
                // retry is another ref.
                LinkOutbox.Enqueue(ErrorFrame("unknown_ref",
                    "no geometry for hash " + (hash ?? "(none)"), key, rid));
                return;
            }
            if (unknownMode)
            {
                LinkNotes.Add("request for stage " + key
                    + " has unknown geometry mode " + (mode ?? "(none)") + "; ignored");
                return;
            }

            RequestScheduler.RequestStage(key, rid, worker);
        }

        private static Dictionary<string, object> CopyParams(Dictionary<string, object> header)
        {
            var paramsObj = Json.Get(header, "params") as Dictionary<string, object>;
            return paramsObj == null
                ? new Dictionary<string, object>()
                : new Dictionary<string, object>(paramsObj);
        }

        private static HashSet<string> ReadCaps(Dictionary<string, object> header)
        {
            var caps = new HashSet<string>();
            var list = Json.Get(header, "caps") as List<object>;
            if (list == null) return caps;
            foreach (object item in list)
            {
                string cap = item as string;
                if (!string.IsNullOrEmpty(cap)) caps.Add(cap);
            }
            return caps;
        }

        private static List<Dictionary<string, object>> AttributeList(Dictionary<string, object> header)
        {
            return HeaderList(header, "attributes");
        }

        private static List<Dictionary<string, object>> HeaderList(
            Dictionary<string, object> header, string key)
        {
            var list = new List<Dictionary<string, object>>();
            var raw = Json.Get(header, key) as List<object>;
            if (raw == null) return list;
            foreach (object entry in raw)
            {
                var dict = entry as Dictionary<string, object>;
                if (dict != null) list.Add(dict);
            }
            return list;
        }

        private static List<object> HeaderObjects(
            Dictionary<string, object> header, string key)
        {
            var raw = Json.Get(header, key) as List<object>;
            return raw == null ? new List<object>() : new List<object>(raw);
        }

        internal static byte[] ErrorFrame(string code, string message, string stage, string rid)
        {
            var header = new Dictionary<string, object>();
            header["type"] = "error";
            header["code"] = code;
            header["message"] = message;
            if (!string.IsNullOrEmpty(stage)) header["stage"] = stage;
            if (!string.IsNullOrEmpty(rid)) header["rid"] = rid;
            return FrameCodec.Encode(header, null);
        }
    }
}
