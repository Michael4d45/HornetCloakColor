using HornetCloakColor.Interop;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Host callbacks exposed by the core plugin to the optional <c>HornetCloakColor.SSMP.Client</c> assembly.
    /// </summary>
    public interface ICloakRuntimeHost
    {
        CloakNetAppearance GetLocalCloakAppearance();
        bool IsLocalUsernameTintDisabled { get; }
        CloakColor GetLocalUsernameRgb();
        bool LogMapIconDiagnostics { get; }
        bool IsPluginLoaded(string pluginGuid);

        void ApplyRemoteCloak(GameObject playerObject, CloakNetAppearance appearance, bool scheduleReapply);
        void CancelAllRemoteCloakReapplies();
        void CancelRemoteCloakReapply(GameObject playerObject);
        void AttachRemoteMapMaskTint(GameObject iconObject, ushort playerId, CloakColor color);
        void SetRemoteMapColor(ushort playerId, CloakColor color);
        void RemoveRemoteMapColor(ushort playerId);
        void ClearRemoteMapColors();

        Component? FindUsernameTmpUnder(GameObject root);
        void SetUsernameTmpColor(Component tmp, Color color);

        Color? InvokeLocalUsernameInterop(in UsernameTintContext ctx);
        Color? InvokeRemoteUsernameInterop(in UsernameTintContext ctx);

        void LogInfo(string message);
        void LogWarn(string message);
    }

    /// <summary>
    /// Contract implemented by <c>HornetCloakColor.SSMP.Client.dll</c> and dynamically loaded
    /// only when SSMP is installed.
    /// </summary>
    public interface ISsmpIntegration
    {
        void Initialize(ICloakRuntimeHost host);
        void SyncLocalCosmetics(CloakNetAppearance cloak, bool usernameEnabled, CloakColor usernameColor);
        void RefreshLocalUsernameVisual();
        CloakColor? GetRemoteUsernameTintOrNull(ushort playerId);
    }
}
