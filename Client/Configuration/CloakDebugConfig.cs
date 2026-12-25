using System;
using System.Collections.Generic;
using System.Globalization;
using BepInEx.Configuration;
using HornetCloakColor.Protocol;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Diagnostic and mask-authoring toggles stored under <c>[Debug]</c> in standard BepInEx config
    /// (<c>BepInEx/config/hornet.cloak.color.cfg</c>). All entries set <c>Browsable = false</c> so
    /// ModMenu stays clean for regular players. Replaces v1's <c>cloak_palette.json</c> regex parser.
    /// </summary>
    internal static class CloakDebugConfig
    {
        public static bool DebugLogging { get; private set; }
        public static bool MaskResolutionDebugLogging { get; private set; }
        public static bool MapIconDebugLogging { get; private set; }
        public static bool SpritesheetOverlayText { get; private set; }
        public static int HeroMeshRescanIntervalFrames { get; private set; } = 4;
        public static bool DumpDiscoveredTextures { get; private set; }

        public static bool LogMaskResolutionDiagnostics => DebugLogging || MaskResolutionDebugLogging;
        public static bool LogMapIconDiagnostics => DebugLogging || MapIconDebugLogging;

        public static HashSet<string> MissingMaskDumpAllowlist { get; private set; } =
            new(StringComparer.OrdinalIgnoreCase);

        public static List<string> MissingMaskDumpAllowlistPrefixes { get; private set; } = new();

        public static float[] MissingMaskDumpAllowlistSweepDelaysSec { get; private set; } =
            Array.Empty<float>();

        internal static void ApplyDefaults()
        {
            DebugLogging = false;
            MaskResolutionDebugLogging = false;
            MapIconDebugLogging = false;
            SpritesheetOverlayText = false;
            HeroMeshRescanIntervalFrames = 4;
            DumpDiscoveredTextures = false;
            MissingMaskDumpAllowlist = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            MissingMaskDumpAllowlistPrefixes = new List<string>();
            MissingMaskDumpAllowlistSweepDelaysSec = Array.Empty<float>();
        }

        internal static void Bind(ConfigFile config)
        {
            var hidden = new ConfigurationManagerAttributes { Browsable = false };

            var debug = config.Bind("Debug", "DebugLogging", false,
                new ConfigDescription("Enable verbose cloak scanner & diagnostics logging.", null, hidden));
            var maskDiag = config.Bind("Debug", "MaskResolutionDebugLogging", false,
                new ConfigDescription("Log mask resolution hits/misses without general debug logging.", null, hidden));
            var mapDiag = config.Bind("Debug", "MapIconDebugLogging", false,
                new ConfigDescription("Log local and SSMP map icon tint attachment.", null, hidden));
            var overlay = config.Bind("Debug", "SpritesheetOverlayText", false,
                new ConfigDescription("Draw an on-screen list of active Hornet spritesheet mask paths.", null, hidden));
            var rescan = config.Bind("Debug", "HeroMeshRescanIntervalFrames", 4,
                new ConfigDescription("Frames between full hero MeshRenderer hierarchy rescans (1-60).",
                    new AcceptableValueRange<int>(1, 60), hidden));
            var dump = config.Bind("Debug", "DumpDiscoveredTextures", false,
                new ConfigDescription("Master switch for writing -original.png and empty mask templates for mask authoring.", null, hidden));
            var allowlist = config.Bind("Debug", "MissingMaskDumpAllowlist", string.Empty,
                new ConfigDescription("Comma-separated texture stems (supports trailing * wildcards) to auto-dump when DumpDiscoveredTextures is true.", null, hidden));
            var sweepDelays = config.Bind("Debug", "MissingMaskDumpAllowlistSweepDelaysSec", string.Empty,
                new ConfigDescription("Comma-separated delays in seconds to sweep loaded Texture2D assets for allowlisted missing masks.", null, hidden));

            void Sync()
            {
                DebugLogging = debug.Value;
                MaskResolutionDebugLogging = maskDiag.Value;
                MapIconDebugLogging = mapDiag.Value;
                SpritesheetOverlayText = overlay.Value;
                HeroMeshRescanIntervalFrames = Math.Clamp(rescan.Value, 1, 60);
                DumpDiscoveredTextures = dump.Value;
                ParseAllowlist(allowlist.Value);
                MissingMaskDumpAllowlistSweepDelaysSec = ParseSweepDelays(sweepDelays.Value);
            }

            Sync();

            debug.SettingChanged += (_, _) => Sync();
            maskDiag.SettingChanged += (_, _) => Sync();
            mapDiag.SettingChanged += (_, _) => Sync();
            overlay.SettingChanged += (_, _) =>
            {
                Sync();
                if (SpritesheetOverlayText)
                    CloakSpritesheetOverlay.EnsureCreated();
            };
            rescan.SettingChanged += (_, _) => Sync();
            dump.SettingChanged += (_, _) => Sync();
            allowlist.SettingChanged += (_, _) => Sync();
            sweepDelays.SettingChanged += (_, _) => Sync();
        }

        internal static void ParseAllowlist(string? csv)
        {
            var exact = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var prefixes = new List<string>();
            var seenPrefixes = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

            if (!string.IsNullOrWhiteSpace(csv))
            {
                foreach (var raw in csv.Split(','))
                {
                    var s = raw.Trim();
                    if (s.Length == 0) continue;

                    if (s.EndsWith("*", StringComparison.Ordinal))
                    {
                        var prefix = TryNormalizeAllowlistStem(s.Substring(0, s.Length - 1));
                        if (prefix != null && seenPrefixes.Add(prefix))
                            prefixes.Add(prefix);
                    }
                    else
                    {
                        var stem = TryNormalizeAllowlistStem(s);
                        if (stem != null)
                            exact.Add(stem);
                    }
                }
            }

            MissingMaskDumpAllowlist = exact;
            MissingMaskDumpAllowlistPrefixes = prefixes;
        }

        internal static float[] ParseSweepDelays(string? csv)
        {
            if (string.IsNullOrWhiteSpace(csv))
                return Array.Empty<float>();

            var list = new List<float>();
            foreach (var raw in csv.Split(','))
            {
                if (float.TryParse(raw.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out var v)
                    && v >= 0f && v <= 86400f)
                {
                    list.Add(v);
                }
            }

            return list.Count == 0 ? Array.Empty<float>() : list.ToArray();
        }

        public static bool ShouldAutoDumpMissingMask(string? textureName)
        {
            if (string.IsNullOrWhiteSpace(textureName))
                return false;
            if (MissingMaskDumpAllowlist.Count == 0 && MissingMaskDumpAllowlistPrefixes.Count == 0)
                return false;

            var stem = TryNormalizeAllowlistStem(textureName);
            if (stem == null) return false;

            if (MissingMaskDumpAllowlist.Contains(stem))
                return true;

            for (var i = 0; i < MissingMaskDumpAllowlistPrefixes.Count; i++)
            {
                if (stem.StartsWith(MissingMaskDumpAllowlistPrefixes[i], StringComparison.OrdinalIgnoreCase))
                    return true;
            }

            return false;
        }

        private static string? TryNormalizeAllowlistStem(string raw)
        {
            var t = raw.Trim();
            if (t.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
                t = t.Substring(0, t.Length - 4).Trim();
            if (t.Length == 0 || t == "." || t == "..")
                return null;
            return CloakDiskNames.SanitizeFileStem(t);
        }
    }
}
