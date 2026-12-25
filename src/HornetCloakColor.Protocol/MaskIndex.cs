using System;
using System.Collections.Generic;
using System.IO;

namespace HornetCloakColor.Protocol
{
    /// <summary>
    /// Pure startup-built in-memory index of shipped/custom mask PNGs under <c>CloakMasks/</c>.
    /// Eliminates runtime <c>File.Exists</c> probing inside hot Unity callbacks and resolves tk2d atlases
    /// by <c>(collection, textureName)</c> with fallback to <c>materialStem</c> so Patchwork
    /// and Stitchwork work cleanly without special cases.
    /// </summary>
    public sealed class MaskIndex
    {
        private readonly struct AtlasKey : IEquatable<AtlasKey>
        {
            public readonly string Collection;
            public readonly string Stem;

            public AtlasKey(string collection, string stem)
            {
                Collection = collection;
                Stem = stem;
            }

            public bool Equals(AtlasKey other) =>
                string.Equals(Collection, other.Collection, StringComparison.OrdinalIgnoreCase)
                && string.Equals(Stem, other.Stem, StringComparison.OrdinalIgnoreCase);

            public override bool Equals(object? obj) => obj is AtlasKey other && Equals(other);

            public override int GetHashCode() =>
                unchecked((StringComparer.OrdinalIgnoreCase.GetHashCode(Collection) * 397)
                          ^ StringComparer.OrdinalIgnoreCase.GetHashCode(Stem));
        }

        private readonly HashSet<string> _collections = new(StringComparer.OrdinalIgnoreCase);
        private readonly Dictionary<AtlasKey, string> _tk2dPaths = new();
        private readonly Dictionary<string, string> _texture2DPaths = new(StringComparer.OrdinalIgnoreCase);
        private readonly string[] _texture2DFamilyPrefixes;

        public int Tk2dMaskCount => _tk2dPaths.Count;
        public IEnumerable<string> Texture2DPaths => _texture2DPaths.Values;
        public int Texture2DMaskCount => _texture2DPaths.Count;
        public IReadOnlyList<string> Texture2DFamilyPrefixes => _texture2DFamilyPrefixes;

        public static MaskIndex Empty { get; } = new(Array.Empty<(string, string, string)>(), Array.Empty<(string, string)>());

        public MaskIndex(
            IEnumerable<(string Collection, string Stem, string FullPath)> tk2dEntries,
            IEnumerable<(string Stem, string FullPath)> texture2DEntries)
        {
            foreach (var (col, stem, path) in tk2dEntries)
            {
                if (!string.IsNullOrWhiteSpace(col) && !string.IsNullOrWhiteSpace(stem))
                {
                    _collections.Add(col);
                    _tk2dPaths[new AtlasKey(col, stem)] = path;
                }
            }

            var prefixes = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var (stem, path) in texture2DEntries)
            {
                if (string.IsNullOrWhiteSpace(stem))
                    continue;
                _texture2DPaths[stem] = path;

                var end = stem.Length;
                while (end > 0 && char.IsDigit(stem[end - 1]))
                    end--;
                if (end >= 4)
                    prefixes.Add(stem.Substring(0, end));
            }

            _texture2DFamilyPrefixes = new string[prefixes.Count];
            prefixes.CopyTo(_texture2DFamilyPrefixes);
        }

        /// <summary>Scans <paramref name="masksRootDir"/> once at startup, ignoring <c>*-original.png</c>.</summary>
        public static MaskIndex BuildFromDirectory(string masksRootDir)
        {
            if (string.IsNullOrEmpty(masksRootDir) || !Directory.Exists(masksRootDir))
                return Empty;

            var tk2d = new List<(string, string, string)>();
            var t2d = new List<(string, string)>();

            foreach (var subDir in Directory.GetDirectories(masksRootDir))
            {
                var folder = Path.GetFileName(subDir);
                if (string.IsNullOrEmpty(folder))
                    continue;

                var isTexture2D = string.Equals(folder, "Texture2D", StringComparison.OrdinalIgnoreCase);
                foreach (var file in Directory.GetFiles(subDir, "*.png"))
                {
                    var stem = Path.GetFileNameWithoutExtension(file);
                    if (string.IsNullOrEmpty(stem)
                        || stem.EndsWith("-original", StringComparison.OrdinalIgnoreCase))
                        continue;

                    if (isTexture2D)
                        t2d.Add((stem, file));
                    else
                        tk2d.Add((folder, stem, file));
                }
            }

            return new MaskIndex(tk2d, t2d);
        }

        public bool HasCollection(string? collection)
        {
            var folder = CloakDiskNames.CollectionFolder(collection);
            if (_collections.Contains(folder)) return true;
            var alias = CloakDiskNames.MaskCollectionNameForLookup(collection);
            return alias != collection && _collections.Contains(CloakDiskNames.CollectionFolder(alias));
        }

        public bool TryResolveTk2dMaskPath(
            string? tk2dCollectionName,
            string? textureName,
            string? materialName,
            out string fullPath)
        {
            var colPrimary = CloakDiskNames.CollectionFolder(tk2dCollectionName);
            var colAlias = CloakDiskNames.CollectionFolder(CloakDiskNames.MaskCollectionNameForLookup(tk2dCollectionName));
            var hasAlias = !string.Equals(colPrimary, colAlias, StringComparison.OrdinalIgnoreCase);

            var matStem = CloakDiskNames.MaterialSpritesheetStem(materialName);
            var texStem = string.IsNullOrWhiteSpace(textureName) ? null : CloakDiskNames.SanitizeFileStem(textureName);

            // 1) Primary collection: prefer textureStem when it exists, then materialStem (Patchwork/Stitchwork).
            if (texStem != null && _tk2dPaths.TryGetValue(new AtlasKey(colPrimary, texStem), out fullPath!))
                return true;
            if (matStem != null && _tk2dPaths.TryGetValue(new AtlasKey(colPrimary, matStem), out fullPath!))
                return true;

            // 2) Compatibility alias collection (e.g. Player Prefab -> Knight).
            if (hasAlias)
            {
                if (texStem != null && _tk2dPaths.TryGetValue(new AtlasKey(colAlias, texStem), out fullPath!))
                    return true;
                if (matStem != null && _tk2dPaths.TryGetValue(new AtlasKey(colAlias, matStem), out fullPath!))
                    return true;
            }

            fullPath = string.Empty;
            return false;
        }

        public bool TryResolveTexture2DMaskPath(string? textureName, string? spriteName, out string fullPath)
        {
            if (!string.IsNullOrWhiteSpace(textureName))
            {
                var stem = CloakDiskNames.SanitizeFileStem(textureName);
                if (_texture2DPaths.TryGetValue(stem, out fullPath!))
                    return true;
            }

            if (!string.IsNullOrWhiteSpace(spriteName)
                && !string.Equals(spriteName, textureName, StringComparison.Ordinal))
            {
                var stem = CloakDiskNames.SanitizeFileStem(spriteName);
                if (_texture2DPaths.TryGetValue(stem, out fullPath!))
                    return true;
            }

            fullPath = string.Empty;
            return false;
        }

        public bool MatchesTexture2DFamily(string? value)
        {
            if (string.IsNullOrEmpty(value))
                return false;

            for (var i = 0; i < _texture2DFamilyPrefixes.Length; i++)
            {
                if (value.IndexOf(_texture2DFamilyPrefixes[i], StringComparison.OrdinalIgnoreCase) >= 0)
                    return true;
            }

            return false;
        }

        /// <summary>
        /// Resident collections (core Hornet / crests / tools) stay cached across scenes;
        /// transient room/boss/cutscene masks are evicted on scene unload to keep VRAM low.
        /// </summary>
        public static bool IsResidentCollection(string? collectionFolder)
        {
            var resolved = CloakDiskNames.MaskCollectionNameForLookup(collectionFolder);
            if (string.IsNullOrWhiteSpace(resolved))
                return false;

            return string.Equals(resolved, "Knight", StringComparison.OrdinalIgnoreCase)
                   || string.Equals(resolved, "Hornet Cln", StringComparison.OrdinalIgnoreCase)
                   || string.Equals(resolved, "Hornet CP1 Cln", StringComparison.OrdinalIgnoreCase)
                   || string.Equals(resolved, "Hornet Patch Cln", StringComparison.OrdinalIgnoreCase)
                   || string.Equals(resolved, "Tools Cln", StringComparison.OrdinalIgnoreCase)
                   || resolved.StartsWith("Hornet CrestWeapon", StringComparison.OrdinalIgnoreCase);
        }
    }
}
