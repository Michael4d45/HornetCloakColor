using System.Collections;
using BepInEx;
using BepInEx.Bootstrap;
using BepInEx.Logging;
using HornetCloakColor.Client;
using HornetCloakColor.Interop;
using HornetCloakColor.Shared;
using Silksong.ModMenu;
using UnityEngine;

namespace HornetCloakColor
{
    /// <summary>
    /// BepInEx entry point. Applies the local cloak color to Hornet and, if SSMP is
    /// installed, loads <c>HornetCloakColor.SSMP.Client.dll</c> for multiplayer sync.
    /// SSMP is a <b>soft</b> dependency — without it the mod works solo with zero errors.
    /// </summary>
    [BepInAutoPlugin(id: "hornet.cloak.color")]
    [BepInDependency(ModMenuPlugin.Id)]
    [BepInDependency(SsmpLoader.SsmpGuid, BepInDependency.DependencyFlags.SoftDependency)]
    public partial class HornetCloakColorPlugin : BaseUnityPlugin, ICloakRuntimeHost
    {
        internal static HornetCloakColorPlugin? Instance { get; private set; }
        internal static ManualLogSource? LogSource { get; private set; }
        internal CloakColorConfig ColorConfig { get; private set; } = null!;
        internal UsernameColorConfig UsernameColorConfig { get; private set; } = null!;
        internal ISsmpIntegration? Ssmp { get; private set; }

        private void Awake()
        {
            Instance = this;
            LogSource = Logger;

            // Bind [Debug] to a separate cfg file because Silksong.ModMenu renders all entries on plugin.Config.
            var debugConfigPath = System.IO.Path.Combine(Paths.ConfigPath, "hornet.cloak.color.debug.cfg");
            CloakDebugConfig.Bind(new BepInEx.Configuration.ConfigFile(debugConfigPath, saveOnInit: true));
            MaskResolver.InitializeIndex();
            CloakSpritesheetOverlay.EnsureCreated();

            var sweepDelays = CloakDebugConfig.MissingMaskDumpAllowlistSweepDelaysSec;
            if (sweepDelays != null && sweepDelays.Length > 0)
                StartCoroutine(AllowlistMissingMaskSweepRoutine(sweepDelays));

            CloakSceneScanner.EnsureCreated();

            ColorConfig = new CloakColorConfig(Config);
            UsernameColorConfig = new UsernameColorConfig(Config);
            ApplyLocalAppearance(null, ColorConfig.EffectiveColor);

            MapMaskHarmonyPatcher.Apply();
            CloakTk2dHarmonyPatcher.Apply();

            // Soft-load SSMP integration only when SSMP is actually installed.
            // Because SSMP is a SoftDependency, BepInEx guarantees SSMP has loaded before Awake() if present.
            Ssmp = SsmpLoader.TryLoad(this);

            ColorConfig.ColorChanged += OnConfigColorChanged;
            UsernameColorConfig.UsernameTintChanged += OnUsernameTintConfigChanged;

            HeroController.OnHeroInstanceSet += OnHeroInstanceSet;

            Log.Info($"{Name} v{Version} loaded.");
        }

        private IEnumerator AllowlistMissingMaskSweepRoutine(float[] delaysSec)
        {
            foreach (var sec in delaysSec)
            {
                if (sec > 0f)
                    yield return new WaitForSecondsRealtime(sec);

                MaskAuthoring.SweepAllowlistedLoadedTexturesForMissingMaskDumps();
            }
        }

        private void ApplyLocalAppearance(HeroController? hero, CloakColor color) =>
            CloakColorApplier.ApplyLocal(hero, new CloakAppearance(color, ColorConfig.TextureSaturationBoost.Value));

        private void OnHeroInstanceSet(HeroController hero)
        {
            ApplyLocalAppearance(hero, ColorConfig.EffectiveColor);
            PushLocalCosmeticsToSsmp();
        }

        private void OnConfigColorChanged(CloakColor color)
        {
            if (CloakDebugConfig.DebugLogging)
                Log.Info($"Cloak color changed to {color}");

            ApplyAndSyncLocalCloak(color);
        }

        internal void RefreshFromInterop() => ApplyAndSyncLocalCloak(ColorConfig.EffectiveColor);

        private void ApplyAndSyncLocalCloak(CloakColor color)
        {
            ApplyLocalAppearance(HeroController.SilentInstance, color);
            LocalMapMaskTint.Refresh(global::GameManager.instance?.gameMap, color);
            MapMaskTint.BroadcastLocalColor(color);

            PushLocalCosmeticsToSsmp();
        }

        private void OnUsernameTintConfigChanged() => PushLocalCosmeticsToSsmp();

        private void PushLocalCosmeticsToSsmp()
        {
            if (Ssmp == null) return;

            var usernameEnabled = !UsernameColorConfig.IsDisabled;
            var usernameRgb = usernameEnabled ? UsernameColorConfig.ResolveRgb(ColorConfig) : CloakColor.Default;
            Ssmp.SyncLocalCosmetics(GetLocalCloakAppearance(), usernameEnabled, usernameRgb);
            Ssmp.RefreshLocalUsernameVisual();
        }

        // --- ICloakRuntimeHost implementation ---

        public CloakNetAppearance GetLocalCloakAppearance() =>
            new(
                ColorConfig.EffectiveColor,
                CloakNetAppearance.CentiFromMultiplier(ColorConfig.TextureSaturationBoost.Value));

        public bool IsLocalUsernameTintDisabled => UsernameColorConfig.IsDisabled;

        public CloakColor GetLocalUsernameRgb() => UsernameColorConfig.ResolveRgb(ColorConfig);

        public bool LogMapIconDiagnostics => CloakDebugConfig.LogMapIconDiagnostics;

        public bool IsPluginLoaded(string pluginGuid) => Chainloader.PluginInfos.ContainsKey(pluginGuid);

        public void ApplyRemoteCloak(GameObject playerObject, CloakNetAppearance appearance, bool scheduleReapply)
        {
            if (playerObject == null) return;

            CloakColorApplier.ApplyRemote(playerObject, appearance);
            if (scheduleReapply)
                MpRemoteCloakReapply.Schedule(playerObject, appearance);
        }

        public void CancelAllRemoteCloakReapplies() => MpRemoteCloakReapply.CancelAll();

        public void CancelRemoteCloakReapply(GameObject playerObject) =>
            MpRemoteCloakReapply.Cancel(playerObject);

        public void AttachRemoteMapMaskTint(GameObject iconObject, ushort playerId, CloakColor color)
        {
            if (iconObject == null) return;
            var tint = iconObject.GetComponent<MapMaskTint>() ?? iconObject.AddComponent<MapMaskTint>();
            tint.InitRemote(playerId, color);
        }

        public void SetRemoteMapColor(ushort playerId, CloakColor color) =>
            PlayerMapMaskTintRegistry.SetColor(playerId, color);

        public void RemoveRemoteMapColor(ushort playerId) =>
            PlayerMapMaskTintRegistry.RemovePlayer(playerId);

        public void ClearRemoteMapColors() =>
            PlayerMapMaskTintRegistry.Clear();

        public Component? FindUsernameTmpUnder(GameObject root) =>
            UsernameTmpCompat.FindUnderHero(root);

        public void SetUsernameTmpColor(Component tmp, Color color) =>
            UsernameTmpCompat.SetColor(tmp, color);

        public Color? InvokeLocalUsernameInterop(in UsernameTintContext ctx) =>
            HornetCloakColorInterop.InvokeLocalUsernameInterop(ctx);

        public Color? InvokeRemoteUsernameInterop(in UsernameTintContext ctx) =>
            HornetCloakColorInterop.InvokeRemoteUsernameInterop(ctx);

        public void LogInfo(string message) => Log.Info(message);

        public void LogWarn(string message) => Log.Warn(message);
    }
}
