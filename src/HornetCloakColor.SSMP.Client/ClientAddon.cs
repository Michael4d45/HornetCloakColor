using System;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using HornetCloakColor.Client;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using HornetCloakColor.SSMP.Server;
using SSMP.Api.Client;
using SSMP.Api.Client.Networking;
using UnityEngine;

namespace HornetCloakColor.SSMP.Client
{
    /// <summary>
    /// SSMP client-side addon (v2 unified protocol).
    /// Handles join snapshots, revision-ordered delta updates, server rules handshake, and remote visuals.
    /// </summary>
    internal sealed class ClientAddon : global::SSMP.Api.Client.ClientAddon
    {
        private static readonly string AddonVersion = ResolveAddonVersion();

        protected override string Name => "HornetCloakColor";
        protected override string Version => AddonVersion;
        public override uint ApiVersion => 1;
        public override bool NeedsNetwork => true;

        private readonly ICloakRuntimeHost _host;
        private readonly Dictionary<ushort, RemotePlayerAppearance> _players = new();

        private IClientApi? _api;
        private ClientCosmeticsSender? _sender;

        private CloakNetAppearance _localCloak = CloakNetAppearance.Default;
        private bool _localUsernameEnabled;
        private CloakColor _localUsernameColor = CloakColor.Default;

        private bool _serverCustomUsernameOverridesTeam;
        private bool _pushedAfterServerReady;

        internal bool TeamsEnabled => _api?.ClientManager.ServerSettings.TeamsEnabled ?? false;
        internal bool ServerCustomUsernameOverridesTeam => _serverCustomUsernameOverridesTeam;
        internal int LocalPlayerTeamOrdinal => _api != null ? (int)_api.ClientManager.PlayerManager.LocalPlayerTeam : 0;

        internal ClientAddon(ICloakRuntimeHost host)
        {
            _host = host ?? throw new ArgumentNullException(nameof(host));
            SyncLocalFromHost();
        }

        public override void Initialize(IClientApi clientApi)
        {
            _api = clientApi;
            _sender = new ClientCosmeticsSender(
                clientApi,
                clientApi.NetClient.GetNetworkSender<PacketId>(this),
                _host);

            var receiver = clientApi.NetClient.GetNetworkReceiver<PacketId>(
                this,
                id => PacketFactories.InstantiateForClient(id, Logger));
            RegisterPacketHandlers(receiver);

            clientApi.ClientManager.ConnectEvent += OnConnected;
            clientApi.ClientManager.DisconnectEvent += OnDisconnected;
            clientApi.ClientManager.PlayerConnectEvent += player => MarkPlayerConnected(player.Id);
            clientApi.ClientManager.PlayerEnterSceneEvent += OnPlayerEnterScene;
            clientApi.ClientManager.PlayerLeaveSceneEvent += OnPlayerLeaveScene;
            clientApi.ClientManager.PlayerDisconnectEvent += OnPlayerDisconnect;
            clientApi.ClientManager.ServerSettings.ChangeEvent += OnServerSettingsChanged;

            _host.LogInfo("SSMP client addon initialized.");
        }

        internal void SyncLocalCosmetics(CloakNetAppearance cloak, bool usernameEnabled, CloakColor usernameColor)
        {
            _localCloak = cloak;
            _localUsernameEnabled = usernameEnabled;
            _localUsernameColor = usernameEnabled ? usernameColor : CloakColor.Default;
            _sender?.TrySendFullLocalState(_localCloak, _localUsernameEnabled, _localUsernameColor);
        }

        private RemotePlayerAppearance GetOrCreate(ushort id)
        {
            if (!_players.TryGetValue(id, out var state))
                _players.Add(id, state = new RemotePlayerAppearance());
            return state;
        }

        internal CloakColor GetRemoteMapColorOrDefault(ushort playerId) =>
            _players.TryGetValue(playerId, out var player) && player.Cloak is { } cloak
                ? cloak.Color : CloakColor.Default;

        internal CloakColor? GetRemoteUsernameTintOrNull(ushort playerId) =>
            _players.TryGetValue(playerId, out var player) ? player.Username : null;

        internal bool TryResolveRemotePlayerId(Transform transform, out ushort playerId)
        {
            playerId = 0;
            if (transform == null) return false;

            // SSMP.PlayerManager.SpawnPlayer calls AddNameToPlayer *before* assigning
            // ClientPlayerData.PlayerContainer, so match by ancestor name first.
            const string prefix = SsmpSceneNames.PlayerContainerPrefix;
            for (var p = transform; p != null; p = p.parent)
            {
                var name = p.name;
                if (!name.StartsWith(prefix, StringComparison.Ordinal))
                    continue;
                return ushort.TryParse(
                    name.Substring(prefix.Length),
                    NumberStyles.Integer,
                    CultureInfo.InvariantCulture,
                    out playerId);
            }

            if (_api == null) return false;
            foreach (var player in _api.ClientManager.Players)
            {
                if (player.PlayerContainer != null && transform.IsChildOf(player.PlayerContainer.transform))
                {
                    playerId = player.Id;
                    return true;
                }
            }

            return false;
        }

        internal void MarkRemoteUsernameTinted(ushort playerId) => GetOrCreate(playerId).UsernameTinted = true;

        internal void ClearRemoteUsernameTinted(ushort playerId)
        {
            if (_players.TryGetValue(playerId, out var state))
                state.UsernameTinted = false;
        }

        private void OnConnected()
        {
            _pushedAfterServerReady = false;
            _sender?.ResetSequence();
            SyncLocalFromHost();
            _sender?.TrySendFullLocalState(_localCloak, _localUsernameEnabled, _localUsernameColor);
        }

        internal void OnDisconnected()
        {
            _host.CancelAllRemoteCloakReapplies();
            _players.Clear();
            _host.ClearRemoteMapColors();
            _serverCustomUsernameOverridesTeam = false;
            _pushedAfterServerReady = false;

            SsmpUsernamePatcher.ResetLocalHeroUsernameOnDisconnect(_host);
        }

        private void OnServerSettingsChanged(string _) => RefreshAllUsernameVisuals();

        private void OnPlayerEnterScene(IClientPlayer player)
        {
            var isLocal = IsLocalHeroPlayer(player);

            if (HasLiveSceneBody(player))
            {
                if (_players.TryGetValue(player.Id, out var state) && state.Cloak is { } appearance)
                {
                    _host.ApplyRemoteCloak(
                        player.PlayerObject!,
                        appearance,
                        scheduleReapply: !isLocal);
                }
                else if (!isLocal)
                {
                    // SSMP recycles pooled PlayerContainer/PlayerObject bodies across players; reset to Default
                    // so a player with no cached cosmetics never inherits the previous occupant's cloak.
                    _host.CancelRemoteCloakReapply(player.PlayerObject!);
                    _host.ApplyRemoteCloak(player.PlayerObject!, CloakNetAppearance.Default, scheduleReapply: false);
                }
            }

            if (!isLocal)
                RefreshRemoteUsernameVisual(player.Id);
        }

        private void OnPlayerLeaveScene(IClientPlayer player)
        {
            if (player == null) return;
            if (player.PlayerObject != null && !IsLocalHeroPlayer(player))
                _host.CancelRemoteCloakReapply(player.PlayerObject);
        }

        private void OnPlayerDisconnect(IClientPlayer player)
        {
            if (player == null) return;
            if (player.PlayerObject != null && !IsLocalHeroPlayer(player))
                _host.CancelRemoteCloakReapply(player.PlayerObject);

            ForgetPlayer(player.Id);
        }

        internal void MarkPlayerConnected(ushort id) => GetOrCreate(id).Connect();

        internal void ForgetPlayer(ushort id)
        {
            GetOrCreate(id).Disconnect();
            _host.RemoveRemoteMapColor(id);
        }

        internal void RegisterPacketHandlers(IClientAddonNetworkReceiver<PacketId> receiver)
        {
            // The factory reads a collection, then SSMP dispatches its entries individually.
            receiver.RegisterPacketHandler<PlayerCosmeticsDeltaPacket>(
                PacketId.CosmeticsDelta,
                ApplyIncomingDelta);
            receiver.RegisterPacketHandler<CosmeticsSnapshotPacket>(
                PacketId.CosmeticsSnapshot,
                OnCosmeticsSnapshot);
            receiver.RegisterPacketHandler<ServerUsernameColorRulesPacket>(
                PacketId.ServerUsernameColorRules,
                OnServerUsernameColorRules);
        }

        private void OnCosmeticsSnapshot(CosmeticsSnapshotPacket snapshot)
        {
            if (snapshot == null || !snapshot.IsValidVersion || snapshot.Entries == null) return;
            for (var i = 0; i < snapshot.Entries.Count; i++)
                ApplyIncomingDelta(snapshot.Entries[i], snapshot: true);
        }

        internal void ApplyIncomingDelta(PlayerCosmeticsDeltaPacket delta) =>
            ApplyIncomingDelta(delta, snapshot: false);

        private void ApplyIncomingDelta(PlayerCosmeticsDeltaPacket delta, bool snapshot)
        {
            if (delta == null || !delta.IsValidVersion) return;

            var flags = delta.Flags & CosmeticsFlags.AllKnown;
            if (flags == CosmeticsFlags.None || !GetOrCreate(delta.PlayerId).TryApply(delta, snapshot)) return;

            if ((flags & CosmeticsFlags.HasCloak) != 0)
            {
                _host.SetRemoteMapColor(delta.PlayerId, delta.Cloak.Color);

                var player = _api?.ClientManager.GetPlayer(delta.PlayerId);
                if (HasLiveSceneBody(player) && !IsLocalHeroPlayer(player!))
                    _host.ApplyRemoteCloak(player!.PlayerObject!, delta.Cloak, scheduleReapply: true);
            }

            if ((flags & CosmeticsFlags.HasUsername) != 0)
                RefreshRemoteUsernameVisual(delta.PlayerId);
        }

        private void OnServerUsernameColorRules(ServerUsernameColorRulesPacket data)
        {
            if (data == null || !data.IsValidVersion) return;

            _serverCustomUsernameOverridesTeam = data.CustomUsernameColorsOverrideTeamColors;
            RefreshAllUsernameVisuals();

            // Deterministic server-ready signal: once the server addon greets us, guarantee our stored
            // local cosmetics were received even if the immediate OnConnected send raced addon registration.
            if (!_pushedAfterServerReady)
            {
                _pushedAfterServerReady = true;
                SyncLocalFromHost();
                _sender?.TrySendFullLocalState(_localCloak, _localUsernameEnabled, _localUsernameColor);
            }
        }

        internal void RefreshAllUsernameVisuals()
        {
            SsmpUsernamePatcher.RefreshLocalHeroUsername(_host, this);

            if (_api == null) return;
            foreach (var player in _api.ClientManager.Players)
            {
                if (!IsLocalHeroPlayer(player))
                    RefreshRemoteUsernameVisual(player.Id);
            }
        }

        internal void RefreshRemoteUsernameVisual(ushort playerId)
        {
            if (!_players.TryGetValue(playerId, out var state)) return;
            var hasTint = state.Username.HasValue;

            // Quick exit when we have no tint and never tinted this player.
            if (!hasTint && !state.UsernameTinted) return;

            if (_api == null) return;
            if (!_api.ClientManager.TryGetPlayer(playerId, out var player) || player == null) return;

            var container = player.PlayerContainer;
            if (container == null) return;

            var teamOrdinal = (int)player.Team;
            var action = SsmpUsernamePatcher.DecideRefreshAction(
                hasCustomTint: hasTint,
                wasTintedByUs: state.UsernameTinted,
                teamOrdinal,
                TeamsEnabled,
                ServerCustomUsernameOverridesTeam);

            // Do not overwrite another mod's username color (e.g. SSMP.Essentials) if we should not tint
            // right now and never tinted this player.
            if (action == SsmpUsernamePatcher.UsernameRefreshAction.LeaveUntouched) return;

            var tmp = _host.FindUsernameTmpUnder(container);
            if (tmp == null) return;

            if (action == SsmpUsernamePatcher.UsernameRefreshAction.RestoreVanilla)
            {
                _host.SetUsernameTmpColor(tmp, SsmpUsernamePatcher.GetVanillaRestoreColor(teamOrdinal, TeamsEnabled).ToUnityColor());
                state.UsernameTinted = false;
                return;
            }

            SsmpUsernamePatcher.ApplyRemoteUsername(_host, this, tmp, playerId, teamOrdinal);
        }

        private void SyncLocalFromHost()
        {
            _localCloak = _host.GetLocalCloakAppearance();
            _localUsernameEnabled = !_host.IsLocalUsernameTintDisabled;
            _localUsernameColor = _localUsernameEnabled ? _host.GetLocalUsernameRgb() : CloakColor.Default;
        }

        private static bool HasLiveSceneBody(IClientPlayer? player) =>
            player != null
            && player.IsInLocalScene
            && player.PlayerContainer != null
            && player.PlayerObject != null;

        private static bool IsLocalHeroPlayer(IClientPlayer player)
        {
            var hero = HeroController.SilentInstance;
            return hero != null
                   && player.PlayerObject != null
                   && ReferenceEquals(player.PlayerObject, hero.gameObject);
        }

        private static string ResolveAddonVersion()
        {
            var asm = typeof(ClientAddon).Assembly;
            var info = asm.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion;
            if (!string.IsNullOrWhiteSpace(info))
            {
                var plus = info.IndexOf('+');
                return plus > 0 ? info.Substring(0, plus) : info;
            }

            var v = asm.GetName().Version;
            return v != null ? $"{v.Major}.{v.Minor}.{v.Build}" : "0.0.0";
        }
    }
}
