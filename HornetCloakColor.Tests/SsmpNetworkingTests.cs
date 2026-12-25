using System;
using System.Collections.Generic;
using System.Collections;
using System.IO;
using System.Reflection;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using HornetCloakColor.SSMP.Client;
using HornetCloakColor.SSMP.Server;
using SSMP.Api.Client.Networking;
using ClientAddon = HornetCloakColor.SSMP.Client.ClientAddon;
using SSMP.Networking.Packet;
using SSMP.Networking.Packet.Data;
using Xunit;

namespace HornetCloakColor.Tests
{
    public class SsmpNetworkingTests
    {
        [Fact]
        public void CosmeticsDeltaPacket_RoundTripsCombinedCloakAndUsername()
        {
            var sent = new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 42,
                Revision = 7,
                Flags = CosmeticsFlags.HasCloak | CosmeticsFlags.HasUsername,
                Cloak = new CloakNetAppearance(new CloakColor(56, 170, 90), 135),
                HasCustomUsernameTint = true,
                UsernameColor = new CloakColor(255, 128, 64),
            };

            Assert.True(sent.IsReliable);
            Assert.False(sent.DropReliableDataIfNewerExists);

            var wire = Serialize(sent);
            var received = new PlayerCosmeticsDeltaPacket();
            received.ReadData(wire);

            Assert.Equal(PlayerCosmeticsDeltaPacket.CurrentProtocolVersion, received.ProtocolVersion);
            Assert.Equal((ushort)42, received.PlayerId);
            Assert.Equal((uint)7, received.Revision);
            Assert.Equal(CosmeticsFlags.HasCloak | CosmeticsFlags.HasUsername, received.Flags);
            Assert.Equal(sent.Cloak, received.Cloak);
            Assert.True(received.HasCustomUsernameTint);
            Assert.Equal(sent.UsernameColor, received.UsernameColor);
        }

        [Fact]
        public void CosmeticsDeltaPacket_WriteMasksUnknownFlags_AndReadRejectsInvalidVersionOrUnknownWireFlags()
        {
            var sanitized = new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 5,
                Revision = 3,
                Flags = CosmeticsFlags.HasCloak | (CosmeticsFlags)0x80,
                Cloak = new CloakNetAppearance(new CloakColor(1, 2, 3), 100),
            };
            var rxValid = new PlayerCosmeticsDeltaPacket();
            rxValid.ReadData(Serialize(sanitized));
            Assert.True(rxValid.IsValidVersion);
            Assert.Equal(CosmeticsFlags.HasCloak, rxValid.Flags);

            // Invalid protocol version is rejected before reading the rest of the payload.
            var badVersion = new PlayerCosmeticsDeltaPacket
            {
                ProtocolVersion = 99,
                PlayerId = 5,
                Revision = 3,
                Flags = CosmeticsFlags.HasCloak,
                Cloak = new CloakNetAppearance(new CloakColor(1, 2, 3), 100),
            };
            var rxBadVersion = new PlayerCosmeticsDeltaPacket();
            Assert.Throws<InvalidDataException>(() => rxBadVersion.ReadData(Serialize(badVersion)));
            Assert.False(rxBadVersion.IsValidVersion);
            Assert.Equal(CosmeticsFlags.None, rxBadVersion.Flags);

            // Unknown wire flags are rejected instead of silently masking off unknown trailing payload.
            var rawPacket = MakePacket(p =>
            {
                p.Write(PlayerCosmeticsDeltaPacket.CurrentProtocolVersion);
                p.Write((ushort)5);
                p.Write((uint)3);
                p.Write((byte)(CosmeticsFlags.HasCloak | (CosmeticsFlags)0x80));
            });
            var rxBadFlags = new PlayerCosmeticsDeltaPacket();
            Assert.Throws<InvalidDataException>(() => rxBadFlags.ReadData(rawPacket));
            Assert.Equal(CosmeticsFlags.None, rxBadFlags.Flags);

            // Snapshot rejects invalid protocol version before reading arbitrary entry count.
            var badSnapshotPacket = MakePacket(p =>
            {
                p.Write((byte)99);
                p.Write(ushort.MaxValue);
            });
            var rxBadSnapshot = new CosmeticsSnapshotPacket();
            Assert.Throws<InvalidDataException>(() => rxBadSnapshot.ReadData(badSnapshotPacket));
            Assert.False(rxBadSnapshot.IsValidVersion);
            Assert.Empty(rxBadSnapshot.Entries);

            // Rules packet rejects invalid protocol version.
            var badRulesPacket = MakePacket(p =>
            {
                p.Write((byte)99);
                p.Write(true);
            });
            var rxBadRules = new ServerUsernameColorRulesPacket();
            Assert.Throws<InvalidDataException>(() => rxBadRules.ReadData(badRulesPacket));
            Assert.False(rxBadRules.IsValidVersion);
        }

        [Fact]
        public void CosmeticsDeltaPacket_RoundTripsCloakOnlyAndUsernameClear()
        {
            var cloakOnly = new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 3,
                Flags = CosmeticsFlags.HasCloak,
                Cloak = new CloakNetAppearance(new CloakColor(10, 20, 30), 110),
            };

            var wire1 = Serialize(cloakOnly);
            var rx1 = new PlayerCosmeticsDeltaPacket();
            rx1.ReadData(wire1);

            Assert.Equal(CosmeticsFlags.HasCloak, rx1.Flags);
            Assert.Equal(cloakOnly.Cloak, rx1.Cloak);
            Assert.False(rx1.HasCustomUsernameTint);

            var clearName = new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 3,
                Flags = CosmeticsFlags.HasUsername,
                HasCustomUsernameTint = false,
            };

            var wire2 = Serialize(clearName);
            var rx2 = new PlayerCosmeticsDeltaPacket();
            rx2.ReadData(wire2);

            Assert.Equal(CosmeticsFlags.HasUsername, rx2.Flags);
            Assert.False(rx2.HasCustomUsernameTint);
        }

        [Fact]
        public void CosmeticsSnapshotPacket_RoundTripsBulkPlayersInSinglePacket()
        {
            var store = new PlayerCosmeticsStore();
            Assert.True(store.TryApplyDelta(1, new PlayerCosmeticsDeltaPacket
            {
                Flags = CosmeticsFlags.HasCloak | CosmeticsFlags.HasUsername,
                Cloak = new CloakNetAppearance(new CloakColor(220, 56, 72), 100),
                HasCustomUsernameTint = true,
                UsernameColor = new CloakColor(255, 255, 0),
            }, out _));
            Assert.True(store.TryApplyDelta(2, new PlayerCosmeticsDeltaPacket
            {
                Flags = CosmeticsFlags.HasCloak,
                Cloak = new CloakNetAppearance(new CloakColor(64, 148, 230), 150),
            }, out _));
            Assert.True(store.TryApplyDelta(3, new PlayerCosmeticsDeltaPacket
            {
                Flags = CosmeticsFlags.HasCloak,
                Cloak = new CloakNetAppearance(new CloakColor(1, 2, 3), 80),
            }, out _));

            var snapshot = store.BuildSnapshotExcluding(recipientId: 3);
            Assert.Equal(2, snapshot.Entries.Count);

            var wire = Serialize(snapshot);
            var decoded = new CosmeticsSnapshotPacket();
            decoded.ReadData(wire);

            Assert.Equal(2, decoded.Entries.Count);
            Assert.Contains(decoded.Entries, e => e.PlayerId == 1 && e.Cloak.Color == new CloakColor(220, 56, 72) && e.HasCustomUsernameTint);
            Assert.Contains(decoded.Entries, e => e.PlayerId == 2 && e.Cloak.Color == new CloakColor(64, 148, 230) && (e.Flags & CosmeticsFlags.HasUsername) != 0 && !e.HasCustomUsernameTint);
        }

        [Fact]
        public void ServerUsernameColorRulesPacket_RoundTripsBinary()
        {
            var sent = new ServerUsernameColorRulesPacket { CustomUsernameColorsOverrideTeamColors = true };
            Assert.True(sent.IsReliable);
            Assert.True(sent.DropReliableDataIfNewerExists);

            var wire = Serialize(sent);
            var received = new ServerUsernameColorRulesPacket();
            received.ReadData(wire);

            Assert.Equal(ServerUsernameColorRulesPacket.CurrentProtocolVersion, received.ProtocolVersion);
            Assert.True(received.CustomUsernameColorsOverrideTeamColors);
        }

        [Fact]
        public void ClientDeltaCollection_RoundTripsMultiplePlayersWithoutDropping()
        {
            var collection = (PacketDataCollection<PlayerCosmeticsDeltaPacket>)
                PacketFactories.InstantiateForClient(PacketId.CosmeticsDelta);

            collection.DataInstances.Add(new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 1,
                Flags = CosmeticsFlags.HasCloak,
                Cloak = new CloakNetAppearance(new CloakColor(220, 56, 72), 100),
            });
            collection.DataInstances.Add(new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 2,
                Flags = CosmeticsFlags.HasCloak | CosmeticsFlags.HasUsername,
                Cloak = new CloakNetAppearance(new CloakColor(64, 148, 230), 150),
                HasCustomUsernameTint = true,
                UsernameColor = new CloakColor(200, 100, 50),
            });

            Assert.True(collection.IsReliable);
            Assert.False(collection.DropReliableDataIfNewerExists);

            var wire = Serialize(collection);
            var decoded = (PacketDataCollection<PlayerCosmeticsDeltaPacket>)
                PacketFactories.InstantiateForClient(PacketId.CosmeticsDelta);
            decoded.ReadData(wire);

            Assert.Equal(2, decoded.DataInstances.Count);
            var p1 = Assert.IsType<PlayerCosmeticsDeltaPacket>(decoded.DataInstances[0]);
            var p2 = Assert.IsType<PlayerCosmeticsDeltaPacket>(decoded.DataInstances[1]);
            Assert.Equal((ushort)1, p1.PlayerId);
            Assert.Equal(new CloakColor(220, 56, 72), p1.Cloak.Color);
            Assert.Equal((ushort)2, p2.PlayerId);
            Assert.Equal((byte)150, p2.Cloak.TextureSaturationCenti);
            Assert.Equal(new CloakColor(200, 100, 50), p2.UsernameColor);

            var addon = new ClientAddon(new RegressionReproTests.FakeRuntimeHost());
            Dispatch(addon, PacketId.CosmeticsDelta, decoded);
            Assert.Equal(p1.Cloak.Color, addon.GetRemoteMapColorOrDefault(1));
            Assert.Equal(p2.Cloak.Color, addon.GetRemoteMapColorOrDefault(2));
            Assert.Equal(p2.UsernameColor, addon.GetRemoteUsernameTintOrNull(2));
        }

        [Fact]
        public void PacketFactories_HandleAllV2Ids()
        {
            Assert.IsType<PlayerCosmeticsDeltaPacket>(PacketFactories.InstantiateForServer(PacketId.CosmeticsDelta));
            Assert.IsType<CosmeticsSnapshotPacket>(PacketFactories.InstantiateForServer(PacketId.CosmeticsSnapshot));
            Assert.IsType<ServerUsernameColorRulesPacket>(PacketFactories.InstantiateForServer(PacketId.ServerUsernameColorRules));

            Assert.IsType<PacketDataCollection<PlayerCosmeticsDeltaPacket>>(PacketFactories.InstantiateForClient(PacketId.CosmeticsDelta));
            Assert.IsType<CosmeticsSnapshotPacket>(PacketFactories.InstantiateForClient(PacketId.CosmeticsSnapshot));
            Assert.IsType<ServerUsernameColorRulesPacket>(PacketFactories.InstantiateForClient(PacketId.ServerUsernameColorRules));

            Assert.Throws<ArgumentOutOfRangeException>(() => PacketFactories.InstantiateForServer((PacketId)99));
            Assert.Throws<ArgumentOutOfRangeException>(() => PacketFactories.InstantiateForClient((PacketId)99));
        }

        [Fact]
        public void UsernameRefreshDecision_RespectsTeamsEnabledAndLeavesThirdPartyTintsUntouched()
        {
            // When teams are disabled, vanilla restore color is always white even if a stale team ordinal remains.
            Assert.Equal(
                ColorPresetCatalog.GetVanillaTeamColor(0),
                SsmpUsernamePatcher.GetVanillaRestoreColor(teamOrdinal: 2, teamsEnabled: false));
            Assert.Equal(
                ColorPresetCatalog.GetVanillaTeamColor(2),
                SsmpUsernamePatcher.GetVanillaRestoreColor(teamOrdinal: 2, teamsEnabled: true));

            // Under team precedence, if we never tinted this player, leave other mods' username colors untouched.
            Assert.Equal(
                SsmpUsernamePatcher.UsernameRefreshAction.LeaveUntouched,
                SsmpUsernamePatcher.DecideRefreshAction(
                    hasCustomTint: true,
                    wasTintedByUs: false,
                    teamOrdinal: 1,
                    teamsEnabled: true,
                    serverAllowsCustomOverTeam: false));

            // If we previously tinted this player and team precedence now blocks us, restore vanilla team color.
            Assert.Equal(
                SsmpUsernamePatcher.UsernameRefreshAction.RestoreVanilla,
                SsmpUsernamePatcher.DecideRefreshAction(
                    hasCustomTint: true,
                    wasTintedByUs: true,
                    teamOrdinal: 1,
                    teamsEnabled: true,
                    serverAllowsCustomOverTeam: false));

            // When teams are disabled (even with stale non-zero team ordinal), custom tint applies.
            Assert.Equal(
                SsmpUsernamePatcher.UsernameRefreshAction.ApplyCustom,
                SsmpUsernamePatcher.DecideRefreshAction(
                    hasCustomTint: true,
                    wasTintedByUs: false,
                    teamOrdinal: 2,
                    teamsEnabled: false,
                    serverAllowsCustomOverTeam: false));

            // When custom tint is disabled and we never tinted, leave untouched; if we tinted, restore vanilla.
            Assert.Equal(
                SsmpUsernamePatcher.UsernameRefreshAction.LeaveUntouched,
                SsmpUsernamePatcher.DecideRefreshAction(
                    hasCustomTint: false,
                    wasTintedByUs: false,
                    teamOrdinal: 0,
                    teamsEnabled: false,
                    serverAllowsCustomOverTeam: false));
            Assert.Equal(
                SsmpUsernamePatcher.UsernameRefreshAction.RestoreVanilla,
                SsmpUsernamePatcher.DecideRefreshAction(
                    hasCustomTint: false,
                    wasTintedByUs: true,
                    teamOrdinal: 2,
                    teamsEnabled: false,
                    serverAllowsCustomOverTeam: false));
        }

        [Fact]
        public void RemoteAppearance_PartialUpdatesPreserveOtherFieldsAndDisconnectClearsOwnership()
        {
            var state = new HornetCloakColor.SSMP.Client.RemotePlayerAppearance();
            var cloak = new CloakNetAppearance(new CloakColor(9, 30, 40), 125);
            var tint = new CloakColor(140, 80, 60);
            Assert.True(state.TryApply(new PlayerCosmeticsDeltaPacket
            {
                Flags = CosmeticsFlags.HasUsername, Revision = 1,
                HasCustomUsernameTint = true, UsernameColor = tint,
            }));
            state.UsernameTinted = true;
            Assert.True(state.TryApply(new PlayerCosmeticsDeltaPacket
            {
                Flags = CosmeticsFlags.HasCloak, Revision = 2, Cloak = cloak,
            }));
            Assert.Equal(cloak, state.Cloak);
            Assert.Equal(tint, state.Username);
            Assert.True(state.TryApply(new PlayerCosmeticsDeltaPacket
            {
                Flags = CosmeticsFlags.HasUsername, Revision = 3, HasCustomUsernameTint = false,
            }));
            Assert.Null(state.Username);
            Assert.Equal(cloak, state.Cloak);
            Assert.True(state.UsernameTinted); // The visual still needs restoring.
            state.Disconnect();
            Assert.Null(state.Cloak);
            Assert.False(state.UsernameTinted);
        }

        [Fact]
        public void Disconnect_BlocksLateSnapshotsAndKeepsRevisionAcrossIdReuse()
        {
            var addon = new ClientAddon(new RegressionReproTests.FakeRuntimeHost());
            var store = new PlayerCosmeticsStore();
            PlayerCosmeticsDeltaPacket Update(byte red)
            {
                Assert.True(store.TryApplyDelta(7, new PlayerCosmeticsDeltaPacket
                {
                    Flags = CosmeticsFlags.AllKnown,
                    Cloak = new CloakNetAppearance(new CloakColor(red, 20, 30), 100),
                    HasCustomUsernameTint = true,
                    UsernameColor = new CloakColor(red, 40, 50),
                }, out var delta));
                return delta;
            }

            var original = Update(10);
            addon.ApplyIncomingDelta(original);
            Update(20);
            var delayed = store.BuildSnapshotExcluding(8);
            store.RemovePlayer(7);
            addon.ForgetPlayer(7);
            Dispatch(addon, PacketId.CosmeticsSnapshot, delayed);
            Assert.Equal(CloakColor.Default, addon.GetRemoteMapColorOrDefault(7));
            Assert.Null(addon.GetRemoteUsernameTintOrNull(7));

            addon.MarkPlayerConnected(7);
            addon.ApplyIncomingDelta(original);
            Dispatch(addon, PacketId.CosmeticsSnapshot, delayed);
            Assert.Equal(CloakColor.Default, addon.GetRemoteMapColorOrDefault(7));
            var current = Update(30);
            addon.ApplyIncomingDelta(current);
            Assert.Equal(current.Cloak.Color, addon.GetRemoteMapColorOrDefault(7));
        }

        [Fact]
        public void EarlyLiveDelta_CanBeRetriedAfterConnect_AndLocalDisconnectCancelsReapplies()
        {
            var host = new RegressionReproTests.FakeRuntimeHost();
            var addon = new ClientAddon(host);
            var update = new PlayerCosmeticsDeltaPacket
            {
                PlayerId = 7, Revision = 20, Flags = CosmeticsFlags.HasCloak,
                Cloak = new CloakNetAppearance(new CloakColor(4, 5, 6), 100),
            };
            addon.ForgetPlayer(7);
            addon.ApplyIncomingDelta(update);
            Assert.Equal(CloakColor.Default, addon.GetRemoteMapColorOrDefault(7));
            addon.MarkPlayerConnected(7);
            addon.ApplyIncomingDelta(update);
            Assert.Equal(update.Cloak.Color, addon.GetRemoteMapColorOrDefault(7));
            addon.OnDisconnected();
            Assert.True(host.ReappliesCancelled);
            Assert.Equal(CloakColor.Default, addon.GetRemoteMapColorOrDefault(7));
        }

        // SSMP exposes IPacket publicly but keeps the wire implementation internal.
        private static IPacket Serialize(IPacketData data) => MakePacket(data.WriteData);

        private static IPacket MakePacket(Action<IPacket> write)
        {
            var type = typeof(IPacket).Assembly.GetType("SSMP.Networking.Packet.Packet", throwOnError: true)!;
            var writer = (IPacket)Activator.CreateInstance(type)!;
            write(writer);
            var bytes = (byte[])type.GetMethod("ToArray")!.Invoke(writer, null)!;
            return (IPacket)Activator.CreateInstance(type, bytes)!;
        }

        // Use the real receiver's generic cast and PacketManager's collection expansion.
        // Invoke the registered delegates synchronously in place of Unity's main-thread queue.
        private static void Dispatch(ClientAddon addon, PacketId id, IPacketData data)
        {
            var ssmp = typeof(IPacket).Assembly;
            var receiverType = ssmp.GetType("SSMP.Api.Client.Networking.ClientAddonNetworkReceiver`1", true)!
                .MakeGenericType(typeof(PacketId));
            var receiver = (IClientAddonNetworkReceiver<PacketId>)Activator.CreateInstance(receiverType, addon, null)!;
            addon.RegisterPacketHandlers(receiver);
            var handlers = (IDictionary)receiverType.BaseType!
                .GetField("PacketHandlers", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(receiver)!;

            var unpack = ssmp.GetType("SSMP.Networking.Packet.PacketManager", true)!
                .GetMethod("UnpackPacketDataDict", BindingFlags.Static | BindingFlags.NonPublic)!
                .MakeGenericMethod(typeof(byte));
            var packets = new Dictionary<byte, IPacketData> { [(byte)id] = data };
            Action<byte, IPacketData> deliver = (key, entry) => ((Delegate)handlers[key]!).DynamicInvoke(entry);
            unpack.Invoke(null, new object[] { packets, deliver });
        }
    }
}
