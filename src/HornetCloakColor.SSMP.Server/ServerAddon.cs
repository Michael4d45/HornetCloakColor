using System.Collections.Concurrent;
using System.Reflection;
using SSMP.Api.Server;

namespace HornetCloakColor.SSMP.Server
{
    /// <summary>
    /// Pure standalone SSMP server addon. Compile-time isolated from UnityEngine, BepInEx, and
    /// Silksong GameLibs so it drops directly into headless <c>SSMPServer</c> alongside
    /// <c>HornetCloakColor.Protocol.dll</c>.
    /// </summary>
    public class ServerAddon : global::SSMP.Api.Server.ServerAddon
    {
        private static readonly string AddonVersion = ResolveAddonVersion(typeof(ServerAddon).Assembly);

        protected override string Name => "HornetCloakColor";
        protected override string Version => AddonVersion;
        public override uint ApiVersion => 1;
        public override bool NeedsNetwork => true;

        private readonly PlayerCosmeticsStore _store = new();
        private readonly ConcurrentDictionary<ushort, byte> _sceneCatchUpSent = new();
        private readonly bool _customUsernameColorsOverrideTeamColors =
            ServerUsernameRulesStore.LoadCustomUsernameColorsOverrideTeamColors();

        private IServerApi _api = null!;
        private ServerCosmeticsSender _sender = null!;

        public override void Initialize(IServerApi serverApi)
        {
            _api = serverApi;
            _sender = new ServerCosmeticsSender(serverApi.NetServer.GetNetworkSender<PacketId>(this), Logger);

            var receiver = serverApi.NetServer.GetNetworkReceiver<PacketId>(
                this,
                id => PacketFactories.InstantiateForServer(id, Logger));
            receiver.RegisterPacketHandler<PlayerCosmeticsDeltaPacket>(PacketId.CosmeticsDelta, OnCosmeticsDelta);

            serverApi.ServerManager.PlayerConnectEvent += OnPlayerConnect;
            serverApi.ServerManager.PlayerEnterSceneEvent += OnPlayerEnterSceneFirstCatchUp;
            serverApi.ServerManager.PlayerDisconnectEvent += OnPlayerDisconnect;
            serverApi.ServerManager.ServerShutdownEvent += OnServerShutdown;

            Logger.Info(
                _customUsernameColorsOverrideTeamColors
                    ? "HornetCloakColor v2: Server addon initialized (custom username colors override team colors)."
                    : "HornetCloakColor v2: Server addon initialized (team colors take precedence when teams are enabled).");
        }

        private void OnPlayerConnect(IServerPlayer player) =>
            PushJoinStateTo(player, "PlayerConnect");

        private void OnPlayerEnterSceneFirstCatchUp(IServerPlayer player)
        {
            if (!_sceneCatchUpSent.TryAdd(player.Id, 0))
                return;

            PushJoinStateTo(player, "first scene catch-up");
        }

        private void PushJoinStateTo(IServerPlayer player, string reason)
        {
            _sender.SendRulesTo(player.Id, _customUsernameColorsOverrideTeamColors);
            var snapshot = _store.BuildSnapshotExcluding(player.Id);
            _sender.SendSnapshotTo(player.Id, snapshot);

            Logger.Info($"HornetCloakColor v2: join snapshot ({reason}) -> player {player.Id} ({snapshot.Entries.Count} entries).");
        }

        private void OnPlayerDisconnect(IServerPlayer player)
        {
            _store.RemovePlayer(player.Id);
            _sceneCatchUpSent.TryRemove(player.Id, out _);
        }

        private void OnServerShutdown()
        {
            _store.Clear();
            _sceneCatchUpSent.Clear();
        }

        private void OnCosmeticsDelta(ushort senderId, PlayerCosmeticsDeltaPacket data)
        {
            if (data == null || !data.IsValidVersion)
                return;

            // Atomically validate connected membership, drop stale client sequences, and assign authoritative server revision.
            if (!_store.TryApplyDelta(
                    senderId,
                    data,
                    out var authoritative,
                    id => _api.ServerManager.TryGetPlayer(id, out _)))
            {
                return;
            }

            _sender.BroadcastDeltaToOthers(senderId, authoritative, _api.ServerManager.Players);
        }

        internal static string ResolveAddonVersion(Assembly asm)
        {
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
