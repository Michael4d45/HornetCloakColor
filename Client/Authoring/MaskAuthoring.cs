using System;
using System.Collections.Generic;
using System.IO;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>Optional capture and template generation. The runtime cache only reads masks.</summary>
    internal static class MaskAuthoring
    {
        private static readonly HashSet<string> DumpedOriginalPaths = new(StringComparer.OrdinalIgnoreCase);
        private static readonly HashSet<string> DumpedTemplatePaths = new(StringComparer.OrdinalIgnoreCase);

        public static void SweepAllowlistedLoadedTexturesForMissingMaskDumps()
        {
            var hasAllowEntries = CloakDebugConfig.MissingMaskDumpAllowlist.Count > 0
                                  || CloakDebugConfig.MissingMaskDumpAllowlistPrefixes.Count > 0;
            if (!hasAllowEntries || string.IsNullOrEmpty(MaskResolver.PluginDir) || !CloakDebugConfig.DumpDiscoveredTextures)
                return;

            var texes = Resources.FindObjectsOfTypeAll<Texture2D>();
            var dumped = 0;
            var matched = 0;
            var skipped = 0;
            foreach (var tex in texes)
            {
                if (tex == null || tex.width <= 0 || tex.height <= 0)
                    continue;

                var stem = CloakDiskNames.SanitizeFileStem(tex.name);
                if (!CloakDebugConfig.ShouldAutoDumpMissingMask(tex.name))
                    continue;

                matched++;
                var path = Path.Combine(MaskResolver.PluginDir, "CloakMasks", "Texture2D", $"{stem}.png");
                if (File.Exists(path))
                {
                    skipped++;
                    continue;
                }

                MaybeDumpDiscoveredTextureFiles(tex, path, createEmptyMask: true, missingMaskAutoDump: true);
                dumped++;
            }

            Log.Info(
                $"[CloakMasks] allowlistSweep: scanned {texes.Length} Texture2D(s); matched={matched}; skipped={skipped}; wrote={dumped}.");
        }

        internal static void CaptureMissing(Texture texture, string folder, string? name, string? alternate = null)
        {
            if (string.IsNullOrWhiteSpace(name) || !CloakDebugConfig.ShouldAutoDumpMissingMask(name))
            {
                if (string.IsNullOrWhiteSpace(alternate) || !CloakDebugConfig.ShouldAutoDumpMissingMask(alternate))
                    return;
                name = alternate;
            }

            var path = Path.Combine(MaskResolver.PluginDir, "CloakMasks", folder, CloakDiskNames.SanitizeFileStem(name) + ".png");
            MaybeDumpDiscoveredTextureFiles(texture, path, createEmptyMask: true, missingMaskAutoDump: true);
        }

        internal static void CaptureExisting(Texture texture, string path, string? allowlistName = null)
        {
            if (allowlistName == null || CloakDebugConfig.ShouldAutoDumpMissingMask(allowlistName))
                MaybeDumpDiscoveredTextureFiles(texture, path, createEmptyMask: false);
        }

        private static void MaybeDumpDiscoveredTextureFiles(
            Texture mainTex,
            string maskPath,
            bool createEmptyMask,
            bool missingMaskAutoDump = false)
        {
            if (!CloakDebugConfig.DumpDiscoveredTextures)
                return;

            var logTag = missingMaskAutoDump ? "missingMaskDump" : "dumpDiscoveredTextures";
            var dir = Path.GetDirectoryName(maskPath);
            var maskStem = Path.GetFileNameWithoutExtension(maskPath);
            if (string.IsNullOrEmpty(dir) || string.IsNullOrEmpty(maskStem))
                return;

            var w = mainTex.width;
            var h = mainTex.height;
            if (w <= 0 || h <= 0)
                return;

            Directory.CreateDirectory(dir);
            MaybeWriteOriginalTexture(mainTex, Path.Combine(dir, $"{maskStem}-original.png"), w, h, logTag);
            if (createEmptyMask)
                MaybeWriteEmptyMask(maskPath, w, h, logTag);
        }

        private static void MaybeWriteOriginalTexture(Texture mainTex, string outPath, int w, int h, string logTag)
        {
            if (DumpedOriginalPaths.Contains(outPath) || File.Exists(outPath))
                return;

            var rt = RenderTexture.GetTemporary(w, h, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.Linear);
            var prev = RenderTexture.active;
            Texture2D? dst = null;
            try
            {
                Graphics.Blit(mainTex, rt);
                RenderTexture.active = rt;
                dst = new Texture2D(w, h, TextureFormat.RGBA32, false, true);
                dst.ReadPixels(new Rect(0, 0, w, h), 0, 0);
                dst.Apply(false, false);
                File.WriteAllBytes(outPath, dst.EncodeToPNG());
                DumpedOriginalPaths.Add(outPath);
                Log.Info($"[CloakMasks] {logTag}: wrote '{outPath}'.");
            }
            catch (Exception ex)
            {
                Log.Warn($"[CloakMasks] {logTag}: could not write '{outPath}': {ex.Message}");
            }
            finally
            {
                if (dst != null) UnityEngine.Object.Destroy(dst);
                RenderTexture.active = prev;
                RenderTexture.ReleaseTemporary(rt);
            }
        }

        private static void MaybeWriteEmptyMask(string maskPath, int w, int h, string logTag)
        {
            if (DumpedTemplatePaths.Contains(maskPath) || File.Exists(maskPath))
                return;

            Texture2D? mask = null;
            try
            {
                mask = new Texture2D(w, h, TextureFormat.RGBA32, false, true);
                var pixels = new Color32[w * h];
                mask.SetPixels32(pixels);
                mask.Apply(false, false);
                File.WriteAllBytes(maskPath, mask.EncodeToPNG());
                DumpedTemplatePaths.Add(maskPath);
                Log.Info($"[CloakMasks] {logTag}: wrote empty mask template '{maskPath}'.");
            }
            catch (Exception ex)
            {
                Log.Warn($"[CloakMasks] {logTag}: could not write empty mask '{maskPath}': {ex.Message}");
            }
            finally
            {
                if (mask != null) UnityEngine.Object.Destroy(mask);
            }
        }
    }
}
