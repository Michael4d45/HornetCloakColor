using System;
using System.Collections.Generic;
using HornetCloakColor.Shared;

namespace HornetCloakColor.Protocol
{
    public enum CloakApplyIntent : byte
    {
        RestoreVanilla = 0,
        ApplyCloakShader,
    }

    /// <summary>
    /// Pure per-owner pool mapping <c>(sourceMaterial, maskKey)</c> to a reusable cloned material so
    /// tk2d animation atlas swaps reuse existing clones instead of leaking native materials.
    /// </summary>
    public sealed class CloakMaterialPool<TMat> where TMat : class
    {
        private readonly struct PoolKey : IEquatable<PoolKey>
        {
            public readonly TMat Source;
            public readonly int MaskKey;

            public PoolKey(TMat source, int maskKey)
            {
                Source = source;
                MaskKey = maskKey;
            }

            public bool Equals(PoolKey other) =>
                ReferenceEquals(Source, other.Source) && MaskKey == other.MaskKey;

            public override bool Equals(object? obj) => obj is PoolKey other && Equals(other);

            public override int GetHashCode() =>
                unchecked((System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(Source) * 397) ^ MaskKey);
        }

        private sealed class ReferenceComparer : IEqualityComparer<TMat>
        {
            public static readonly ReferenceComparer Instance = new();
            public bool Equals(TMat? x, TMat? y) => ReferenceEquals(x, y);
            public int GetHashCode(TMat obj) => System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(obj);
        }

        private readonly Dictionary<PoolKey, TMat> _clonesByKey = new();
        private readonly Dictionary<TMat, TMat> _sourceByClone = new(ReferenceComparer.Instance);

        public int Count => _clonesByKey.Count;

        public static CloakApplyIntent DecideIntent(CloakColor color, bool hasCloakShader, bool hasMask)
        {
            return !color.Equals(CloakColor.Default) && hasCloakShader && hasMask
                ? CloakApplyIntent.ApplyCloakShader
                : CloakApplyIntent.RestoreVanilla;
        }

        public bool TryGetSourceMaterial(TMat material, out TMat source) =>
            _sourceByClone.TryGetValue(material, out source!);

        public TMat GetOrCreateClone(
            TMat source,
            int maskKey,
            Func<TMat, TMat> createClone,
            Func<TMat, bool>? isAlive = null)
        {
            var key = new PoolKey(source, maskKey);
            if (_clonesByKey.TryGetValue(key, out var existing))
            {
                if (isAlive == null || isAlive(existing))
                    return existing;

                _clonesByKey.Remove(key);
                _sourceByClone.Remove(existing);
            }

            var clone = createClone(source);
            _clonesByKey[key] = clone;
            _sourceByClone[clone] = source;
            return clone;
        }

        public void PruneDead(Func<TMat, bool> isAlive, Action<TMat> destroy)
        {
            if (_clonesByKey.Count == 0)
                return;

            List<PoolKey>? deadKeys = null;
            foreach (var kvp in _clonesByKey)
            {
                if (!isAlive(kvp.Key.Source) || !isAlive(kvp.Value))
                    (deadKeys ??= new List<PoolKey>()).Add(kvp.Key);
            }

            if (deadKeys == null)
                return;

            for (var i = 0; i < deadKeys.Count; i++)
            {
                if (_clonesByKey.Remove(deadKeys[i], out var clone))
                {
                    _sourceByClone.Remove(clone);
                    if (isAlive(clone))
                        destroy(clone);
                }
            }
        }

        public void DestroyAll(Action<TMat> destroy, Func<TMat, bool>? isAlive = null)
        {
            if (_clonesByKey.Count == 0)
                return;

            foreach (var clone in _clonesByKey.Values)
            {
                if (isAlive == null || isAlive(clone))
                    destroy(clone);
            }

            _clonesByKey.Clear();
            _sourceByClone.Clear();
        }
    }

    /// <summary>
    /// Generation tracker ensuring overlapping remote reapply schedules never overwrite newer cosmetics.
    /// </summary>
    public sealed class RemoteReapplyTracker
    {
        private readonly struct State
        {
            public readonly int Generation;
            public readonly CloakNetAppearance Appearance;

            public State(int generation, CloakNetAppearance appearance)
            {
                Generation = generation;
                Appearance = appearance;
            }
        }

        private readonly Dictionary<int, State> _byTargetId = new();

        // Never reuse the previous token when a pooled body is cancelled and rescheduled.
        private int _generation;

        public void Cancel(int targetId) => _byTargetId.Remove(targetId);

        public int Register(int targetId, CloakNetAppearance appearance)
        {
            var nextGen = unchecked(++_generation);
            _byTargetId[targetId] = new State(nextGen, appearance);
            return nextGen;
        }

        public bool TryGetCurrent(int targetId, int expectedGeneration, out CloakNetAppearance appearance)
        {
            if (_byTargetId.TryGetValue(targetId, out var state) && state.Generation == expectedGeneration)
            {
                appearance = state.Appearance;
                return true;
            }

            appearance = default;
            return false;
        }

        public void Complete(int targetId, int expectedGeneration)
        {
            if (_byTargetId.TryGetValue(targetId, out var state) && state.Generation == expectedGeneration)
                _byTargetId.Remove(targetId);
        }

        public void Clear() => _byTargetId.Clear();
    }
}
