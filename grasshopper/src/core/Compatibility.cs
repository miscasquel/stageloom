// Add-on/plugin version compatibility policy (protocol §8).
//
// Forward compatible: a newer peer is accepted because protocol v1 grows
// additively and advertises semantic changes through caps. Backwards: an
// older peer is accepted down to two minor versions before the local version
// in the same major line. Every accepted pair whose versions differ warns that
// behavior may change; only identical versions connect silently.

using System;
using System.Globalization;

namespace Stageloom.Core
{
    public sealed class CompatibilityResult
    {
        public readonly string Outcome;
        public readonly bool Compatible;
        public readonly bool Warning;
        public readonly string Floor;

        public CompatibilityResult(string outcome, bool compatible, bool warning, string floor)
        {
            Outcome = outcome;
            Compatible = compatible;
            Warning = warning;
            Floor = floor;
        }
    }

    public static class Compatibility
    {
        // Keep in sync with blender_manifest.toml (scripts/check-docs enforces
        // that the single release version source agrees).
        public const string AppVersion = "0.9.0";
        public const string HandshakeCapability = "handshake/1";
        public const int BackwardMinorWindow = 2;
        private const int MaxComponent = 2147483647;

        /// <summary>Parse strict MAJOR.MINOR.PATCH; null when malformed.</summary>
        public static int[] ParseVersion(string text)
        {
            if (string.IsNullOrEmpty(text)) return null;
            string[] parts = text.Split('.');
            if (parts.Length != 3) return null;
            int[] values = new int[3];
            for (int i = 0; i < 3; i++)
            {
                string part = parts[i];
                if (string.IsNullOrEmpty(part)) return null;
                if (part.Length > 1 && part[0] == '0') return null;
                for (int j = 0; j < part.Length; j++)
                    if (part[j] < '0' || part[j] > '9') return null;
                int value;
                if (!int.TryParse(part, NumberStyles.None, CultureInfo.InvariantCulture, out value))
                    return null;
                if (value < 0 || value > MaxComponent) return null;
                values[i] = value;
            }
            return values;
        }

        private static string Text(int[] version)
        {
            return version[0].ToString(CultureInfo.InvariantCulture) + "."
                + version[1].ToString(CultureInfo.InvariantCulture) + "."
                + version[2].ToString(CultureInfo.InvariantCulture);
        }

        private static int Compare(int[] a, int[] b)
        {
            for (int i = 0; i < 3; i++)
                if (a[i] != b[i]) return a[i] < b[i] ? -1 : 1;
            return 0;
        }

        public static string FloorVersion(string local)
        {
            int[] parsed = ParseVersion(local);
            if (parsed == null)
                throw new ArgumentException("invalid local version " + local);
            int oldestMinor = Math.Max(0, parsed[1] - BackwardMinorWindow);
            return Text(new int[] { parsed[0], oldestMinor, 0 });
        }

        public static CompatibilityResult Evaluate(string local, string peer)
        {
            int[] localParts = ParseVersion(local);
            if (localParts == null)
                throw new ArgumentException("invalid local version " + local);
            string floor = FloorVersion(local);
            int[] peerParts = ParseVersion(peer);
            if (peerParts == null)
                return new CompatibilityResult("malformed", false, false, floor);
            if (Compare(peerParts, localParts) == 0)
                return new CompatibilityResult("same", true, false, floor);
            if (Compare(peerParts, localParts) > 0)
                return new CompatibilityResult("forward", true, true, floor);
            int oldestMinor = Math.Max(0, localParts[1] - BackwardMinorWindow);
            if (peerParts[0] == localParts[0] && peerParts[1] >= oldestMinor)
                return new CompatibilityResult("backward", true, true, floor);
            return new CompatibilityResult("too_old", false, false, floor);
        }
    }
}
