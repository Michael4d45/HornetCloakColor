using System;
using System.Reflection;
using HarmonyLib;
using HornetCloakColor.Client;
using HornetCloakColor.Interop;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using SSMP.Api.Client;
using SSMP.Game;
using UnityEngine;

namespace HornetCloakColor.SSMP.Client
{
    /// <summary>
    /// Hooks SSMP's internal <c>PlayerManager.ChangeNameColor</c> so custom username colors layer cleanly
    /// over SSMP's vanilla team / white colors while respecting server rules, third-party interop, and
    /// coexistence with mods like SSMP.Essentials (never overwriting names we did not tint).
    /// </summary>
    internal static class SsmpUsernamePatcher
    {
        private const string HarmonyId = "hornet.cloak.color.ssmp.usernametint";

        private static ICloakRuntimeHost? _host;
        private static ClientAddon? _addon;
        private static bool _applied;
        private static bool _tintedLocalUsername;

        internal static bool IsActive => _applied;

        internal static void Apply(ICloakRuntimeHost host, ClientAddon addon)
        {
            if (_applied) return;
            _host = host;
            _addon = addon;

            var ssmpAsm = typeof(IClientApi).Assembly;
            var playerManagerType = ssmpAsm.GetType("SSMP.Game.Client.PlayerManager", throwOnError: false);
            if (playerManagerType == null)
            {
                host.LogWarn("SsmpUsernamePatcher: SSMP.Game.Client.PlayerManager not found — username tint disabled.");
                return;
            }

            MethodInfo? method = null;
            foreach (var mi in AccessTools.GetDeclaredMethods(playerManagerType))
            {
                if (mi.Name != "ChangeNameColor") continue;
                var parms = mi.GetParameters();
                if (parms.Length != 2) continue;
                if (!typeof(Component).IsAssignableFrom(parms[0].ParameterType)) continue;
                if (parms[1].ParameterType != typeof(Team)) continue;
                method = mi;
                break;
            }

            if (method == null)
            {
                host.LogWarn("SsmpUsernamePatcher: PlayerManager.ChangeNameColor(Component, Team) not found — username tint disabled.");
                return;
            }

            try
            {
                var harmony = new Harmony(HarmonyId);
                harmony.Patch(
                    method,
                    postfix: new HarmonyMethod(AccessTools.Method(typeof(SsmpUsernamePatcher), nameof(ChangeNameColor_Postfix))));
                _applied = true;
            }
            catch (Exception ex)
            {
                host.LogWarn($"SsmpUsernamePatcher: failed to patch ChangeNameColor: {ex.Message}");
            }
        }

        /// <summary>
        /// Uses positional Harmony parameters (<c>__0</c>, <c>__1</c>) and <c>object</c> for TMPro so the
        /// postfix tolerates TMPro assembly differences and SSMP parameter renames.
        /// </summary>
        private static void ChangeNameColor_Postfix(object __0, Team __1)
        {
            try
            {
                if (_host == null || _addon == null) return;
                if (__0 is not Component comp || comp == null) return;

                var teamOrdinal = (int)__1;
                var hero = HeroController.SilentInstance;
                if (hero != null && comp.transform.IsChildOf(hero.transform))
                {
                    ApplyLocalUsername(_host, _addon, comp, teamOrdinal);
                    return;
                }

                if (_addon.TryResolveRemotePlayerId(comp.transform, out var playerId))
                    ApplyRemoteUsername(_host, _addon, comp, playerId, teamOrdinal);
            }
            catch (Exception ex)
            {
                _host?.LogWarn($"SsmpUsernamePatcher postfix: {ex.Message}");
            }
        }

        internal static void ResetLocalHeroUsernameOnDisconnect(ICloakRuntimeHost host)
        {
            if (!_tintedLocalUsername) return;
            _tintedLocalUsername = false;
            RestoreLocalTeamColor(host);
        }

        private static void RestoreLocalTeamColor(ICloakRuntimeHost host)
        {
            var hero = HeroController.SilentInstance;
            if (hero == null) return;

            var tmp = host.FindUsernameTmpUnder(hero.gameObject);
            if (tmp != null)
                host.SetUsernameTmpColor(tmp, ColorPresetCatalog.GetVanillaTeamColor(0).ToUnityColor());
        }

        internal enum UsernameRefreshAction : byte
        {
            LeaveUntouched = 0,
            RestoreVanilla,
            ApplyCustom,
        }

        internal static UsernameRefreshAction DecideRefreshAction(
            bool hasCustomTint,
            bool wasTintedByUs,
            int teamOrdinal,
            bool teamsEnabled,
            bool serverAllowsCustomOverTeam)
        {
            if (hasCustomTint && ShouldUseCustomUsernameTint(teamOrdinal, teamsEnabled, serverAllowsCustomOverTeam))
                return UsernameRefreshAction.ApplyCustom;

            return wasTintedByUs ? UsernameRefreshAction.RestoreVanilla : UsernameRefreshAction.LeaveUntouched;
        }

        internal static CloakColor GetVanillaRestoreColor(int teamOrdinal, bool teamsEnabled) =>
            ColorPresetCatalog.GetVanillaTeamColor(teamsEnabled ? teamOrdinal : 0);

        internal static void RefreshLocalHeroUsername(ICloakRuntimeHost host, ClientAddon addon)
        {
            if (!_applied) return;

            var teamOrdinal = addon.LocalPlayerTeamOrdinal;
            var action = DecideRefreshAction(
                hasCustomTint: !host.IsLocalUsernameTintDisabled,
                wasTintedByUs: _tintedLocalUsername,
                teamOrdinal,
                addon.TeamsEnabled,
                addon.ServerCustomUsernameOverridesTeam);

            // If we should not tint and we never tinted the local username, leave other mods (e.g. SSMP.Essentials) untouched.
            if (action == UsernameRefreshAction.LeaveUntouched)
                return;

            var hero = HeroController.SilentInstance;
            if (hero == null) return;

            var tmp = host.FindUsernameTmpUnder(hero.gameObject);
            if (tmp == null) return;

            if (action == UsernameRefreshAction.RestoreVanilla)
            {
                host.SetUsernameTmpColor(tmp, GetVanillaRestoreColor(teamOrdinal, addon.TeamsEnabled).ToUnityColor());
                _tintedLocalUsername = false;
                return;
            }

            ApplyLocalUsername(host, addon, tmp, teamOrdinal);
        }

        internal static void ApplyLocalUsername(
            ICloakRuntimeHost host,
            ClientAddon addon,
            Component tmp,
            int teamOrdinal)
        {
            if (host.IsLocalUsernameTintDisabled
                || !ShouldUseCustomUsernameTint(teamOrdinal, addon.TeamsEnabled, addon.ServerCustomUsernameOverridesTeam))
            {
                _tintedLocalUsername = false;
                return;
            }

            var proposed = host.GetLocalUsernameRgb().ToUnityColor();
            var ctx = new UsernameTintContext(
                true,
                0,
                teamOrdinal,
                addon.TeamsEnabled,
                addon.ServerCustomUsernameOverridesTeam,
                proposed);
            var interop = host.InvokeLocalUsernameInterop(ctx);
            host.SetUsernameTmpColor(tmp, interop ?? proposed);
            _tintedLocalUsername = true;
        }

        internal static void ApplyRemoteUsername(
            ICloakRuntimeHost host,
            ClientAddon addon,
            Component tmp,
            ushort playerId,
            int teamOrdinal)
        {
            var remote = addon.GetRemoteUsernameTintOrNull(playerId);
            if (remote == null
                || !ShouldUseCustomUsernameTint(teamOrdinal, addon.TeamsEnabled, addon.ServerCustomUsernameOverridesTeam))
            {
                addon.ClearRemoteUsernameTinted(playerId);
                return;
            }

            var proposed = remote.Value.ToUnityColor();
            var ctx = new UsernameTintContext(
                false,
                playerId,
                teamOrdinal,
                addon.TeamsEnabled,
                addon.ServerCustomUsernameOverridesTeam,
                proposed);
            var interop = host.InvokeRemoteUsernameInterop(ctx);
            host.SetUsernameTmpColor(tmp, interop ?? proposed);
            addon.MarkRemoteUsernameTinted(playerId);
        }

        internal static bool ShouldUseCustomUsernameTint(
            int teamOrdinal,
            bool teamsEnabled,
            bool serverAllowsCustomOverTeam) =>
            !teamsEnabled || teamOrdinal == 0 || serverAllowsCustomOverTeam;
    }
}
