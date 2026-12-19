// Test-only entry points, compiled into the console suites and excluded from
// the shipped plugin. The production owners expose their normal internal API;
// these thin partial hooks reach the private state a console test cannot set
// through Grasshopper's document lifecycle.

using System;
using Grasshopper.Kernel;

namespace Stageloom
{
    internal static partial class StageRegistry
    {
        internal static void RegisterInDocumentForTest(GH_Component component, Guid documentId)
        {
            CaptureUiThread();
            RegisterCore(component, documentId, "document " + ShortId(documentId), null);
            LinkConnection.Start();
        }
    }

    internal static partial class RequestScheduler
    {
        private static Guid FirstPendingDocumentLocked()
        {
            foreach (System.Collections.Generic.KeyValuePair<string, PendingRequest> pair in PendingRequests)
                return pair.Value.DocumentId;
            return Guid.Empty;
        }

        internal static bool BeginRequestSolveForTest()
        {
            Guid documentId;
            lock (LinkSync.State) { documentId = FirstPendingDocumentLocked(); }
            return BeginRequestSolve(documentId, null) != null;
        }

        internal static bool BeginRequestSolveForTest(out Guid documentId)
        {
            lock (LinkSync.State) { documentId = FirstPendingDocumentLocked(); }
            return BeginRequestSolve(documentId, null) != null;
        }

        internal static void EndRequestSolveForTest()
        {
            lock (LinkSync.State) { FinishRequestSolveLocked(); }
        }
    }

    internal static partial class Publication
    {
        internal static void SetUnitsSnapshotForTest(string units, double scale)
        {
            lock (LinkSync.State)
            {
                string next = string.IsNullOrEmpty(units) ? "Meters" : units;
                if (_cachedUnits != next || _cachedUnitScale != scale) MarkDirtyLocked();
                _cachedUnits = next;
                _cachedUnitScale = scale;
            }
        }
    }

    internal static partial class EndpointSettings
    {
        internal static bool ClearPort(out string error)
        {
            error = null;
            try
            {
                var settings = new GH_SettingsServer(DatabaseName, true);
                settings.DeleteValue(PortKey);
                settings.WritePersistentSettings();
                return true;
            }
            catch (Exception ex)
            {
                error = "cannot clear the Stageloom endpoint setting: " + ErrorText.FirstLine(ex);
                return false;
            }
        }
    }

}
