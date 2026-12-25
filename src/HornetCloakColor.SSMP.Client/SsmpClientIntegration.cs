using HornetCloakColor.Client;
using HornetCloakColor.Shared;

namespace HornetCloakColor.SSMP.Client
{
    /// <summary>
    /// Entry point instantiated by <c>SsmpLoader</c> only when SSMP is loaded in BepInEx.
    /// Intentionally has ZERO BepInEx references so BepInEx skips scanning this assembly in solo play.
    /// </summary>
    public sealed class SsmpClientIntegration : ISsmpIntegration
    {
        private const string SsmpEssentialsGuid = "io.github.bobbythecatfish.ssmp.essentials";

        private ICloakRuntimeHost? _host;
        private ClientAddon? _clientAddon;

        public void Initialize(ICloakRuntimeHost host)
        {
            _host = host;
            _clientAddon = new ClientAddon(host);
            var serverAddon = new Server.ServerAddon();

            global::SSMP.Api.Client.ClientAddon.RegisterAddon(_clientAddon);
            global::SSMP.Api.Server.ServerAddon.RegisterAddon(serverAddon);

            // Optional cosmetic hooks catch errors internally so networking stays fully wired even if a hook fails.
            SsmpMapIconPatcher.Apply(host, _clientAddon);
            SsmpUsernamePatcher.Apply(host, _clientAddon);

            host.LogInfo("SSMP detected — multiplayer cloak + username sync enabled.");
            if (!host.IsLocalUsernameTintDisabled && host.IsPluginLoaded(SsmpEssentialsGuid))
            {
                host.LogInfo(
                    "SSMP.Essentials is also loaded: if both mods have username colors enabled, " +
                    "set Username Color Preset to Disabled here (or disable ColoredUsernames in SSMP.Essentials) to avoid competing name tints.");
            }
        }

        public void SyncLocalCosmetics(CloakNetAppearance cloak, bool usernameEnabled, CloakColor usernameColor) =>
            _clientAddon?.SyncLocalCosmetics(cloak, usernameEnabled, usernameColor);

        public void RefreshLocalUsernameVisual()
        {
            if (_host != null && _clientAddon != null)
                SsmpUsernamePatcher.RefreshLocalHeroUsername(_host, _clientAddon);
        }

        public CloakColor? GetRemoteUsernameTintOrNull(ushort playerId) =>
            _clientAddon?.GetRemoteUsernameTintOrNull(playerId);
    }
}
