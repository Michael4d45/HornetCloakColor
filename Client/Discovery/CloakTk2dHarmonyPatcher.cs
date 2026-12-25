using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using HarmonyLib;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Unified, event-driven Harmony patcher for sprite material/spawn updates.
    /// Hooks:
    /// <list type="bullet">
    ///   <item>Concrete <c>UpdateMaterial()</c> on <c>tk2dSprite</c>, <c>tk2dClippedSprite</c>,
    ///         <c>tk2dSlicedSprite</c>, and <c>tk2dTiledSprite</c> — fires the exact moment tk2d swaps a material.</item>
    ///   <item><c>tk2dSprite.Awake</c> — same-frame tint for transient effects (e.g. spike death clones).</item>
    ///   <item><c>UpdateColors</c> on concrete subclasses.</item>
    ///   <item><c>SpriteRenderer.sprite</c> setter via <see cref="CloakSpriteRendererTintPatcher"/>.</item>
    /// </list>
    /// </summary>
    internal static class CloakTk2dHarmonyPatcher
    {
        private const string HarmonyId = "hornet.cloak.color.tk2d";
        private static bool _applied;

        // SetColors runs inside UpdateGeometry before the renderer switches atlases.
        // UpdateMaterial observes the finished swap, including SSMP skin initialization.
        private static readonly string[] TargetMethods =
        {
            "UpdateMaterial",
            "UpdateColors",
        };

        internal static void Apply()
        {
            if (_applied) return;
            _applied = true;

            var harmony = new Harmony(HarmonyId);
            var postfix = new HarmonyMethod(
                AccessTools.Method(typeof(CloakTk2dHarmonyPatcher), nameof(Tk2dSprite_Postfix)));

            var patchedLabels = new List<string>();
            foreach (var method in DiscoverTargetMethods())
                TryPatch(harmony, method, postfix, patchedLabels);

            // Standalone Texture2D SpriteRenderer hook
            CloakSpriteRendererTintPatcher.Apply(harmony);

            if (patchedLabels.Count > 0)
            {
                Log.Info(
                    $"HornetCloakColor: hooked {patchedLabels.Count} tk2d method(s): " +
                    string.Join(", ", patchedLabels));
            }
            else
            {
                Log.Warn("CloakTk2dHarmonyPatcher: no tk2d methods were patched — hero LateUpdate/pre-render and scene-load scans remain active.");
            }
        }

        internal static List<MethodInfo> DiscoverTargetMethods() =>
            DiscoverTargetMethods(typeof(tk2dBaseSprite), typeof(tk2dSprite), namePrefix: "tk2d");

        internal static List<MethodInfo> DiscoverTargetMethods(Type baseSpriteType, Type spriteType, string namePrefix)
        {
            var seen = new HashSet<string>(StringComparer.Ordinal);
            var result = new List<MethodInfo>();

            void AddIfEligible(MethodInfo? method)
            {
                if (method == null || method.IsAbstract || (method.Attributes & MethodAttributes.PinvokeImpl) != 0)
                    return;

                try
                {
                    if (method.GetMethodBody() == null)
                        return;
                }
                catch
                {
                    return;
                }

                var key = $"{method.MetadataToken:X8}:{method.DeclaringType!.AssemblyQualifiedName}";
                if (seen.Add(key))
                    result.Add(method);
            }

            AddIfEligible(AccessTools.Method(spriteType, "Awake"));

            foreach (var type in EnumerateSpriteTypes(baseSpriteType, spriteType, namePrefix))
            {
                foreach (var methodName in TargetMethods)
                {
                    foreach (var method in type.GetMethods(
                        BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly))
                    {
                        if (method.Name == methodName)
                            AddIfEligible(method);
                    }
                }
            }

            return result;
        }

        private static IEnumerable<Type> EnumerateSpriteTypes(Type root, Type primarySprite, string namePrefix)
        {
            yield return root;
            if (primarySprite != root)
                yield return primarySprite;

            Type[] types;
            try
            {
                types = root.Assembly.GetTypes();
            }
            catch (ReflectionTypeLoadException e)
            {
                types = e.Types.Where(t => t != null).Cast<Type>().ToArray();
            }
            catch
            {
                yield break;
            }

            foreach (var t in types)
            {
                if (t.IsAbstract || !t.IsClass || !root.IsAssignableFrom(t))
                    continue;
                if (!t.Name.StartsWith(namePrefix, StringComparison.Ordinal))
                    continue;
                if (t == root || t == primarySprite)
                    continue;
                yield return t;
            }
        }

        private static void TryPatch(
            Harmony harmony,
            MethodInfo method,
            HarmonyMethod postfix,
            List<string> patchedLabels)
        {
            var ps = method.GetParameters();
            var sig = ps.Length == 0
                ? method.Name
                : $"{method.Name}({string.Join(",", ps.Select(p => p.ParameterType.Name))})";
            var label = $"{method.DeclaringType!.Name}.{sig}";

            try
            {
                harmony.Patch(method, postfix: postfix);
                patchedLabels.Add(label);
            }
            catch (Exception ex)
            {
                Log.Warn($"CloakTk2dHarmonyPatcher: skipped {label} ({ex.GetType().Name}: {ex.Message}).");
            }
        }

        private static void Tk2dSprite_Postfix(tk2dBaseSprite __instance)
        {
            if (__instance == null)
                return;

            // Inline try/catch avoids per-call closure allocation on hot UpdateMaterial/UpdateColors paths.
            try
            {
                ScannerProfile.Begin(ScannerProfile.Phase.Hook);
                RouteSprite(__instance);
            }
            catch (Exception ex)
            {
                Log.Warn($"CloakTk2dHarmonyPatcher: postfix threw on '{__instance.name}': {ex}");
            }
            finally { ScannerProfile.End(ScannerProfile.Phase.Hook); }
        }

        private static void RouteSprite(tk2dBaseSprite sprite)
        {
            ScannerProfile.Begin(ScannerProfile.Phase.FindOwner);
            var recolor = CloakRecolor.TryFindEnclosing(sprite.transform);
            ScannerProfile.End(ScannerProfile.Phase.FindOwner);
            if (recolor != null)
            {
                ScannerProfile.Begin(ScannerProfile.Phase.ApplyOwner);
                recolor.ApplyFromTk2dPipeline(sprite);
                ScannerProfile.End(ScannerProfile.Phase.ApplyOwner);
                return;
            }

            ScannerProfile.Begin(ScannerProfile.Phase.Orphan);
            CloakSceneScanner.OnTk2dSpriteUpdated(sprite);
            ScannerProfile.End(ScannerProfile.Phase.Orphan);
        }
    }
}
