using System;
using System.Reflection;
using HarmonyLib;
using HornetCloakColor.Client;
using SSMP.Api.Client;
using UnityEngine;

namespace HornetCloakColor.SSMP.Client
{
    /// <summary>
    /// Hooks SSMP's internal <c>MapManager.CreatePlayerIcon</c> so remote players' map icons receive
    /// their synced cloak color. Lives exclusively in <c>HornetCloakColor.SSMP.Client</c>.
    /// </summary>
    internal static class SsmpMapIconPatcher
    {
        private const string HarmonyId = "hornet.cloak.color.ssmp.mapmask";

        private static ICloakRuntimeHost? _host;
        private static ClientAddon? _addon;
        private static FieldInfo? _mapEntriesField;
        private static MethodInfo? _dictTryGetValue;
        private static PropertyInfo? _entryGameObjectProp;
        private static bool _applied;

        internal static void Apply(ICloakRuntimeHost host, ClientAddon addon)
        {
            if (_applied) return;
            _host = host;
            _addon = addon;

            try
            {
                var ssmpAsm = typeof(IClientApi).Assembly;
                var mapManagerType = ssmpAsm.GetType("SSMP.Game.Client.MapManager", throwOnError: false);
                if (mapManagerType == null)
                {
                    host.LogWarn("SsmpMapIconPatcher: SSMP.Game.Client.MapManager not found — remote map tint disabled.");
                    return;
                }

                var createIcon = AccessTools.Method(
                    mapManagerType,
                    "CreatePlayerIcon",
                    new[] { typeof(ushort), typeof(global::SSMP.Math.Vector2) });
                if (createIcon == null)
                {
                    host.LogWarn("SsmpMapIconPatcher: MapManager.CreatePlayerIcon not found — remote map tint disabled.");
                    return;
                }

                _mapEntriesField = mapManagerType.GetField("_mapEntries", BindingFlags.Instance | BindingFlags.NonPublic);
                if (_mapEntriesField != null)
                {
                    var dictType = _mapEntriesField.FieldType;
                    _dictTryGetValue = dictType.GetMethod("TryGetValue");
                    var args = dictType.IsGenericType ? dictType.GetGenericArguments() : Array.Empty<Type>();
                    if (args.Length == 2)
                        _entryGameObjectProp = args[1].GetProperty("GameObject", BindingFlags.Public | BindingFlags.Instance);
                }

                if (_mapEntriesField == null || _dictTryGetValue == null || _entryGameObjectProp == null)
                {
                    _mapEntriesField = null;
                    _dictTryGetValue = null;
                    _entryGameObjectProp = null;
                    host.LogWarn("SsmpMapIconPatcher: expected MapManager._mapEntries/GameObject members not found — remote map tint disabled.");
                    return;
                }

                var harmony = new Harmony(HarmonyId);
                harmony.Patch(
                    createIcon,
                    postfix: new HarmonyMethod(AccessTools.Method(typeof(SsmpMapIconPatcher), nameof(CreatePlayerIcon_Postfix))));
                _applied = true;
                host.LogInfo("Hooked SSMP MapManager.CreatePlayerIcon.");
            }
            catch (Exception ex)
            {
                host.LogWarn($"SsmpMapIconPatcher: failed to patch CreatePlayerIcon: {ex.Message}");
            }
        }

        private static void CreatePlayerIcon_Postfix(ushort id, object __instance)
        {
            var host = _host;
            var addon = _addon;
            if (host == null || addon == null) return;

            var go = TryGetMapIconGameObject(__instance, id, host);
            if (go == null)
            {
                if (host.LogMapIconDiagnostics)
                    host.LogWarn($"[MapIcon] CreatePlayerIcon postfix: no GameObject for player {id}.");
                return;
            }

            var color = addon.GetRemoteMapColorOrDefault(id);
            if (host.LogMapIconDiagnostics)
                host.LogInfo($"[MapIcon] CreatePlayerIcon -> player {id} '{go.name}' color={color}");
            host.AttachRemoteMapMaskTint(go, id, color);
        }

        private static GameObject? TryGetMapIconGameObject(object mapManager, ushort id, ICloakRuntimeHost host)
        {
            try
            {
                var dict = _mapEntriesField?.GetValue(mapManager);
                if (dict == null || _dictTryGetValue == null || _entryGameObjectProp == null)
                    return null;

                var args = new object?[] { id, null };
                if (_dictTryGetValue.Invoke(dict, args) is not bool ok || !ok || args[1] == null)
                    return null;

                return _entryGameObjectProp.GetValue(args[1]!) as GameObject;
            }
            catch (Exception ex)
            {
                host.LogWarn($"SsmpMapIconPatcher: could not read map icon for player {id}: {ex.Message}");
                return null;
            }
        }
    }
}
