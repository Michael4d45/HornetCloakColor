using System;
using System.Collections.Generic;
using SSMP.Api.Server;
using SSMP.Api.Server.Networking;
using SSMP.Logging;
using SSMP.Networking.Packet;

namespace HornetCloakColor.SSMP.Server
{
    /// <summary>
    /// Instance-scoped outbound cosmetics sender for <see cref="ServerAddon"/>.
    /// Guards every send per recipient so a mid-disconnect client cannot abort broadcasts to others.
    /// </summary>
    public sealed class ServerCosmeticsSender
    {
        private readonly IServerAddonNetworkSender<PacketId> _sender;
        private readonly ILogger? _logger;

        public ServerCosmeticsSender(IServerAddonNetworkSender<PacketId> sender, ILogger? logger = null)
        {
            _sender = sender ?? throw new ArgumentNullException(nameof(sender));
            _logger = logger;
        }

        public void SendRulesTo(ushort recipientId, bool customUsernameColorsOverrideTeamColors)
        {
            TrySendSingle(
                PacketId.ServerUsernameColorRules,
                new ServerUsernameColorRulesPacket
                {
                    CustomUsernameColorsOverrideTeamColors = customUsernameColorsOverrideTeamColors,
                },
                recipientId);
        }

        public void SendSnapshotTo(ushort recipientId, CosmeticsSnapshotPacket snapshot)
        {
            if (snapshot.Entries.Count == 0)
                return;

            TrySendSingle(PacketId.CosmeticsSnapshot, snapshot, recipientId);
        }

        public void BroadcastDeltaToOthers(
            ushort senderId,
            PlayerCosmeticsDeltaPacket authoritativeDelta,
            IReadOnlyCollection<IServerPlayer> players)
        {
            var sanitizedFlags = authoritativeDelta.Flags & CosmeticsFlags.AllKnown;
            if (sanitizedFlags == CosmeticsFlags.None)
                return;

            var outgoing = new PlayerCosmeticsDeltaPacket
            {
                ProtocolVersion = PlayerCosmeticsDeltaPacket.CurrentProtocolVersion,
                PlayerId = senderId,
                Revision = authoritativeDelta.Revision,
                Flags = sanitizedFlags,
                Cloak = authoritativeDelta.Cloak,
                HasCustomUsernameTint = authoritativeDelta.HasCustomUsernameTint,
                UsernameColor = authoritativeDelta.HasCustomUsernameTint
                    ? authoritativeDelta.UsernameColor
                    : HornetCloakColor.Shared.CloakColor.Default,
            };

            foreach (var other in players)
            {
                if (other.Id == senderId) continue;

                TrySendCollection(PacketId.CosmeticsDelta, outgoing, other.Id);
            }
        }

        private void TrySendSingle(PacketId packetId, IPacketData data, ushort recipientId)
        {
            try
            {
                _sender.SendSingleData(packetId, data, recipientId);
            }
            catch (Exception ex)
            {
                LogWarn($"HornetCloakColor: failed to send {packetId} to player {recipientId} ({ex.GetType().Name}: {ex.Message}).");
            }
        }

        private void TrySendCollection<TPacketData>(PacketId packetId, TPacketData data, ushort recipientId)
            where TPacketData : IPacketData, new()
        {
            try
            {
                _sender.SendCollectionData(packetId, data, recipientId);
            }
            catch (Exception ex)
            {
                LogWarn($"HornetCloakColor: failed to send {packetId} to player {recipientId} ({ex.GetType().Name}: {ex.Message}).");
            }
        }

        private void LogWarn(string message)
        {
            if (_logger != null)
                _logger.Warn(message);
            else
                Console.Error.WriteLine($"[Warn : HornetCloakColor] {message}");
        }
    }
}
