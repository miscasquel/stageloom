// The per-stage frame and status halves of the link.
//
// StageSlot is the only place one stage's accepted request, held frame and
// direction verdicts live. ProtocolHandler validates a request before
// accepting it and replaces the accepted state as one immutable snapshot; a
// refused ref invalidates the frame without taking its rid/params.
// RequestScheduler captures a separate immutable SolveInput per active key so
// a request arriving mid-solve cannot mutate the inputs of that solve.
// Stage In/Out transition the halves. HeldFrame.Empty is the only "no frame".

using System;
using System.Collections.Generic;
using Stageloom.Core;

namespace Stageloom
{
    /// <summary>One complete request frame. Sections, attributes, definitions,
    /// geometry hash and rid are read together; the lists never mutate after
    /// construction, and a `ref` reuses the previous lists with a new rid.</summary>
    public sealed class HeldFrame
    {
        public readonly string Rid;
        public readonly List<Section> Sections;
        public readonly List<Dictionary<string, object>> Attributes;
        public readonly List<object> Definitions;
        public readonly string GeometryHash;
        // Optional objects/1 tables and per-element material descriptors.
        public readonly List<Dictionary<string, object>> Objects;
        public readonly List<Dictionary<string, object>> Collections;
        public readonly List<Dictionary<string, object>> Materials;
        public readonly List<Dictionary<string, object>> MaterialIndices;

        public HeldFrame(string rid, List<Section> sections,
                         List<Dictionary<string, object>> attributes,
                         List<object> definitions, string geometryHash,
                         List<Dictionary<string, object>> objects = null,
                         List<Dictionary<string, object>> collections = null,
                         List<Dictionary<string, object>> materials = null,
                         List<Dictionary<string, object>> materialIndices = null)
        {
            Rid = rid ?? "";
            Sections = sections ?? new List<Section>();
            Attributes = attributes ?? new List<Dictionary<string, object>>();
            Definitions = definitions ?? new List<object>();
            GeometryHash = geometryHash ?? "";
            Objects = objects ?? new List<Dictionary<string, object>>();
            Collections = collections ?? new List<Dictionary<string, object>>();
            Materials = materials ?? new List<Dictionary<string, object>>();
            MaterialIndices = materialIndices ?? new List<Dictionary<string, object>>();
        }

        public static readonly HeldFrame Empty = new HeldFrame(
            "", new List<Section>(), new List<Dictionary<string, object>>(),
            new List<object>(), "", new List<Dictionary<string, object>>(),
            new List<Dictionary<string, object>>(),
            new List<Dictionary<string, object>>(),
            new List<Dictionary<string, object>>());
    }

    /// <summary>Immutable inputs for one solve pass: the pinned rid, parameter
    /// snapshot and held geometry frame. A solve batch reads only this snapshot
    /// until SolutionEnd even when a newer request replaces the slot's accepted
    /// state. A cancelled snapshot keeps the old params but carries no frame or
    /// rid, so a solve dropped by a refused ref cannot fall through to the next
    /// accepted request.</summary>
    internal sealed class SolveInput
    {
        public readonly string Rid;
        public readonly Dictionary<string, object> Parameters;
        public readonly HeldFrame Frame;
        public readonly int StatusEpoch;
        public readonly bool Pinned;
        public readonly bool Cancelled;

        internal SolveInput(string rid, Dictionary<string, object> parameters,
                            HeldFrame frame, int statusEpoch, bool pinned,
                            bool cancelled)
        {
            Rid = rid ?? "";
            Parameters = parameters ?? new Dictionary<string, object>();
            Frame = frame ?? HeldFrame.Empty;
            StatusEpoch = statusEpoch;
            Pinned = pinned;
            Cancelled = cancelled;
        }

        internal SolveInput AsPinned()
        {
            return new SolveInput(Rid, Parameters, Frame, StatusEpoch, true, Cancelled);
        }

        internal SolveInput AsCancelled()
        {
            return new SolveInput("", Parameters, HeldFrame.Empty, StatusEpoch,
                Pinned, true);
        }

        internal static readonly SolveInput Empty = new SolveInput(
            "", new Dictionary<string, object>(), HeldFrame.Empty, 0, false, false);
    }

    /// <summary>What one stage has been told by Blender.</summary>
    public class StageSlot
    {
        internal Guid DocumentId = Guid.Empty;
        public string Key = "";
        public volatile string Rid = "";
        public volatile string SolveRid = "";
        private volatile Dictionary<string, object> _params = new Dictionary<string, object>();
        public Dictionary<string, object> Params
        {
            get { return _params; }
            set { _params = value; }
        }
        private volatile HeldFrame _frame = HeldFrame.Empty;
        public HeldFrame Frame
        {
            get { return _frame; }
            internal set { _frame = value; }
        }
        // The active solve batch's immutable input snapshot. AcceptRequest
        // replaces the accepted fields above without touching this reference;
        // only BeginSolve/CancelSolve/EndSolve change it under State.
        private volatile SolveInput _solve;
        internal SolveInput ActiveSolve { get { return _solve; } }
        public volatile string Status = "waiting";
        public volatile string Message = "";
        internal volatile int StatusEpoch = 0;
        public volatile string InStatus = "waiting";
        public volatile string InMessage = "";
        public volatile string OutStatus = "waiting";
        public volatile string OutMessage = "";
        public DateTime RequestedAt = DateTime.UtcNow;
        public int ResolveAttempts = 0;
        internal bool SolveInFlight = false;
        internal DateTime SolveStartedAt = DateTime.MinValue;
        internal bool Provisional = false;
        // A refused ref invalidates the held geometry until a full request
        // replaces it. Rid/Params keep the last accepted request instead of
        // taking the refused one.
        internal volatile bool GeometryInvalid = false;
        internal volatile string LastSentRid = "";
        internal volatile string LastSentHash = "";

        internal bool ShouldSend(string rid, string outHash, bool requestDriven)
        {
            if (requestDriven) return true;
            return LastSentRid != (rid ?? "") || LastSentHash != (outHash ?? "");
        }

        internal void MarkSent(string rid, string outHash)
        {
            LastSentRid = rid ?? "";
            LastSentHash = outHash ?? "";
        }

        internal bool CanServeRef(string hash)
        {
            if (GeometryInvalid) return false;
            HeldFrame current = Frame;
            return HasFrame(current)
                && (string.IsNullOrEmpty(hash) || hash == current.GeometryHash);
        }

        /// <summary>Commits one validated request and its held-frame snapshot
        /// as the accepted state. Only a validated full request or a servable
        /// ref may call this. An in-flight solve keeps its own SolveInput.</summary>
        internal void AcceptRequest(string rid, Dictionary<string, object> parameters,
                                    HeldFrame frame)
        {
            Rid = rid;
            Frame = frame;
            GeometryInvalid = false;
            Status = "waiting";
            Message = "";
            InStatus = "waiting";
            InMessage = "";
            OutStatus = "waiting";
            OutMessage = "";
            StatusEpoch++;
            RequestedAt = DateTime.UtcNow;
            ResolveAttempts = 0;
            Params = parameters;
        }

        /// <summary>Refuses a ref without touching the last accepted rid or
        /// params, invalidates the held geometry, and records the refusal.</summary>
        internal void RefuseRef(string message)
        {
            Frame = HeldFrame.Empty;
            GeometryInvalid = true;
            CancelSolve();
            Status = "unknown_ref";
            Message = message;
            InStatus = "unknown_ref";
            InMessage = message;
            OutStatus = "unknown_ref";
            OutMessage = message;
            StatusEpoch++;
        }

        private static Dictionary<string, object> CopyParams(
            Dictionary<string, object> parameters)
        {
            return parameters == null
                ? new Dictionary<string, object>()
                : new Dictionary<string, object>(parameters);
        }

        /// <summary>Freezes the current accepted request under State. The
        /// pending request and the pinned solve snapshot both reuse this, so a
        /// later AcceptRequest cannot change what the solve reads.</summary>
        internal SolveInput SnapshotAccepted(string rid)
        {
            return new SolveInput(rid ?? Rid, CopyParams(Params), Frame,
                StatusEpoch, false, false);
        }

        internal void BeginSolve(SolveInput input, DateTime started)
        {
            SolveInput pinned = (input ?? SolveInput.Empty).AsPinned();
            _solve = pinned;
            SolveRid = pinned.Rid;
            SolveInFlight = true;
            SolveStartedAt = started;
        }

        internal void BeginSolve(string rid, DateTime started)
        {
            BeginSolve(SnapshotAccepted(rid), started);
        }

        /// <summary>Drops this key's active solve without letting the running
        /// batch fall through to a newer accepted request. The cancelled
        /// snapshot stays until the batch finishes (or is replaced by the next
        /// BeginSolve), while the public solve state is cleared at once.</summary>
        internal void CancelSolve()
        {
            SolveInput active = _solve;
            if (active != null && !active.Cancelled) _solve = active.AsCancelled();
            SolveRid = "";
            SolveInFlight = false;
            SolveStartedAt = DateTime.MinValue;
        }

        internal void EndSolve()
        {
            _solve = null;
            SolveRid = "";
            SolveInFlight = false;
            SolveStartedAt = DateTime.MinValue;
        }

        /// <summary>Clears a cancelled snapshot left by a dropped key when the
        /// owning batch finishes, without touching an unrelated slot's
        /// independently set SolveInFlight.</summary>
        internal void ClearSolveSnapshot()
        {
            if (_solve != null) _solve = null;
        }

        internal void ApplyOutStatus(string status, string message)
        {
            OutStatus = status;
            OutMessage = message ?? "";
            Status = status;
            Message = message ?? "";
        }

        internal void ApplyInStatus(HeldFrame frame, int statusEpoch,
                                    string status, string message, bool oneWay)
        {
            if (frame == null || StatusEpoch != statusEpoch
                || !object.ReferenceEquals(Frame, frame)) return;
            InStatus = status;
            InMessage = message ?? "";
            if (oneWay && !string.IsNullOrEmpty(Key))
            {
                Status = status;
                Message = message ?? "";
            }
        }

        internal void ApplyProtocolError(string text)
        {
            Status = "error";
            Message = text;
            InStatus = "error";
            InMessage = text;
            OutStatus = "error";
            OutMessage = text;
            StatusEpoch++;
        }

        internal static string AnswerRid(StageSlot slot)
        {
            if (slot == null) return "";
            lock (LinkSync.State)
            {
                if (slot.GeometryInvalid) return "";
                SolveInput active = slot._solve;
                if (active != null && !active.Cancelled
                    && !string.IsNullOrEmpty(active.Rid))
                    return active.Rid;
                return string.IsNullOrEmpty(slot.SolveRid) ? slot.Rid : slot.SolveRid;
            }
        }

        internal static bool HasFrame(HeldFrame frame)
        {
            return frame != null && !object.ReferenceEquals(frame, HeldFrame.Empty);
        }

        /// <summary>The immutable input this component must read: the active
        /// solve snapshot while a request batch owns the key, otherwise a
        /// coherent snapshot of the accepted request.</summary>
        internal static SolveInput ReadSolveInput(StageSlot slot)
        {
            if (slot == null) return SolveInput.Empty;
            lock (LinkSync.State)
            {
                SolveInput active = slot._solve;
                if (active != null) return active;
                return slot.SnapshotAccepted(slot.Rid);
            }
        }

        internal static HeldFrame ReadFrame(StageSlot slot, out int statusEpoch)
        {
            if (slot == null)
            {
                statusEpoch = 0;
                return HeldFrame.Empty;
            }
            lock (LinkSync.State)
            {
                SolveInput active = slot._solve;
                if (active != null)
                {
                    statusEpoch = active.StatusEpoch;
                    return active.Frame;
                }
                statusEpoch = slot.StatusEpoch;
                return slot.Frame;
            }
        }

        internal static bool IsFrameCurrent(StageSlot slot, HeldFrame frame, int statusEpoch)
        {
            if (slot == null || frame == null) return false;
            lock (LinkSync.State)
            {
                return slot.StatusEpoch == statusEpoch
                    && object.ReferenceEquals(slot.Frame, frame);
            }
        }

        /// <summary>Whether the solve that read this input may still produce a
        /// result. A pinned solve survives a newer accepted request (it answers
        /// its own rid); it dies when the batch drops or cancels it. A
        /// user-driven read dies when the accepted frame or epoch moves.</summary>
        internal static bool IsSolveInputCurrent(StageSlot slot, SolveInput input)
        {
            if (slot == null || input == null) return false;
            lock (LinkSync.State)
            {
                if (slot.GeometryInvalid) return false;
                if (input.Pinned)
                {
                    SolveInput active = slot._solve;
                    return !input.Cancelled && active != null && !active.Cancelled
                        && object.ReferenceEquals(active, input);
                }
                return slot.StatusEpoch == input.StatusEpoch
                    && object.ReferenceEquals(slot.Frame, input.Frame);
            }
        }

        private static bool IsSolveStatusCurrentLocked(StageSlot slot, SolveInput input)
        {
            if (slot == null || input == null) return false;
            if (slot.GeometryInvalid) return false;
            if (slot.StatusEpoch != input.StatusEpoch) return false;
            if (!object.ReferenceEquals(slot.Frame, input.Frame)) return false;
            if (input.Pinned)
            {
                SolveInput active = slot._solve;
                return !input.Cancelled && active != null && !active.Cancelled
                    && object.ReferenceEquals(active, input);
            }
            return true;
        }

        internal static bool SetOutStatusIfCurrent(StageSlot slot, SolveInput input,
            string status, string message)
        {
            lock (LinkSync.State)
            {
                if (!IsSolveStatusCurrentLocked(slot, input)) return false;
                slot.ApplyOutStatus(status, message);
                return true;
            }
        }

        internal static void SetOutStatus(StageSlot slot, string status, string message)
        {
            lock (LinkSync.State) { slot.ApplyOutStatus(status, message); }
        }
    }
}
