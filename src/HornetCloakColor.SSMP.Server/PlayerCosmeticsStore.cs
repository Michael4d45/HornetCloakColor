using System;
using System.Collections.Generic;
using HornetCloakColor.Shared;

namespace HornetCloakColor.SSMP.Server
{
    /// <summary>
    /// Thread-safe, atomic authoritative server-side cosmetics store.
    /// <list type="bullet">
    ///   <item>Tracks per-player outbound client sequence numbers to drop delayed UDP retransmissions.</item>
    ///   <item>Assigns a store-wide monotonic server revision (never reset on player disconnect) so
    ///         reused player IDs and delayed collection resends cannot overwrite newer visuals.</item>
    ///   <item>Snapshots always include both <see cref="CosmeticsFlags.HasCloak"/> and
    ///         <see cref="CosmeticsFlags.HasUsername"/> so disabled username resets are authoritative.</item>
    /// </list>
    /// </summary>
    public sealed class PlayerCosmeticsStore
    {
        private struct PlayerState
        {
            public uint LastClientSeq;
            public uint ServerRevision;
            public bool HasCloak;
            public CloakNetAppearance Cloak;
            public bool HasUsernameTint;
            public CloakColor UsernameColor;
        }

        private readonly object _gate = new();
        private readonly Dictionary<ushort, PlayerState> _byPlayer = new();
        private uint _nextServerRevision;

        /// <summary>
        /// Applies an incoming delta atomically. Returns <c>false</c> if the player is no longer connected
        /// or if <paramref name="incoming"/> carries a stale client sequence number.
        /// </summary>
        public bool TryApplyDelta(
            ushort playerId,
            PlayerCosmeticsDeltaPacket incoming,
            out PlayerCosmeticsDeltaPacket authoritative,
            Func<ushort, bool>? isPlayerConnected = null)
        {
            var sanitizedFlags = incoming.Flags & CosmeticsFlags.AllKnown;
            if (sanitizedFlags == CosmeticsFlags.None)
            {
                authoritative = null!;
                return false;
            }

            lock (_gate)
            {
                if (isPlayerConnected != null && !isPlayerConnected(playerId))
                {
                    authoritative = null!;
                    return false;
                }

                _byPlayer.TryGetValue(playerId, out var state);

                // Reject delayed/retransmitted client updates carrying an older client sequence number.
                if (incoming.Revision != 0 && incoming.Revision <= state.LastClientSeq)
                {
                    authoritative = null!;
                    return false;
                }

                if (incoming.Revision != 0)
                    state.LastClientSeq = incoming.Revision;

                state.ServerRevision = ++_nextServerRevision;

                if ((sanitizedFlags & CosmeticsFlags.HasCloak) != 0)
                {
                    state.HasCloak = true;
                    state.Cloak = incoming.Cloak;
                }

                if ((sanitizedFlags & CosmeticsFlags.HasUsername) != 0)
                {
                    state.HasUsernameTint = incoming.HasCustomUsernameTint;
                    state.UsernameColor = incoming.HasCustomUsernameTint
                        ? incoming.UsernameColor
                        : CloakColor.Default;
                }

                _byPlayer[playerId] = state;

                authoritative = new PlayerCosmeticsDeltaPacket
                {
                    ProtocolVersion = PlayerCosmeticsDeltaPacket.CurrentProtocolVersion,
                    PlayerId = playerId,
                    Revision = state.ServerRevision,
                    Flags = sanitizedFlags,
                    Cloak = incoming.Cloak,
                    HasCustomUsernameTint = incoming.HasCustomUsernameTint,
                    UsernameColor = incoming.HasCustomUsernameTint ? incoming.UsernameColor : CloakColor.Default,
                };
                return true;
            }
        }

        public CosmeticsSnapshotPacket BuildSnapshotExcluding(ushort recipientId)
        {
            var snapshot = new CosmeticsSnapshotPacket();
            lock (_gate)
            {
                foreach (var kvp in _byPlayer)
                {
                    if (kvp.Key == recipientId) continue;

                    var state = kvp.Value;
                    var flags = CosmeticsFlags.HasUsername;
                    if (state.HasCloak) flags |= CosmeticsFlags.HasCloak;

                    snapshot.Entries.Add(new PlayerCosmeticsDeltaPacket
                    {
                        ProtocolVersion = PlayerCosmeticsDeltaPacket.CurrentProtocolVersion,
                        PlayerId = kvp.Key,
                        Revision = state.ServerRevision,
                        Flags = flags,
                        Cloak = state.Cloak,
                        HasCustomUsernameTint = state.HasUsernameTint,
                        UsernameColor = state.UsernameColor,
                    });
                }
            }

            return snapshot;
        }

        public void RemovePlayer(ushort playerId)
        {
            lock (_gate)
            {
                _byPlayer.Remove(playerId);
            }
        }

        public void Clear()
        {
            lock (_gate)
            {
                _byPlayer.Clear();
                _nextServerRevision = 0;
            }
        }
    }
}
