using System;
using System.Reflection;
using HarmonyLib;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Hooks vanilla local map icon positioning so the local Hornet compass mask receives the chosen cloak color:
    /// <list type="bullet">
    ///   <item><see cref="GameMap.PositionCompassAndCorpse"/> — local player icon on the zoomed-in (per-area) map.</item>
    ///   <item><c>InventoryWideMap.UpdatePositions</c> / <c>PositionIcon</c> — local player icon on the wide map.</item>
    /// </list>
    /// SSMP remote player map icons are hooked separately by <c>HornetCloakColor.SSMP.Client</c>.
    /// </summary>
    internal static class MapMaskHarmonyPatcher
    {
        private const string HarmonyId = "hornet.cloak.color.mapmask";
        private static bool _applied;
        private static Type? _wideMapType;
        private static FieldInfo? _wideMapCompassField;

        internal static void Apply()
        {
            if (_applied) return;
            _applied = true;

            var harmony = new Harmony(HarmonyId);

            var gameMapPosition = AccessTools.Method(typeof(GameMap), nameof(GameMap.PositionCompassAndCorpse));
            if (gameMapPosition != null)
            {
                harmony.Patch(
                    gameMapPosition,
                    postfix: new HarmonyMethod(AccessTools.Method(typeof(MapMaskHarmonyPatcher), nameof(GameMap_PositionCompassAndCorpse_Postfix))));
            }

            var wideMapType = FindWideMapType(typeof(GameMap).Assembly);
            if (wideMapType != null)
            {
                _wideMapType = wideMapType;
                _wideMapCompassField = FindCompassField(wideMapType);
                var update = AccessTools.Method(wideMapType, "UpdatePositions");
                if (update != null)
                {
                    harmony.Patch(
                        update,
                        postfix: new HarmonyMethod(AccessTools.Method(typeof(MapMaskHarmonyPatcher), nameof(InventoryWideMap_UpdatePositions_Postfix))));
                    Log.Info("Hooked InventoryWideMap.UpdatePositions");
                }
                else
                {
                    Log.Warn("InventoryWideMap.UpdatePositions not found");
                }

                var positionIcon = AccessTools.Method(wideMapType, "PositionIcon");
                if (positionIcon != null)
                {
                    harmony.Patch(
                        positionIcon,
                        postfix: new HarmonyMethod(AccessTools.Method(typeof(MapMaskHarmonyPatcher), nameof(InventoryWideMap_PositionIcon_Postfix))));
                    Log.Info("Hooked InventoryWideMap.PositionIcon");
                }
            }
            else
            {
                Log.Warn("InventoryWideMap type not found — wide-map tint disabled");
            }
        }

        private static void GameMap_PositionCompassAndCorpse_Postfix(GameMap __instance)
        {
            var plugin = HornetCloakColorPlugin.Instance;
            if (plugin == null) return;

            LocalMapMaskTint.Refresh(__instance, plugin.ColorConfig.EffectiveColor);
        }

        private static void InventoryWideMap_UpdatePositions_Postfix(object __instance)
        {
            var plugin = HornetCloakColorPlugin.Instance;
            if (plugin == null) return;

            try
            {
                var iconTransform = ResolveWideMapCompassIcon(__instance);
                if (iconTransform == null)
                {
                    if (CloakDebugConfig.LogMapIconDiagnostics)
                        Log.Warn("InventoryWideMap: could not resolve compass icon transform in UpdatePositions postfix");
                    return;
                }

                if (CloakDebugConfig.LogMapIconDiagnostics)
                    Log.Info($"InventoryWideMap.UpdatePositions tint -> {iconTransform.name}");

                LocalMapMaskTint.RefreshObject(iconTransform.gameObject, plugin.ColorConfig.EffectiveColor);
            }
            catch (Exception ex)
            {
                Log.Warn($"MapMaskHarmonyPatcher: wide-map tint failed: {ex.Message}");
            }
        }

        // TypeByName lists the types of each loaded assembly until one matches (about 100 ms at startup).
        internal static Type? FindWideMapType(Assembly gameAssembly)
        {
            Type? type = null;
            try
            {
                type = gameAssembly.GetType("InventoryWideMap");
            }
            catch
            {
                // Mono throws when the type exists but cannot load. TypeByName skips such types.
            }

            return type ?? AccessTools.TypeByName("InventoryWideMap");
        }

        internal static FieldInfo? FindCompassField(Type type) =>
            type.GetField("compassIcon", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);

        private static Transform? ResolveWideMapCompassIcon(object instance)
        {
            var type = instance.GetType();
            var compassField = type == _wideMapType ? _wideMapCompassField : FindCompassField(type);
            if (compassField?.GetValue(instance) is Transform fieldTransform && fieldTransform != null)
                return fieldTransform;

            if (instance is MonoBehaviour mb && mb != null)
            {
                var found = mb.transform.Find("Compass Icon");
                if (found != null) return found;
            }

            return null;
        }

        private static void InventoryWideMap_PositionIcon_Postfix(object __instance, Transform icon, bool isActive)
        {
            var plugin = HornetCloakColorPlugin.Instance;
            if (plugin == null || icon == null) return;

            try
            {
                var compassRef = ResolveWideMapCompassIcon(__instance);
                var isCompass = compassRef != null
                    ? ReferenceEquals(icon, compassRef)
                    : icon.name == "Compass Icon";
                if (!isCompass) return;

                if (CloakDebugConfig.LogMapIconDiagnostics)
                    Log.Info($"InventoryWideMap.PositionIcon compass tint (isActive={isActive}) -> {icon.name}");

                LocalMapMaskTint.RefreshObject(icon.gameObject, plugin.ColorConfig.EffectiveColor);
            }
            catch (Exception ex)
            {
                Log.Warn($"MapMaskHarmonyPatcher: PositionIcon tint failed: {ex.Message}");
            }
        }
    }
}
