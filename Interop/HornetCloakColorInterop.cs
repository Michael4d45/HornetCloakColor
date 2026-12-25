using System;
using System.Collections.Generic;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Interop
{
    /// <summary>
    /// Hooks for other mods (e.g. SSMP Essentials). Subscribe via priority-ordered
    /// <see cref="RegisterCloakModifier"/> / <see cref="RegisterUsernameModifier"/> (returns <see cref="IDisposable"/>)
    /// or the legacy C# events. Call <see cref="RequestRefresh"/> whenever your mod's dynamic state changes.
    /// </summary>
    public static class HornetCloakColorInterop
    {
        private sealed class ModifierEntry<TDelegate>
        {
            public readonly int Priority;
            public readonly long Order;
            public readonly TDelegate Callback;

            public ModifierEntry(int priority, long order, TDelegate callback)
            {
                Priority = priority;
                Order = order;
                Callback = callback;
            }
        }

        private sealed class Subscription : IDisposable
        {
            private Action? _unsubscribe;
            public Subscription(Action unsubscribe) => _unsubscribe = unsubscribe;
            public void Dispose()
            {
                var action = _unsubscribe;
                _unsubscribe = null;
                action?.Invoke();
            }
        }

        private static readonly object Gate = new();
        private static readonly List<ModifierEntry<Func<CloakColor, CloakColor>>> CloakModifiers = new();
        private static readonly List<ModifierEntry<Func<UsernameTintContext, Color?>>> UsernameModifiers = new();
        private static volatile Func<CloakColor, CloakColor>[] _cloakSnapshot = Array.Empty<Func<CloakColor, CloakColor>>();
        private static volatile Func<UsernameTintContext, Color?>[] _usernameSnapshot = Array.Empty<Func<UsernameTintContext, Color?>>();
        private static long _nextOrder;

        /// <summary>
        /// Fired for the local player's cloak color after config presets are resolved and before apply + network send.
        /// Prefer <see cref="RegisterCloakModifier"/> for deterministic priority ordering and disposal.
        /// </summary>
        public static event Func<CloakColor, CloakColor>? ModifyLocalCloakColorBeforeApply;

        /// <summary>
        /// Fired when computing the local player's username tint (multiplayer). Return a color to force it, or null to keep the mod's proposal.
        /// </summary>
        public static event Func<UsernameTintContext, Color?>? ResolveLocalUsernameTint;

        /// <summary>
        /// Fired when applying a remote player's synced username tint. Return a color to force it, or null to keep the mod's proposal.
        /// </summary>
        public static event Func<UsernameTintContext, Color?>? ResolveRemoteUsernameTint;

        /// <summary>
        /// Registers a cloak color modifier executed in ascending <paramref name="priority"/> order
        /// (higher priority runs later and can override lower-priority modifiers).
        /// Dispose the returned handle to unregister.
        /// </summary>
        public static IDisposable RegisterCloakModifier(int priority, Func<CloakColor, CloakColor> modifier) =>
            RegisterModifier(
                CloakModifiers,
                priority,
                modifier,
                descendingPriority: false,
                s => _cloakSnapshot = s);

        /// <summary>
        /// Registers a username tint resolver evaluated in descending <paramref name="priority"/> order
        /// (first non-null result wins). Applies to both local and remote contexts (inspect <see cref="UsernameTintContext.IsLocalPlayer"/>).
        /// </summary>
        public static IDisposable RegisterUsernameModifier(int priority, Func<UsernameTintContext, Color?> resolver) =>
            RegisterModifier(
                UsernameModifiers,
                priority,
                resolver,
                descendingPriority: true,
                s => _usernameSnapshot = s);

        private static IDisposable RegisterModifier<TDelegate>(
            List<ModifierEntry<TDelegate>> list,
            int priority,
            TDelegate callback,
            bool descendingPriority,
            Action<TDelegate[]> setSnapshot)
        {
            if (callback == null) throw new ArgumentNullException(nameof(callback));

            static TDelegate[] BuildSnapshot(List<ModifierEntry<TDelegate>> entries)
            {
                if (entries.Count == 0) return Array.Empty<TDelegate>();
                var arr = new TDelegate[entries.Count];
                for (var i = 0; i < entries.Count; i++)
                    arr[i] = entries[i].Callback;
                return arr;
            }

            ModifierEntry<TDelegate> entry;
            lock (Gate)
            {
                entry = new ModifierEntry<TDelegate>(priority, ++_nextOrder, callback);
                list.Add(entry);
                list.Sort((a, b) =>
                {
                    var cmp = descendingPriority ? b.Priority.CompareTo(a.Priority) : a.Priority.CompareTo(b.Priority);
                    return cmp != 0 ? cmp : a.Order.CompareTo(b.Order);
                });
                setSnapshot(BuildSnapshot(list));
            }

            return new Subscription(() =>
            {
                lock (Gate)
                {
                    if (list.Remove(entry))
                        setSnapshot(BuildSnapshot(list));
                }
            });
        }

        /// <summary>
        /// Re-evaluates all modifiers and immediately re-applies local cloak, map icon, username visual, and SSMP sync.
        /// </summary>
        public static void RequestRefresh() =>
            HornetCloakColorPlugin.Instance?.RefreshFromInterop();

        public static CloakColor ApplyCloakColorModifiers(CloakColor color)
        {
            var c = color;
            var snapshot = _cloakSnapshot;
            for (var i = 0; i < snapshot.Length; i++)
            {
                try
                {
                    c = snapshot[i](c);
                }
                catch (Exception ex)
                {
                    Log.Warn($"HornetCloakColorInterop: cloak modifier threw ({ex.GetType().Name}: {ex.Message}).");
                }
            }

            var legacy = ModifyLocalCloakColorBeforeApply;
            if (legacy != null)
            {
                foreach (var handler in legacy.GetInvocationList())
                {
                    try
                    {
                        c = ((Func<CloakColor, CloakColor>)handler)(c);
                    }
                    catch (Exception ex)
                    {
                        Log.Warn($"HornetCloakColorInterop: legacy cloak modifier threw ({ex.GetType().Name}: {ex.Message}).");
                    }
                }
            }

            return c;
        }

        internal static Color? InvokeLocalUsernameInterop(in UsernameTintContext ctx) =>
            InvokeUsernameChain(ResolveLocalUsernameTint, ctx);

        internal static Color? InvokeRemoteUsernameInterop(in UsernameTintContext ctx) =>
            InvokeUsernameChain(ResolveRemoteUsernameTint, ctx);

        private static Color? InvokeUsernameChain(
            Func<UsernameTintContext, Color?>? legacyChain,
            in UsernameTintContext ctx)
        {
            var snapshot = _usernameSnapshot;
            for (var i = 0; i < snapshot.Length; i++)
            {
                try
                {
                    var r = snapshot[i](ctx);
                    if (r.HasValue) return r;
                }
                catch (Exception ex)
                {
                    Log.Warn($"HornetCloakColorInterop: username modifier threw ({ex.GetType().Name}: {ex.Message}).");
                }
            }

            if (legacyChain != null)
            {
                foreach (var handler in legacyChain.GetInvocationList())
                {
                    try
                    {
                        var r = ((Func<UsernameTintContext, Color?>)handler)(ctx);
                        if (r.HasValue) return r;
                    }
                    catch (Exception ex)
                    {
                        Log.Warn($"HornetCloakColorInterop: legacy username modifier threw ({ex.GetType().Name}: {ex.Message}).");
                    }
                }
            }

            return null;
        }

        /// <summary>Local cloak RGB after config + modifiers.</summary>
        public static CloakColor GetLocalCloakColorAfterModifiers() =>
            HornetCloakColorPlugin.Instance?.ColorConfig?.EffectiveColor ?? CloakColor.Default;

        /// <summary>Last synced username tint for a remote player (white if none).</summary>
        public static CloakColor GetSyncedRemoteUsernameRgbOrDefault(ushort networkPlayerId) =>
            HornetCloakColorPlugin.Instance?.Ssmp?.GetRemoteUsernameTintOrNull(networkPlayerId) ?? CloakColor.Default;
    }

    /// <summary>
    /// Context for <see cref="HornetCloakColorInterop.RegisterUsernameModifier"/> / legacy username events.
    /// </summary>
    public readonly struct UsernameTintContext
    {
        public UsernameTintContext(
            bool isLocalPlayer,
            ushort networkPlayerId,
            int teamOrdinal,
            bool teamsEnabledOnServer,
            bool serverAllowsCustomUsernameOverTeam,
            Color proposedColor)
        {
            IsLocalPlayer = isLocalPlayer;
            NetworkPlayerId = networkPlayerId;
            TeamOrdinal = teamOrdinal;
            TeamsEnabledOnServer = teamsEnabledOnServer;
            ServerAllowsCustomUsernameOverTeam = serverAllowsCustomUsernameOverTeam;
            ProposedColor = proposedColor;
        }

        public bool IsLocalPlayer { get; }
        public ushort NetworkPlayerId { get; }
        public int TeamOrdinal { get; }
        public bool TeamsEnabledOnServer { get; }
        public bool ServerAllowsCustomUsernameOverTeam { get; }
        public Color ProposedColor { get; }
    }
}
