using System;
using System.Collections.Generic;
using System.IO;
using System.Diagnostics.CodeAnalysis;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Startup-indexed, R8 GPU-only cloak mask loader and cache.
    /// <list type="bullet">
    ///   <item>Scans <c>CloakMasks/</c> once at plugin startup via <see cref="MaskIndex"/> — zero <c>File.Exists</c> I/O in hot hooks.</item>
    ///   <item>Decodes mask PNGs into 1-byte-per-pixel <see cref="TextureFormat.R8"/> with <c>makeNoLongerReadable: true</c> (~8x memory reduction).</item>
    ///   <item>Tracks a scene-change generation stamp so <see cref="EvictTransientMasks"/> only evicts non-resident masks
    ///         not used in the newly active scene, and assigns stable pool keys per canonical path so reloaded masks reuse material clones.</item>
    /// </list>
    /// </summary>
    internal static class MaskCache
    {
        internal readonly struct MaskCacheKey : IEquatable<MaskCacheKey>
        {
            public readonly int TextureInstanceId;
            public readonly string CollectionStem;
            public readonly string? MaterialStem;

            public MaskCacheKey(int textureInstanceId, string collectionStem, string? materialStem)
            {
                TextureInstanceId = textureInstanceId;
                CollectionStem = collectionStem;
                MaterialStem = materialStem;
            }

            public bool Equals(MaskCacheKey other) =>
                TextureInstanceId == other.TextureInstanceId
                && string.Equals(CollectionStem, other.CollectionStem, StringComparison.Ordinal)
                && string.Equals(MaterialStem, other.MaterialStem, StringComparison.OrdinalIgnoreCase);

            public override bool Equals(object? obj) => obj is MaskCacheKey other && Equals(other);

            public override int GetHashCode()
            {
                unchecked
                {
                    var h = TextureInstanceId;
                    h = (h * 397) ^ StringComparer.Ordinal.GetHashCode(CollectionStem);
                    h = (h * 397) ^ (MaterialStem != null ? StringComparer.OrdinalIgnoreCase.GetHashCode(MaterialStem) : 0);
                    return h;
                }
            }

            public override string ToString() =>
                MaterialStem != null
                    ? $"{TextureInstanceId}:{CollectionStem}:{MaterialStem}"
                    : $"{TextureInstanceId}:{CollectionStem}";
        }

        internal sealed class DimensionRejectionCache
        {
            private readonly Dictionary<MaskCacheKey, (int Width, int Height)> _rejected = new();

            public void Record(MaskCacheKey key, int width, int height) =>
                _rejected[key] = (width, height);

            public bool IsRejectedFor(MaskCacheKey key, int width, int height) =>
                _rejected.TryGetValue(key, out var dims) && dims.Width == width && dims.Height == height;

            public bool ShouldRetryAndClear(MaskCacheKey key, int width, int height)
            {
                if (!_rejected.TryGetValue(key, out var dims))
                    return true;
                if (dims.Width == width && dims.Height == height)
                    return false;
                _rejected.Remove(key);
                return true;
            }

            public void Remove(MaskCacheKey key) => _rejected.Remove(key);
            public void Clear() => _rejected.Clear();
        }

        private static readonly Dictionary<string, Texture2D> ByMaskFilePath = new(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<MaskCacheKey, Texture2D?> ByTextureCollectionKey = new();
        private static readonly DimensionRejectionCache RejectedDimensions = new();
        private static readonly Dictionary<string, Texture2D?> ByTexture2DMaskName = new(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<Texture2D, int> LastUsedScene = new();
        private static readonly Dictionary<string, int> StablePoolKeyByPath = new(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<int, int> StablePoolKeyByTextureId = new();
        private static readonly HashSet<MaskCacheKey> MaskDiagLoggedCompositeKeys = new();
        private static int _sceneGeneration = 1;
        private static int _nextStablePoolKey = 1;

        /// <summary>Advances the scene generation so newly loaded masks are never evicted by the previous room's unload.</summary>
        internal static void OnActiveSceneChanged() => _sceneGeneration++;

        /// <summary>
        /// Stable per-file-path pool key for <see cref="CloakMaterialPool{TMat}"/> so a transient mask
        /// reloaded after eviction reuses the existing material clone instead of allocating a new one.
        /// </summary>
        internal static int GetStableMaskPoolKey(Texture2D? mask)
        {
            if (mask == null) return 0;
            return StablePoolKeyByTextureId.TryGetValue(mask.GetInstanceID(), out var stableKey)
                ? stableKey
                : mask.GetInstanceID();
        }

        private static void RegisterStablePoolKey(string path, Texture2D tex)
        {
            if (!StablePoolKeyByPath.TryGetValue(path, out var key))
            {
                key = _nextStablePoolKey++;
                StablePoolKeyByPath[path] = key;
            }
            StablePoolKeyByTextureId[tex.GetInstanceID()] = key;
        }

        internal static bool IsMaskConfirmedAbsentForBinding(
            Texture mainTex,
            string? tk2dCollectionName,
            string? materialName = null)
        {
            if (mainTex == null || mainTex.width <= 0)
                return false;

            var collectionStem = CloakDiskNames.CollectionFolder(tk2dCollectionName);
            var materialStem = CloakDiskNames.MaterialSpritesheetStem(materialName);
            var key = new MaskCacheKey(mainTex.GetInstanceID(), collectionStem, materialStem);
            if (RejectedDimensions.IsRejectedFor(key, mainTex.width, mainTex.height))
                return true;
            return ByTextureCollectionKey.TryGetValue(key, out var v) && v == null;
        }

        /// <summary>
        /// Evicts non-resident (room/boss/cutscene) tk2d masks and standalone Texture2D masks that were NOT
        /// referenced in the current scene generation, keeping VRAM bounded without thrashing newly loaded rooms.
        /// </summary>
        internal static void EvictTransientMasks()
        {
            var evictedTextures = new HashSet<Texture2D>();
            List<string>? tk2dPathsToRemove = null;

            foreach (var kvp in ByMaskFilePath)
            {
                var folder = Path.GetFileName(Path.GetDirectoryName(kvp.Key));
                if (MaskIndex.IsResidentCollection(folder))
                    continue;
                if (kvp.Value != null && LastUsedScene.TryGetValue(kvp.Value, out var usedGen) && usedGen >= _sceneGeneration)
                    continue;

                (tk2dPathsToRemove ??= new List<string>()).Add(kvp.Key);
                if (kvp.Value != null)
                    evictedTextures.Add(kvp.Value);
            }

            if (tk2dPathsToRemove != null)
            {
                for (var i = 0; i < tk2dPathsToRemove.Count; i++)
                {
                    ByMaskFilePath.Remove(tk2dPathsToRemove[i]);
                }
            }

            List<string>? t2dPathsToRemove = null;
            foreach (var kvp in ByTexture2DMaskName)
            {
                if (kvp.Value != null && LastUsedScene.TryGetValue(kvp.Value, out var usedGen) && usedGen >= _sceneGeneration)
                    continue;

                (t2dPathsToRemove ??= new List<string>()).Add(kvp.Key);
                if (kvp.Value != null)
                    evictedTextures.Add(kvp.Value);
            }

            if (t2dPathsToRemove != null)
            {
                for (var i = 0; i < t2dPathsToRemove.Count; i++)
                {
                    ByTexture2DMaskName.Remove(t2dPathsToRemove[i]);
                }
            }

            List<MaskCacheKey>? keysToRemove = null;
            foreach (var kvp in ByTextureCollectionKey)
            {
                var shouldRemove = kvp.Value != null
                    ? evictedTextures.Contains(kvp.Value)
                    : !MaskIndex.IsResidentCollection(kvp.Key.CollectionStem);
                if (shouldRemove)
                    (keysToRemove ??= new List<MaskCacheKey>()).Add(kvp.Key);
            }

            if (keysToRemove != null)
            {
                for (var i = 0; i < keysToRemove.Count; i++)
                {
                    ByTextureCollectionKey.Remove(keysToRemove[i]);
                    RejectedDimensions.Remove(keysToRemove[i]);
                }
            }

            foreach (var tex in evictedTextures)
            {
                LastUsedScene.Remove(tex);
                StablePoolKeyByTextureId.Remove(tex.GetInstanceID());
                UnityEngine.Object.Destroy(tex);
            }

            if (evictedTextures.Count > 0)
            {
                CloakRendererRegistry.InvalidateAll();
                CloakSpriteRendererTint.InvalidateAll();

                if (CloakDebugConfig.DebugLogging)
                    Log.Info($"[CloakMasks] Evicted {evictedTextures.Count} stale transient mask texture(s).");
            }
        }

        /// <summary>
        /// SpriteRenderer fallback masks under <c>CloakMasks/Texture2D/&lt;texture-or-sprite&gt;.png</c>.
        /// Validates texture dimensions on both cache hits and fresh loads.
        /// </summary>
        public static bool TryGetTexture2DMask(Texture? texture, string? spriteName, [NotNullWhen(true)] out Texture2D? mask)
        {
            mask = null;
            if (string.IsNullOrEmpty(MaskResolver.PluginDir))
                return false;

            var textureName = texture != null ? texture.name : null;
            if (!MaskResolver.Index.TryResolveTexture2DMaskPath(textureName, spriteName, out var path))
            {
                if (CloakDebugConfig.DumpDiscoveredTextures && texture != null)
                    MaskAuthoring.CaptureMissing(texture, "Texture2D", textureName, spriteName);
                return false;
            }

            if (ResidentFrames.TryGetValue(path, out var resident) && resident != null)
            {
                if (texture != null && (resident.width != texture.width || resident.height != texture.height))
                    return false;
                mask = resident;
                return true;
            }

            if (ByTexture2DMaskName.TryGetValue(path, out var cached))
            {
                if (cached == null) return false;
                if (texture != null && (cached.width != texture.width || cached.height != texture.height))
                    return false;

                LastUsedScene[cached] = _sceneGeneration;
                mask = cached;
                return true;
            }

            var maskTex = LoadMaskFromDisk(path);
            if (maskTex == null)
            {
                ByTexture2DMaskName[path] = null;
                return false;
            }

            var stem = Path.GetFileNameWithoutExtension(path);
            maskTex.wrapMode = TextureWrapMode.Clamp;
            maskTex.filterMode = FilterMode.Bilinear;
            maskTex.name = $"CloakMask:Texture2D/{stem}";
            ByTexture2DMaskName[path] = maskTex;
            LastUsedScene[maskTex] = _sceneGeneration;

            if (texture != null && (maskTex.width != texture.width || maskTex.height != texture.height))
            {
                Log.Warn($"[CloakMasks] '{path}' size {maskTex.width}x{maskTex.height} does not match texture " +
                         $"'{texture.name}' ({texture.width}x{texture.height}). Ignoring for this binding.");
                return false;
            }

            if (texture != null && CloakDebugConfig.DumpDiscoveredTextures)
                MaskAuthoring.CaptureExisting(texture, path, textureName ?? spriteName);

            mask = maskTex;
            return true;
        }

        /// <summary>
        /// Returns an R8 linear <see cref="Texture2D"/> mask for <paramref name="mainTex"/> if one is indexed
        /// and matches the atlas dimensions. Missing or invalid masks return <c>false</c> with zero filesystem probes.
        /// </summary>
        public static bool TryGetMaskForMainTexture(
            Texture? mainTex,
            string? tk2dCollectionName,
            [NotNullWhen(true)] out Texture2D? mask,
            string? materialName = null)
        {
            mask = null;

            if (mainTex == null || string.IsNullOrEmpty(MaskResolver.PluginDir))
                return false;
            if (mainTex.width <= 0 || mainTex.height <= 0)
                return false;

            var stemPrimary = CloakDiskNames.CollectionFolder(tk2dCollectionName);
            var texId = mainTex.GetInstanceID();
            var materialStemRaw = CloakDiskNames.MaterialSpritesheetStem(materialName);
            var compositeKey = new MaskCacheKey(texId, stemPrimary, materialStemRaw);

            var logDetail = CloakDebugConfig.LogMaskResolutionDiagnostics
                            && !MaskDiagLoggedCompositeKeys.Contains(compositeKey);

            void FinishMaskDiag()
            {
                if (logDetail)
                    MaskDiagLoggedCompositeKeys.Add(compositeKey);
            }

            if (!RejectedDimensions.ShouldRetryAndClear(compositeKey, mainTex.width, mainTex.height))
                return false;

            if (ByTextureCollectionKey.TryGetValue(compositeKey, out var cachedById))
            {
                if (cachedById == null)
                {
                    if (logDetail)
                    {
                        Log.Info($"[CloakMasksDiag] cache hit — no mask for compositeKey={compositeKey} tex='{mainTex.name}' id={texId}");
                        FinishMaskDiag();
                    }

                    return false;
                }

                if (cachedById.width != mainTex.width || cachedById.height != mainTex.height)
                {
                    Log.Warn($"[CloakMasks] '{cachedById.name}' size {cachedById.width}x{cachedById.height} does not match atlas " +
                             $"'{mainTex.name}' ({mainTex.width}x{mainTex.height}). Ignoring until texture dimensions change.");
                    RejectedDimensions.Record(compositeKey, mainTex.width, mainTex.height);
                    return false;
                }

                LastUsedScene[cachedById] = _sceneGeneration;
                mask = cachedById;
                return true;
            }

            var texName = string.IsNullOrEmpty(mainTex.name) ? $"tex_{texId}" : mainTex.name;
            if (!MaskResolver.Index.TryResolveTk2dMaskPath(tk2dCollectionName, texName, materialName, out var resolvedPath))
            {
                if (CloakDebugConfig.DumpDiscoveredTextures)
                    MaskAuthoring.CaptureMissing(mainTex, stemPrimary, texName);

                ByTextureCollectionKey[compositeKey] = null;
                if (logDetail)
                {
                    Log.Info($"[CloakMasksDiag] RESULT: no indexed mask for compositeKey={compositeKey} tex='{mainTex.name}'");
                    FinishMaskDiag();
                }

                return false;
            }

            if (ByMaskFilePath.TryGetValue(resolvedPath, out var alreadyLoaded) && alreadyLoaded != null)
            {
                LastUsedScene[alreadyLoaded] = _sceneGeneration;
                ByTextureCollectionKey[compositeKey] = alreadyLoaded;
                if (alreadyLoaded.width != mainTex.width || alreadyLoaded.height != mainTex.height)
                {
                    Log.Warn($"[CloakMasks] '{resolvedPath}' size {alreadyLoaded.width}x{alreadyLoaded.height} does not match atlas " +
                             $"'{mainTex.name}' ({mainTex.width}x{mainTex.height}). Ignoring until texture dimensions change.");
                    RejectedDimensions.Record(compositeKey, mainTex.width, mainTex.height);
                    return false;
                }

                mask = alreadyLoaded;
                return true;
            }

            var maskTex = LoadMaskFromDisk(resolvedPath);
            if (maskTex == null)
            {
                ByTextureCollectionKey[compositeKey] = null;
                if (logDetail)
                {
                    Log.Info($"[CloakMasksDiag] RESULT: failed load for '{resolvedPath}'");
                    FinishMaskDiag();
                }

                return false;
            }

            CacheAtlas(resolvedPath, maskTex);
            ByTextureCollectionKey[compositeKey] = maskTex;

            if (maskTex.width != mainTex.width || maskTex.height != mainTex.height)
            {
                Log.Warn($"[CloakMasks] '{resolvedPath}' size {maskTex.width}x{maskTex.height} does not match atlas " +
                         $"'{mainTex.name}' ({mainTex.width}x{mainTex.height}). Ignoring until texture dimensions change.");
                RejectedDimensions.Record(compositeKey, mainTex.width, mainTex.height);
                if (logDetail) FinishMaskDiag();
                return false;
            }

            if (CloakDebugConfig.DumpDiscoveredTextures)
                MaskAuthoring.CaptureExisting(mainTex, resolvedPath);

            mask = maskTex;
            if (logDetail)
            {
                Log.Info($"[CloakMasksDiag] RESULT: OK loaded R8 mask '{maskTex.name}' ({maskTex.width}x{maskTex.height}, fmt={maskTex.format})");
                FinishMaskDiag();
            }

            return true;
        }

        private static void CacheAtlas(string resolvedPath, Texture2D maskTex)
        {
            maskTex.wrapMode = TextureWrapMode.Clamp;
            maskTex.filterMode = FilterMode.Bilinear;
            var folderStem = Path.GetFileName(Path.GetDirectoryName(resolvedPath));
            var loadedStem = Path.GetFileNameWithoutExtension(resolvedPath);
            maskTex.name = $"CloakMask:{folderStem}/{loadedStem}";

            RegisterStablePoolKey(resolvedPath, maskTex);
            ByMaskFilePath[resolvedPath] = maskTex;
            LastUsedScene[maskTex] = _sceneGeneration;
        }

        internal static void PrepareAtlas(string collection, string stem)
        {
            if (CloakDebugConfig.DumpDiscoveredTextures || !SystemInfo.SupportsTextureFormat(TextureFormat.R8)
                || !MaskResolver.Index.TryResolveTk2dMaskPath(collection, stem, null, out var path)
                || (ByMaskFilePath.TryGetValue(path, out var cached) && cached != null)) return;

            // Leave custom images to the normal first-use path, including dimension checks.
            var texture = LoadMaskFromDisk(path, compiledOnly: true);
            if (texture != null) CacheAtlas(path, texture);
        }

        private static unsafe Texture2D Upload(CompiledMask compiled)
        {
            ScannerProfile.Begin(ScannerProfile.Phase.CreateR8);
            var ready = new Texture2D(compiled.Width, compiled.Height, TextureFormat.R8, mipChain: false, linear: true, createUninitialized: true);
            ScannerProfile.End(ScannerProfile.Phase.CreateR8);
            try
            {
                // Skip Unity's initial fill and clear exactly once with the engine's native
                // memset. Sparse spans leave most texels untouched. Never upload on failure.
                ScannerProfile.Begin(ScannerProfile.Phase.WriteR8);
                var pixels = ready.GetRawTextureData<byte>().AsSpan();
                fixed (byte* ptr = pixels)
                    Unity.Collections.LowLevel.Unsafe.UnsafeUtility.MemClear(ptr, pixels.Length);
                compiled.WriteIntoClearedBuffer(pixels);
                ScannerProfile.End(ScannerProfile.Phase.WriteR8);
                ScannerProfile.Begin(ScannerProfile.Phase.ApplyR8);
                ready.Apply(updateMipmaps: false, makeNoLongerReadable: true);
                ScannerProfile.End(ScannerProfile.Phase.ApplyR8);
                return ready;
            }
            catch
            {
                UnityEngine.Object.Destroy(ready);
                throw;
            }
        }

        // Only the shipped standalone animation frames share this bounded startup cache.
        // New and edited PNGs continue through transient loading and eviction.
        private static readonly Dictionary<string, Texture2D> ResidentFrames = new(StringComparer.OrdinalIgnoreCase);

        private static bool _warmed;
        private const int FrameBudgetBytes = 24 * 1024 * 1024;

        internal static void WarmStandaloneFrames()
        {
            if (_warmed || CloakDebugConfig.DumpDiscoveredTextures || !SystemInfo.SupportsTextureFormat(TextureFormat.R8)) return;
            _warmed = true;
#if PROFILE_SCANNER
            var warmup = System.Diagnostics.Stopwatch.StartNew();
#endif
            var shared = new Dictionary<long, Texture2D>();
            int remaining = FrameBudgetBytes;
            foreach (var path in MaskResolver.Index.Texture2DPaths)
            {
                try
                {
                    if (!CompiledMask.TryRead(File.ReadAllBytes(path), out var compiled)) continue;
                    if (!shared.TryGetValue(compiled.EntryOffset, out var texture))
                    {
                        int bytes = checked(compiled.Width * compiled.Height);
                        if (bytes > remaining) continue;
                        texture = Upload(compiled);
                        texture.wrapMode = TextureWrapMode.Clamp;
                        texture.filterMode = FilterMode.Bilinear;
                        texture.name = $"CloakMask:Texture2D/{Path.GetFileNameWithoutExtension(path)}";
                        shared.Add(compiled.EntryOffset, texture);
                        remaining -= bytes;
                    }
                    ResidentFrames[path] = texture;
                }
                catch (Exception ex)
                {
                    Log.Warn($"[CloakMasks] Failed to preload '{path}': {ex.Message}");
                }
            }
#if PROFILE_SCANNER
            Log.Info($"[ScanWarmup] {ResidentFrames.Count} paths, {shared.Count} textures, {FrameBudgetBytes - remaining} bytes in {warmup.Elapsed.TotalMilliseconds:F2} ms");
#endif
        }

        private static Texture2D? LoadMaskFromDisk(string path, bool compiledOnly = false)
        {
            try
            {
                ScannerProfile.Begin(ScannerProfile.Phase.ReadPack);
                var bytes = File.ReadAllBytes(path);
                var supportsR8 = SystemInfo.SupportsTextureFormat(TextureFormat.R8);
                if (supportsR8 && CompiledMask.TryRead(bytes, out var compiled))
                {
                    ScannerProfile.End(ScannerProfile.Phase.ReadPack);
                    if (compiledOnly && (long)compiled.Width * compiled.Height > 16L * 1024 * 1024) return null;
#if PROFILE_SCANNER
                    Log.Info($"[ScanAtlas] {Time.frameCount} {(compiledOnly ? "prepare" : "demand")} {compiled.Width}x{compiled.Height} {path}");
#endif
                    return Upload(compiled);
                }

                ScannerProfile.End(ScannerProfile.Phase.ReadPack);
                if (compiledOnly) return null;
                // Preserve loose PNG authoring and devices without single-channel support.
                var decoded = new Texture2D(2, 2, TextureFormat.RGBA32, mipChain: false, linear: true);
                if (!decoded.LoadImage(bytes, markNonReadable: false))
                {
                    UnityEngine.Object.Destroy(decoded);
                    return null;
                }

                if (decoded.format == TextureFormat.R8 || !supportsR8)
                {
                    decoded.Apply(updateMipmaps: false, makeNoLongerReadable: true);
                    return decoded;
                }

                var w = decoded.width;
                var h = decoded.height;
                var pixels = decoded.GetPixels32();
                UnityEngine.Object.Destroy(decoded);

                var r8 = new byte[w * h];
                for (var i = 0; i < r8.Length; i++)
                    r8[i] = pixels[i].r;

                var mask = new Texture2D(w, h, TextureFormat.R8, mipChain: false, linear: true);
                mask.LoadRawTextureData(r8);
                mask.Apply(updateMipmaps: false, makeNoLongerReadable: true);
                return mask;
            }
            catch (Exception ex)
            {
                Log.Warn($"[CloakMasks] Failed to read '{path}': {ex.Message}");
                return null;
            }
        }
    }
}
