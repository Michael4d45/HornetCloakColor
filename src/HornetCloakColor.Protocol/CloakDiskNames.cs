using System;
using System.IO;

namespace HornetCloakColor.Protocol
{
    /// <summary>
    /// Filesystem-safe folder and file stems for mask PNGs (<c>CloakMasks/&lt;collection&gt;/&lt;atlas&gt;.png</c>).
    /// </summary>
    public static class CloakDiskNames
    {
        private static readonly bool[] InvalidChars = BuildInvalidChars();

        private static bool[] BuildInvalidChars()
        {
            var table = new bool[128];
            foreach (var ch in Path.GetInvalidFileNameChars())
            {
                if (ch >= table.Length) Array.Resize(ref table, ch + 1);
                table[ch] = true;
            }
            return table;
        }

        public const string NoCollectionFolder = "_NoCollection";

        public static string CollectionFolder(string? tk2dCollectionName) =>
            string.IsNullOrWhiteSpace(tk2dCollectionName) ? NoCollectionFolder : SanitizeFileStem(tk2dCollectionName);

        /// <summary>
        /// Compatibility alias: SSMP remote bodies report <c>Player Prefab</c> while gameplay masks live under <c>Knight/</c>.
        /// </summary>
        public static string? MaskCollectionNameForLookup(string? tk2dCollectionName)
        {
            if (string.Equals(tk2dCollectionName, "Player Prefab", StringComparison.OrdinalIgnoreCase))
                return "Knight";

            return tk2dCollectionName;
        }

        /// <summary>
        /// First token of a tk2d material name (<c>atlas0 (Instance)</c> -&gt; <c>atlas0</c>).
        /// Patchwork and Stitchwork preserve this material stem even when replacing <c>mainTexture.name</c>.
        /// </summary>
        public static string? MaterialSpritesheetStem(string? materialName)
        {
            if (string.IsNullOrWhiteSpace(materialName))
                return null;

            var token = materialName.Trim();
            var space = token.IndexOf(' ');
            if (space > 0)
                token = token.Substring(0, space);

            if (token == "(Instance)" || token == "(Clone)")
                return null;

            return SanitizeFileStem(token);
        }

        public static string SanitizeFileStem(string? name)
        {
            if (string.IsNullOrEmpty(name) || name == "." || name == "..") return "tex";
            // Unity names normally need no changes. Allocate only on the first replacement.
            char[]? sanitized = null;
            for (int i = 0; i < name.Length; i++)
            {
                if (name[i] >= 32 && (name[i] >= InvalidChars.Length || !InvalidChars[name[i]])) continue;
                sanitized ??= name.ToCharArray();
                sanitized[i] = '_';
            }
            return sanitized == null ? name : new string(sanitized);
        }
    }
}
