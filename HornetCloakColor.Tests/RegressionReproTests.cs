using System;
using System.Collections.Generic;
using System.Diagnostics.CodeAnalysis;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.Loader;
using System.Threading;
using System.Threading.Tasks;
using BepInEx;
using HornetCloakColor.Client;
using HornetCloakColor.Interop;
using HornetCloakColor.Shared;
using HornetCloakColor.SSMP.Client;
using HornetCloakColor.SSMP.Server;
using SSMP.Api.Client;
using SSMP.Api.Client.Networking;
using SSMP.Api.Command.Server;
using SSMP.Api.Eventing;
using SSMP.Api.Eventing.ServerEvents;
using SSMP.Api.Server;
using SSMP.Api.Server.Networking;
using SSMP.Game;
using SSMP.Game.Settings;
using SSMP.Internals;
using SSMP.Math;
using SSMP.Networking.Packet;
using Xunit;

namespace HornetCloakColor.Tests
{
    public class RegressionReproTests
    {
        [Fact]
        public void ServerBroadcast_SurvivesMidDisconnectExceptionAndDeliversToOtherPlayers()
        {
            var fakeSender = new FakeServerNetworkSender { ThrowOnPlayerId = 2 };
            var sender = new ServerCosmeticsSender(fakeSender);

            var players = new IServerPlayer[]
            {
                new FakeServerPlayer(1),
                new FakeServerPlayer(2),
                new FakeServerPlayer(3),
            };

            var delta = new PlayerCosmeticsDeltaPacket
            {
                Flags = CosmeticsFlags.HasCloak | CosmeticsFlags.HasUsername,
                Cloak = new CloakNetAppearance(new CloakColor(10, 200, 30), 110),
                HasCustomUsernameTint = true,
                UsernameColor = new CloakColor(255, 100, 50),
            };

            var ex = Record.Exception(() => sender.BroadcastDeltaToOthers(senderId: 1, delta, players));

            Assert.Null(ex);
            Assert.Contains((ushort)3, fakeSender.DeliveredDeltaRecipients);
            Assert.DoesNotContain((ushort)1, fakeSender.DeliveredDeltaRecipients);
        }

        [Fact]
        public async Task PlayerCosmeticsStore_IsThreadSafeUnderConcurrentUpdatesAndSnapshots()
        {
            var store = new PlayerCosmeticsStore();
            using var cts = new CancellationTokenSource(TimeSpan.FromMilliseconds(350));
            Exception? failure = null;

            var writer = Task.Run(() =>
            {
                ushort id = 0;
                while (!cts.IsCancellationRequested)
                {
                    id = (ushort)((id + 1) % 32);
                    Assert.True(store.TryApplyDelta(id, new PlayerCosmeticsDeltaPacket
                    {
                        Flags = CosmeticsFlags.HasCloak | CosmeticsFlags.HasUsername,
                        Cloak = new CloakNetAppearance(new CloakColor((byte)id, 100, 200), 100),
                        HasCustomUsernameTint = (id & 1) == 0,
                        UsernameColor = new CloakColor(200, (byte)id, 50),
                    }, out _));
                    if (id % 5 == 0)
                        store.RemovePlayer(id);
                }
            });

            var reader = Task.Run(() =>
            {
                try
                {
                    while (!cts.IsCancellationRequested)
                    {
                        var snap = store.BuildSnapshotExcluding(0);
                        _ = snap.Entries.Count;
                    }
                }
                catch (Exception ex)
                {
                    failure = ex;
                    cts.Cancel();
                }
            });

            await Task.WhenAll(writer, reader);
            Assert.Null(failure);
        }

        [Fact]
        public void ServerAddon_SendsBulkSnapshotOnJoinAndClearsStateOnServerShutdown()
        {
            var api = new FakeServerApi();
            var addon = new HornetCloakColor.SSMP.Server.ServerAddon();
            addon.Initialize(api);

            var p1 = new FakeServerPlayer(1);
            var p2 = new FakeServerPlayer(2);
            api.ServerManagerImpl.AddPlayer(p1);
            api.ServerManagerImpl.AddPlayer(p2);

            api.NetServerImpl.SimulateReceive(
                PacketId.CosmeticsDelta,
                senderId: 1,
                new PlayerCosmeticsDeltaPacket
                {
                    Flags = CosmeticsFlags.HasCloak | CosmeticsFlags.HasUsername,
                    Cloak = new CloakNetAppearance(new CloakColor(10, 20, 30), 125),
                    HasCustomUsernameTint = true,
                    UsernameColor = new CloakColor(99, 88, 77),
                });

            // Joining player receives rules + a single bulk snapshot containing player 1
            var p3 = new FakeServerPlayer(3);
            api.ServerManagerImpl.AddPlayer(p3);
            api.ServerManagerImpl.FirePlayerConnect(p3);

            Assert.Single(api.NetServerImpl.Sender.DeliveredSnapshots, s => s.Recipient == 3 && s.Snapshot.Entries.Count == 1);

            // Host stops server, then starts a fresh session and Player 4 connects -> no stale snapshot
            api.ServerManagerImpl.FireShutdown();
            api.NetServerImpl.Sender.DeliveredSnapshots.Clear();

            var p4 = new FakeServerPlayer(4);
            api.ServerManagerImpl.AddPlayer(p4);
            api.ServerManagerImpl.FirePlayerConnect(p4);

            Assert.Empty(api.NetServerImpl.Sender.DeliveredSnapshots);
        }

        [Fact]
        public void StandaloneHeadlessSsmpServer_LoadsServerAddonWithZeroUnityOrBepInExDependencies()
        {
            var baseDir = AppContext.BaseDirectory;
            var ssmpDll = Path.Combine(baseDir, "SSMP.dll");
            var protocolDll = Path.Combine(baseDir, "HornetCloakColor.Protocol.dll");
            var serverDll = Path.Combine(baseDir, "HornetCloakColor.SSMP.Server.dll");
            Assert.True(File.Exists(ssmpDll), $"Missing {ssmpDll}");
            Assert.True(File.Exists(protocolDll), $"Missing {protocolDll}");
            Assert.True(File.Exists(serverDll), $"Missing {serverDll}");

            var alc = new HeadlessServerLoadContext(ssmpDll, protocolDll, serverDll);
            try
            {
                var ssmpAsm = alc.LoadFromAssemblyPath(ssmpDll);
                var serverAddonBase = ssmpAsm.GetType("SSMP.Api.Server.ServerAddon", throwOnError: true)!;
                var serverAsm = alc.LoadFromAssemblyPath(serverDll);

                // Every type in HornetCloakColor.SSMP.Server must load cleanly without ReflectionTypeLoadException!
                var allTypes = serverAsm.GetTypes();
                var serverAddonType = allTypes.FirstOrDefault(t =>
                    t.IsClass && !t.IsAbstract && t.IsSubclassOf(serverAddonBase));

                Assert.NotNull(serverAddonType);

                var instance = Activator.CreateInstance(serverAddonType!);
                Assert.NotNull(instance);

                var nameProp = serverAddonType!.GetProperty("Name", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
                var versionProp = serverAddonType.GetProperty("Version", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
                Assert.Equal("HornetCloakColor", nameProp?.GetValue(instance));
                Assert.False(string.IsNullOrWhiteSpace(versionProp?.GetValue(instance) as string));
            }
            finally
            {
                alc.Unload();
            }
        }

        [Fact]
        public void SatelliteAssemblies_ContainNoBaseUnityPlugin_AndClientHasNoBepInExReference()
        {
            var assemblies = new[]
            {
                typeof(CloakColor).Assembly,
                typeof(HornetCloakColor.SSMP.Server.ServerAddon).Assembly,
                typeof(SsmpClientIntegration).Assembly,
            };

            foreach (var asm in assemblies)
            {
                var plugins = asm.GetTypes()
                    .Where(t => typeof(BaseUnityPlugin).IsAssignableFrom(t)
                                || t.GetCustomAttributesData().Any(a => a.AttributeType.Name == "BepInPlugin"))
                    .ToArray();

                Assert.Empty(plugins);

                var refs = asm.GetReferencedAssemblies();
                Assert.DoesNotContain(refs, r => (r.Name ?? "").StartsWith("BepInEx", StringComparison.OrdinalIgnoreCase));
            }
        }

        [Fact]
        public void ClientSender_AlwaysSendsFullState_SurvivingSsmpLastWriteWinsOverwrite()
        {
            var fakeClientApi = new FakeClientApi(isConnected: true);
            var queue = new SsmpUpdateQueue();
            var host = new FakeRuntimeHost();

            var sender = new ClientCosmeticsSender(fakeClientApi, queue, host);
            var blue = new CloakNetAppearance(new CloakColor(64, 148, 230), 125);
            var goldName = new CloakColor(232, 190, 64);

            // Simulate two rapid same-tick updates (e.g. cloak change + username sync)
            sender.TrySendFullLocalState(blue, hasCustomUsernameTint: false, CloakColor.Default);
            sender.TrySendFullLocalState(blue, hasCustomUsernameTint: true, goldName);

            var queued = Assert.IsType<PlayerCosmeticsDeltaPacket>(queue.Pending(PacketId.CosmeticsDelta));
            Assert.Equal((uint)2, queued.Revision);
            Assert.Equal(CosmeticsFlags.AllKnown, queued.Flags);
            Assert.Equal(blue, queued.Cloak);
            Assert.True(queued.HasCustomUsernameTint);
            Assert.Equal(goldName, queued.UsernameColor);

            sender.ResetSequence();
            sender.TrySendFullLocalState(blue, hasCustomUsernameTint: true, goldName);
            var afterReset = Assert.IsType<PlayerCosmeticsDeltaPacket>(queue.Pending(PacketId.CosmeticsDelta));
            Assert.Equal((uint)1, afterReset.Revision);
        }

        [Fact]
        public void PlayerCosmeticsStore_RejectsStaleClientSequences_PreservesMonotonicRevisions_AndIncludesUsernameResetInSnapshots()
        {
            var store = new PlayerCosmeticsStore();
            var red = new CloakNetAppearance(new CloakColor(220, 40, 40), 100);
            var blue = new CloakNetAppearance(new CloakColor(40, 120, 240), 140);

            // Newer client seq 2 (blue, username disabled) arrives first
            Assert.True(store.TryApplyDelta(5, new PlayerCosmeticsDeltaPacket
            {
                Revision = 2,
                Flags = CosmeticsFlags.AllKnown,
                Cloak = blue,
                HasCustomUsernameTint = false,
            }, out var revA));

            // Delayed retransmitted client seq 1 (red, username enabled) arrives late -> MUST BE REJECTED
            Assert.False(store.TryApplyDelta(5, new PlayerCosmeticsDeltaPacket
            {
                Revision = 1,
                Flags = CosmeticsFlags.AllKnown,
                Cloak = red,
                HasCustomUsernameTint = true,
                UsernameColor = new CloakColor(255, 255, 0),
            }, out _));

            // Snapshot must retain blue AND explicitly include HasUsername=true with HasCustomUsernameTint=false
            var snap = store.BuildSnapshotExcluding(recipientId: 99);
            var entry = Assert.Single(snap.Entries);
            Assert.Equal(blue, entry.Cloak);
            Assert.Equal(CosmeticsFlags.AllKnown, entry.Flags);
            Assert.False(entry.HasCustomUsernameTint);

            // Reused player ID after disconnect must get a strictly higher store-wide server revision
            store.RemovePlayer(5);
            Assert.True(store.TryApplyDelta(5, new PlayerCosmeticsDeltaPacket
            {
                Revision = 1,
                Flags = CosmeticsFlags.AllKnown,
                Cloak = red,
            }, out var revB));
            Assert.True(revB.Revision > revA.Revision);
        }

        [Fact]
        public void ClientAddon_DropsStaleRetransmissionsAndUnsupportedVersions()
        {
            var host = new FakeRuntimeHost();
            var addon = new HornetCloakColor.SSMP.Client.ClientAddon(host);

            var red = new CloakNetAppearance(new CloakColor(220, 40, 40), 100);
            var blue = new CloakNetAppearance(new CloakColor(40, 120, 240), 140);

            // Newer revision 2 (blue) arrives first, then a retransmitted older revision 1 (red) arrives
            addon.ApplyIncomingDelta(new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 7,
                Revision = 2,
                Flags = CosmeticsFlags.HasCloak,
                Cloak = blue,
            });
            addon.ApplyIncomingDelta(new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 7,
                Revision = 1,
                Flags = CosmeticsFlags.HasCloak,
                Cloak = red,
            });

            Assert.Equal(blue.Color, addon.GetRemoteMapColorOrDefault(7));

            // Unsupported protocol version must also be ignored
            addon.ApplyIncomingDelta(new PlayerCosmeticsDeltaPacket
            {
                ProtocolVersion = 99,
                PlayerId = 7,
                Revision = 3,
                Flags = CosmeticsFlags.HasCloak,
                Cloak = red,
            });

            Assert.Equal(blue.Color, addon.GetRemoteMapColorOrDefault(7));
        }

        [Fact]
        public void ServerAddon_RejectsLateDeltasFromDisconnectedPlayersAndInvalidVersions()
        {
            var api = new FakeServerApi();
            var addon = new HornetCloakColor.SSMP.Server.ServerAddon();
            addon.Initialize(api);

            var p2 = new FakeServerPlayer(2);
            api.ServerManagerImpl.AddPlayer(p2);

            // Player 1 is NOT in ServerManager.Players (disconnected) -> must not store ghost state
            api.NetServerImpl.SimulateReceive(
                PacketId.CosmeticsDelta,
                senderId: 1,
                new PlayerCosmeticsDeltaPacket
                {
                    Flags = CosmeticsFlags.HasCloak,
                    Cloak = new CloakNetAppearance(new CloakColor(255, 0, 0), 100),
                });

            // Invalid protocol version from connected player 2 -> must not store or broadcast
            api.NetServerImpl.SimulateReceive(
                PacketId.CosmeticsDelta,
                senderId: 2,
                new PlayerCosmeticsDeltaPacket
                {
                    ProtocolVersion = 99,
                    Flags = CosmeticsFlags.HasCloak,
                    Cloak = new CloakNetAppearance(new CloakColor(0, 255, 0), 100),
                });

            var p3 = new FakeServerPlayer(3);
            api.ServerManagerImpl.AddPlayer(p3);
            api.ServerManagerImpl.FirePlayerConnect(p3);

            Assert.Empty(api.NetServerImpl.Sender.DeliveredSnapshots);
            Assert.Empty(api.NetServerImpl.Sender.DeliveredDeltaRecipients);
        }

        private sealed class HeadlessServerLoadContext : AssemblyLoadContext
        {
            private readonly string _ssmpDll;
            private readonly string _protocolDll;
            private readonly string _serverDll;

            public HeadlessServerLoadContext(string ssmpDll, string protocolDll, string serverDll)
                : base("HeadlessSSMPServerV2", isCollectible: true)
            {
                _ssmpDll = ssmpDll;
                _protocolDll = protocolDll;
                _serverDll = serverDll;
            }

            protected override Assembly? Load(AssemblyName assemblyName)
            {
                var name = assemblyName.Name ?? "";
                if (name.Equals("SSMP", StringComparison.OrdinalIgnoreCase))
                    return LoadFromAssemblyPath(_ssmpDll);
                if (name.Equals("HornetCloakColor.Protocol", StringComparison.OrdinalIgnoreCase))
                    return LoadFromAssemblyPath(_protocolDll);
                if (name.Equals("HornetCloakColor.SSMP.Server", StringComparison.OrdinalIgnoreCase))
                    return LoadFromAssemblyPath(_serverDll);

                // Strictly block game, core mod, client integration, Unity, and BepInEx assemblies.
                if (name.Equals("HornetCloakColor", StringComparison.OrdinalIgnoreCase)
                    || name.Equals("HornetCloakColor.SSMP.Client", StringComparison.OrdinalIgnoreCase)
                    || name.StartsWith("BepInEx", StringComparison.OrdinalIgnoreCase)
                    || name.StartsWith("UnityEngine", StringComparison.OrdinalIgnoreCase)
                    || name.Equals("Assembly-CSharp", StringComparison.OrdinalIgnoreCase))
                {
                    throw new FileNotFoundException($"Blocked in standalone SSMPServer test: {name}");
                }

                return null;
            }
        }

        private sealed class FakeServerNetworkSender : IServerAddonNetworkSender<PacketId>
        {
            public ushort? ThrowOnPlayerId { get; set; }
            public List<ushort> DeliveredDeltaRecipients { get; } = new();
            public List<(ushort Recipient, CosmeticsSnapshotPacket Snapshot)> DeliveredSnapshots { get; } = new();

            public void SendSingleData(PacketId packetId, IPacketData packetData, ushort playerId)
            {
                if (ThrowOnPlayerId == playerId)
                    throw new InvalidOperationException($"Player with ID '{playerId}' is not connected");
                if (packetId == PacketId.CosmeticsSnapshot && packetData is CosmeticsSnapshotPacket snap)
                    DeliveredSnapshots.Add((playerId, snap));
            }

            public void SendSingleData(PacketId packetId, IPacketData packetData, params ushort[] playerIds)
            {
                foreach (var id in playerIds) SendSingleData(packetId, packetData, id);
            }

            public void BroadcastSingleData(PacketId packetId, IPacketData packetData) { }

            public void SendCollectionData<TPacketData>(PacketId packetId, TPacketData packetData, ushort playerId)
                where TPacketData : IPacketData, new()
            {
                if (ThrowOnPlayerId == playerId)
                    throw new InvalidOperationException($"Player with ID '{playerId}' is not connected");
                if (packetId == PacketId.CosmeticsDelta)
                    DeliveredDeltaRecipients.Add(playerId);
            }

            public void SendCollectionData<TPacketData>(PacketId packetId, TPacketData packetData, params ushort[] playerIds)
                where TPacketData : IPacketData, new()
            {
                foreach (var id in playerIds) SendCollectionData(packetId, packetData, id);
            }

            public void BroadcastCollectionData<TPacketData>(PacketId packetId, TPacketData packetData)
                where TPacketData : IPacketData, new() { }

            public void SendChunkData(PacketId packetId, IPacketData packetData, ushort playerId) { }
            public void SendChunkData(PacketId packetId, IPacketData packetData, params ushort[] playerIds) { }
            public void BroadcastChunkData(PacketId packetId, IPacketData packetData) { }
        }

        private sealed class FakeServerNetworkReceiver : IServerAddonNetworkReceiver<PacketId>
        {
            private readonly Dictionary<PacketId, Delegate> _handlers = new();

            public void RegisterPacketHandler(PacketId packetId, Action<ushort> handler) =>
                _handlers[packetId] = handler;

            public void RegisterPacketHandler<TPacketData>(
                PacketId packetId,
                GenericServerPacketHandler<TPacketData> handler)
                where TPacketData : IPacketData =>
                _handlers[packetId] = handler;

            public void DeregisterPacketHandler(PacketId packetId) => _handlers.Remove(packetId);

            public void SimulateReceive<T>(PacketId id, ushort senderId, T packet) where T : IPacketData
            {
                if (_handlers.TryGetValue(id, out var d) && d is GenericServerPacketHandler<T> h)
                    h(senderId, packet);
            }
        }

        private sealed class FakeNetServer : INetServer
        {
            public FakeServerNetworkSender Sender { get; } = new();
            public FakeServerNetworkReceiver Receiver { get; } = new();
            public bool IsStarted => true;

            public IServerAddonNetworkSender<TPacketId> GetNetworkSender<TPacketId>(global::SSMP.Api.Server.ServerAddon addon)
                where TPacketId : Enum => (IServerAddonNetworkSender<TPacketId>)(object)Sender;

            public IServerAddonNetworkReceiver<TPacketId> GetNetworkReceiver<TPacketId>(
                global::SSMP.Api.Server.ServerAddon addon,
                Func<TPacketId, IPacketData> packetInstantiator) where TPacketId : Enum =>
                (IServerAddonNetworkReceiver<TPacketId>)(object)Receiver;

            public void SimulateReceive<T>(PacketId id, ushort senderId, T packet) where T : IPacketData =>
                Receiver.SimulateReceive(id, senderId, packet);
        }

        private sealed class FakeServerManager : IServerManager
        {
            private readonly List<IServerPlayer> _players = new();
            public IReadOnlyCollection<IServerPlayer> Players => _players;
            public IServerSettings ServerSettings => null!;
            public event Action<IServerPlayer>? PlayerConnectEvent;
            public event Action<IServerPlayer>? PlayerDisconnectEvent;
            public event Action<IServerPlayer>? PlayerEnterSceneEvent;
            public event Action<IServerPlayer>? PlayerLeaveSceneEvent;
            public event Action<IServerPlayer, Team>? PlayerTeamChangedEvent;
            public event Action<IPlayerChatEvent>? PlayerChatEvent;
            public event Action? ServerShutdownEvent;

            public void AddPlayer(IServerPlayer p) => _players.Add(p);
            public void FirePlayerConnect(IServerPlayer p) => PlayerConnectEvent?.Invoke(p);
            public void FireShutdown()
            {
                _players.Clear();
                ServerShutdownEvent?.Invoke();
                _ = PlayerDisconnectEvent;
                _ = PlayerEnterSceneEvent;
                _ = PlayerLeaveSceneEvent;
                _ = PlayerTeamChangedEvent;
                _ = PlayerChatEvent;
            }

            public IServerPlayer? GetPlayer(ushort id) => _players.FirstOrDefault(p => p.Id == id);
            public bool TryGetPlayer(ushort id, [MaybeNullWhen(false)] out IServerPlayer player)
            {
                player = GetPlayer(id);
                return player != null;
            }
            public void SendMessage(ushort id, string message) { }
            public void SendMessage(IServerPlayer player, string message) { }
            public void BroadcastMessage(string message) { }
            public void DisconnectPlayer(ushort id, global::SSMP.Networking.Packet.Data.DisconnectReason reason) { }
            public void ApplyServerSettings(ServerSettings settings) { }
        }

        private sealed class FakeServerApi : IServerApi
        {
            public FakeServerManager ServerManagerImpl { get; } = new();
            public FakeNetServer NetServerImpl { get; } = new();
            public IServerManager ServerManager => ServerManagerImpl;
            public INetServer NetServer => NetServerImpl;
            public IServerCommandManager CommandManager => null!;
            public IEventAggregator EventAggregator => null!;
        }

        private sealed class FakeServerPlayer : IServerPlayer
        {
            public FakeServerPlayer(ushort id) => Id = id;
            public ushort Id { get; }
            public string UniqueClientIdentifier => $"127.0.0.1:{Id}";
            public string Username => $"Player{Id}";
            public string CurrentScene => "TestScene";
            public Vector2? Position => Vector2.Zero;
            public bool Scale => true;
            public Vector2? MapPosition => Vector2.Zero;
            public ushort AnimationId => 0;
            public Team Team => Team.None;
            public byte SkinId => 0;
            public CrestType CrestType => CrestType.Hunter;
            public string AuthKey => "";
            public bool IsAuthorized => false;
            public bool HasMapIcon => false;
        }

        private sealed class FakeClientApi : IClientApi
        {
            private readonly FakeNetClient _netClient;
            public FakeClientApi(bool isConnected) => _netClient = new FakeNetClient(isConnected);
            public IClientManager ClientManager => null!;
            public IUiManager UiManager => null!;
            public INetClient NetClient => _netClient;
            public global::SSMP.Api.Command.Client.IClientCommandManager CommandManager => null!;
            public IEventAggregator EventAggregator => null!;
        }

        private sealed class FakeNetClient : INetClient
        {
            public FakeNetClient(bool isConnected) => IsConnected = isConnected;
            public bool IsConnected { get; }
            public void Dispose() { }
            public IClientAddonNetworkSender<TPacketId> GetNetworkSender<TPacketId>(global::SSMP.Api.Client.ClientAddon addon)
                where TPacketId : Enum => throw new NotSupportedException();
            public IClientAddonNetworkReceiver<TPacketId> GetNetworkReceiver<TPacketId>(
                global::SSMP.Api.Client.ClientAddon addon,
                Func<TPacketId, IPacketData> packetInstantiator) where TPacketId : Enum =>
                throw new NotSupportedException();
        }

        // Forward to the same SSMP queue as SendSingleData without opening a transport.
        private sealed class SsmpUpdateQueue : IClientAddonNetworkSender<PacketId>
        {
            private const byte AddonId = 1;
            private readonly object _manager = Activator.CreateInstance(typeof(IPacket).Assembly
                .GetType("SSMP.Networking.Client.ClientUpdateManager", throwOnError: true)!)!;

            public void SendSingleData(PacketId packetId, IPacketData packetData) =>
                _manager.GetType().GetMethod("SetAddonData")!.Invoke(_manager, new object[]
                {
                    AddonId, (byte)packetId, (byte)Enum.GetValues<PacketId>().Length, packetData
                });

            public IPacketData Pending(PacketId id)
            {
                var update = _manager.GetType()
                    .GetProperty("CurrentUpdatePacket", BindingFlags.Instance | BindingFlags.NonPublic)!
                    .GetValue(_manager)!;
                object?[] args = { AddonId, null };
                Assert.True((bool)update.GetType().GetMethod("TryGetSendingAddonPacketData")!.Invoke(update, args)!);
                var addon = args[1]!;
                var packets = (Dictionary<byte, IPacketData>)addon.GetType().GetProperty("PacketData")!.GetValue(addon)!;
                return packets[(byte)id];
            }

            public void SendCollectionData<TPacketData>(PacketId packetId, TPacketData packetData)
                where TPacketData : IPacketData, new() => throw new NotSupportedException();

            public void SendChunkData(PacketId packetId, IPacketData packetData) => throw new NotSupportedException();
        }

        internal sealed class FakeRuntimeHost : ICloakRuntimeHost
        {
            public CloakNetAppearance GetLocalCloakAppearance() => CloakNetAppearance.Default;
            public bool IsLocalUsernameTintDisabled => true;
            public CloakColor GetLocalUsernameRgb() => CloakColor.Default;
            public bool LogMapIconDiagnostics => false;
            public bool IsPluginLoaded(string pluginGuid) => false;
            public void ApplyRemoteCloak(UnityEngine.GameObject playerObject, CloakNetAppearance appearance, bool scheduleReapply) { }
            public bool ReappliesCancelled { get; private set; }
            public void CancelAllRemoteCloakReapplies() => ReappliesCancelled = true;
            public void CancelRemoteCloakReapply(UnityEngine.GameObject playerObject) { }
            public void AttachRemoteMapMaskTint(UnityEngine.GameObject iconObject, ushort playerId, CloakColor color) { }
            public void SetRemoteMapColor(ushort playerId, CloakColor color) { }
            public void RemoveRemoteMapColor(ushort playerId) { }
            public void ClearRemoteMapColors() { }
            public UnityEngine.Component? FindUsernameTmpUnder(UnityEngine.GameObject root) => null;
            public void SetUsernameTmpColor(UnityEngine.Component tmp, UnityEngine.Color color) { }
            public UnityEngine.Color? InvokeLocalUsernameInterop(in UsernameTintContext ctx) => null;
            public UnityEngine.Color? InvokeRemoteUsernameInterop(in UsernameTintContext ctx) => null;
            public void LogInfo(string message) { }
            public void LogWarn(string message) { }
        }
    }
}
