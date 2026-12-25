using System;
using System.Collections.Generic;
using System.IO;
using HornetCloakColor.Shared;
using SSMP.Logging;
using SSMP.Networking.Packet;
using SSMP.Networking.Packet.Data;

namespace HornetCloakColor.SSMP.Server
{
    /// <summary>
    /// v2 unified packet IDs for HornetCloakColor SSMP traffic.
    /// </summary>
    public enum PacketId
    {
        /// <summary>Client -> Server (single, full state) or Server -> Client (collection, authoritative delta).</summary>
        CosmeticsDelta = 0,
        /// <summary>Server -> Client (single): bulk snapshot of all other players on connect.</summary>
        CosmeticsSnapshot = 1,
        /// <summary>Server -> Client (single): server rules + deterministic server-ready signal.</summary>
        ServerUsernameColorRules = 2,
    }

    [Flags]
    public enum CosmeticsFlags : byte
    {
        None = 0,
        HasCloak = 1 << 0,
        HasUsername = 1 << 1,
        AllKnown = HasCloak | HasUsername,
    }

    /// <summary>
    /// Unified, versioned cosmetics packet carrying an authoritative server-assigned <see cref="Revision"/>
    /// so retransmitted reliable collection entries or delayed snapshots can never overwrite newer state.
    /// </summary>
    public sealed class PlayerCosmeticsDeltaPacket : IPacketData
    {
        public const byte CurrentProtocolVersion = 2;

        public bool IsReliable => true;
        // Must be false: server broadcasts via SendCollectionData; SSMP drops by PacketId (not PlayerId).
        public bool DropReliableDataIfNewerExists => false;

        public byte ProtocolVersion = CurrentProtocolVersion;
        public ushort PlayerId;
        public uint Revision;
        public CosmeticsFlags Flags;
        public CloakNetAppearance Cloak = CloakNetAppearance.Default;
        public bool HasCustomUsernameTint;
        public CloakColor UsernameColor = CloakColor.Default;

        public bool IsValidVersion => ProtocolVersion == CurrentProtocolVersion;

        public void WriteData(IPacket packet)
        {
            var sanitizedFlags = Flags & CosmeticsFlags.AllKnown;
            packet.Write(ProtocolVersion);
            packet.Write(PlayerId);
            packet.Write(Revision);
            packet.Write((byte)sanitizedFlags);

            if ((sanitizedFlags & CosmeticsFlags.HasCloak) != 0)
            {
                packet.Write(Cloak.Color.R);
                packet.Write(Cloak.Color.G);
                packet.Write(Cloak.Color.B);
                packet.Write(Cloak.TextureSaturationCenti);
            }

            if ((sanitizedFlags & CosmeticsFlags.HasUsername) != 0)
            {
                packet.Write(HasCustomUsernameTint);
                if (HasCustomUsernameTint)
                {
                    packet.Write(UsernameColor.R);
                    packet.Write(UsernameColor.G);
                    packet.Write(UsernameColor.B);
                }
            }
        }

        public void ReadData(IPacket packet)
        {
            ProtocolVersion = packet.ReadByte();
            if (!IsValidVersion)
            {
                PlayerId = 0;
                Revision = 0;
                Flags = CosmeticsFlags.None;
                Cloak = CloakNetAppearance.Default;
                HasCustomUsernameTint = false;
                UsernameColor = CloakColor.Default;
                throw new InvalidDataException(
                    $"Unsupported PlayerCosmeticsDeltaPacket protocol version {ProtocolVersion} (expected {CurrentProtocolVersion}).");
            }

            PlayerId = packet.ReadUShort();
            Revision = packet.ReadUInt();
            var rawFlags = (CosmeticsFlags)packet.ReadByte();
            if ((rawFlags & ~CosmeticsFlags.AllKnown) != 0)
            {
                Flags = CosmeticsFlags.None;
                Cloak = CloakNetAppearance.Default;
                HasCustomUsernameTint = false;
                UsernameColor = CloakColor.Default;
                throw new InvalidDataException(
                    $"Unsupported PlayerCosmeticsDeltaPacket flags 0x{(byte)rawFlags:X2}.");
            }

            Flags = rawFlags;

            if ((Flags & CosmeticsFlags.HasCloak) != 0)
            {
                var r = packet.ReadByte();
                var g = packet.ReadByte();
                var b = packet.ReadByte();
                var sat = packet.ReadByte();
                Cloak = new CloakNetAppearance(new CloakColor(r, g, b), sat);
            }
            else
            {
                Cloak = CloakNetAppearance.Default;
            }

            if ((Flags & CosmeticsFlags.HasUsername) != 0)
            {
                HasCustomUsernameTint = packet.ReadBool();
                if (HasCustomUsernameTint)
                {
                    var r = packet.ReadByte();
                    var g = packet.ReadByte();
                    var b = packet.ReadByte();
                    UsernameColor = new CloakColor(r, g, b);
                }
                else
                {
                    UsernameColor = CloakColor.Default;
                }
            }
            else
            {
                HasCustomUsernameTint = false;
                UsernameColor = CloakColor.Default;
            }
        }
    }

    /// <summary>
    /// Bulk join snapshot sending all known players' cosmetics in a single reliable packet.
    /// </summary>
    public sealed class CosmeticsSnapshotPacket : IPacketData
    {
        public const byte CurrentProtocolVersion = 2;

        public bool IsReliable => true;
        public bool DropReliableDataIfNewerExists => false;

        public byte ProtocolVersion = CurrentProtocolVersion;
        public List<PlayerCosmeticsDeltaPacket> Entries { get; } = new();

        public bool IsValidVersion => ProtocolVersion == CurrentProtocolVersion;

        public void WriteData(IPacket packet)
        {
            packet.Write(ProtocolVersion);
            var count = (ushort)Math.Min(ushort.MaxValue, Entries.Count);
            packet.Write(count);
            for (var i = 0; i < count; i++)
                Entries[i].WriteData(packet);
        }

        public void ReadData(IPacket packet)
        {
            Entries.Clear();
            ProtocolVersion = packet.ReadByte();
            if (!IsValidVersion)
            {
                throw new InvalidDataException(
                    $"Unsupported CosmeticsSnapshotPacket protocol version {ProtocolVersion} (expected {CurrentProtocolVersion}).");
            }

            var count = packet.ReadUShort();
            for (var i = 0; i < count; i++)
            {
                var entry = new PlayerCosmeticsDeltaPacket();
                entry.ReadData(packet);
                Entries.Add(entry);
            }
        }
    }

    /// <summary>
    /// Server rules sent once on connect. Also acts as the deterministic server-ready handshake trigger.
    /// </summary>
    public sealed class ServerUsernameColorRulesPacket : IPacketData
    {
        public const byte CurrentProtocolVersion = 2;

        public bool IsReliable => true;
        public bool DropReliableDataIfNewerExists => true;

        public byte ProtocolVersion = CurrentProtocolVersion;
        public bool CustomUsernameColorsOverrideTeamColors;

        public bool IsValidVersion => ProtocolVersion == CurrentProtocolVersion;

        public void WriteData(IPacket packet)
        {
            packet.Write(ProtocolVersion);
            packet.Write(CustomUsernameColorsOverrideTeamColors);
        }

        public void ReadData(IPacket packet)
        {
            ProtocolVersion = packet.ReadByte();
            if (!IsValidVersion)
            {
                CustomUsernameColorsOverrideTeamColors = false;
                throw new InvalidDataException(
                    $"Unsupported ServerUsernameColorRulesPacket protocol version {ProtocolVersion} (expected {CurrentProtocolVersion}).");
            }

            CustomUsernameColorsOverrideTeamColors = packet.ReadBool();
        }
    }

    public static class PacketFactories
    {
        public static IPacketData InstantiateForServer(PacketId id, ILogger? logger = null) =>
            id switch
            {
                PacketId.CosmeticsDelta => new PlayerCosmeticsDeltaPacket(),
                PacketId.CosmeticsSnapshot => new CosmeticsSnapshotPacket(),
                PacketId.ServerUsernameColorRules => new ServerUsernameColorRulesPacket(),
                _ => RejectUnknownPacketId(logger, id, $"HornetCloakColor: unknown server packet id {(int)id}."),
            };

        public static IPacketData InstantiateForClient(PacketId id, ILogger? logger = null) =>
            id switch
            {
                PacketId.CosmeticsDelta => new PacketDataCollection<PlayerCosmeticsDeltaPacket>(),
                PacketId.CosmeticsSnapshot => new CosmeticsSnapshotPacket(),
                PacketId.ServerUsernameColorRules => new ServerUsernameColorRulesPacket(),
                _ => RejectUnknownPacketId(logger, id, $"HornetCloakColor: unknown client packet id {(int)id}."),
            };

        private static IPacketData RejectUnknownPacketId(ILogger? logger, PacketId id, string message)
        {
            if (logger != null)
                logger.Warn(message);
            else
                Console.Error.WriteLine($"[Warn : HornetCloakColor] {message}");
            throw new ArgumentOutOfRangeException(nameof(id), id, message);
        }
    }
}
