using System.Collections.Generic;
using System.Runtime.CompilerServices;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>One owner per mesh, one clone pool per appearance source (scene or player).</summary>
    internal sealed class CloakRendererRegistry
    {
        private sealed class Binding
        {
            internal readonly MeshRenderer Renderer;
            internal readonly CloakRendererRegistry Owner;
            internal tk2dBaseSprite? Sprite;
            internal UnityEngine.Object? Collection;
            internal int Slot;
            internal int Seen;
            internal Material? Applied;
            internal Material? Source;
            internal Texture? Texture;
            internal bool Applying;
            internal int Revision;

            internal Binding(MeshRenderer renderer, CloakRendererRegistry owner, int slot)
            {
                Renderer = renderer;
                Owner = owner;
                Slot = slot;
            }
        }

        private sealed class ReferenceComparer : IEqualityComparer<MeshRenderer>
        {
            public static readonly ReferenceComparer Instance = new();
            public bool Equals(MeshRenderer? x, MeshRenderer? y) => ReferenceEquals(x, y);
            public int GetHashCode(MeshRenderer obj) => RuntimeHelpers.GetHashCode(obj);
        }

        private static readonly Dictionary<MeshRenderer, Binding> Owners = new(ReferenceComparer.Instance);
        private readonly List<Binding> _bindings = new();
        private readonly CloakMaterialPool<Material> _pool = new();
        private int _scan;
        private static int _revision;
        private CloakAppearance _appearance = new(CloakColor.Default, 1f);

        internal static void InvalidateAll() => _revision++;

        internal void Configure(CloakAppearance appearance)
        {
            _appearance = appearance;
            foreach (var binding in _bindings)
                binding.Applied = null;
        }

        internal bool Owns(MeshRenderer renderer) =>
            Owners.TryGetValue(renderer, out var binding) && binding.Owner == this;

        internal void Register(MeshRenderer renderer, tk2dBaseSprite? sprite = null)
        {
            if (renderer == null) return;
            if (Owners.TryGetValue(renderer, out var binding) && binding.Owner != this)
            {
                binding.Owner.Release(binding);
                binding = null;
            }

            if (binding == null)
            {
                binding = new Binding(renderer, this, _bindings.Count);
                Owners.Add(renderer, binding);
                _bindings.Add(binding);
            }
            binding.Seen = _scan;
            if (sprite == null) return;
            // A collection switch can reuse the same material and atlas.
            var collection = sprite.Collection;
            if (!ReferenceEquals(binding.Sprite, sprite) || !ReferenceEquals(binding.Collection, collection))
            {
                binding.Sprite = sprite;
                binding.Collection = collection;
                binding.Applied = null;
            }
            Apply(binding);
        }

        // Reconcile a hierarchy without discarding the unchanged renderers' material state.
        internal void BeginScan() => _scan++;

        internal void EndScan()
        {
            for (var i = _bindings.Count - 1; i >= 0; --i)
                if (_bindings[i].Seen != _scan)
                {
                    var renderer = _bindings[i].Renderer;
                    Release(_bindings[i]);
                    if (renderer != null)
                        CloakSceneScanner.EnrollDetached(renderer);
                }
        }

        internal void ApplyAll()
        {
            for (var i = _bindings.Count - 1; i >= 0; --i)
            {
                var binding = _bindings[i];
                if (binding.Renderer == null)
                    Release(binding);
                else
                    Apply(binding);
            }
        }

        private void Apply(Binding binding)
        {
            // Guard against synchronous tk2d callbacks while rebinding.
            if (binding.Applying) return;
            var material = binding.Renderer.sharedMaterial;
            if (material == null)
            {
                binding.Applied = null;
                return;
            }
            // tk2d can replace the material, while SSMP can edit the texture in place.
            // A destroyed Unity object compares equal to null but still needs rebinding.
            if (binding.Revision == _revision && ReferenceEquals(material, binding.Applied)
                && (binding.Source is null || (binding.Source != null &&
                    ReferenceEquals(binding.Source.mainTexture, binding.Texture)))
                && (binding.Sprite is null || (binding.Sprite != null &&
                    ReferenceEquals(binding.Sprite.Collection, binding.Collection))))
                return;

            binding.Applying = true;
            try
            {
                if (binding.Sprite == null)
                    binding.Sprite = CloakMaterialApplier.ResolveTk2dSprite(binding.Renderer);
                binding.Collection = binding.Sprite != null ? binding.Sprite.Collection : null;
                binding.Applied = CloakMaterialApplier.Apply(binding.Renderer, binding.Sprite,
                    material, _appearance, _pool, out binding.Source, out binding.Texture);
                binding.Revision = _revision;
            }
            finally
            {
                binding.Applying = false;
            }
        }

        private void Release(Binding binding)
        {
            var renderer = binding.Renderer;
            if (renderer != null)
            {
                var current = renderer.sharedMaterial;
                if (current != null && _pool.TryGetSourceMaterial(current, out var source) && source != null)
                    renderer.sharedMaterial = source;
            }

            Owners.Remove(renderer!);
            var last = _bindings[_bindings.Count - 1];
            last.Slot = binding.Slot;
            _bindings[binding.Slot] = last;
            _bindings.RemoveAt(_bindings.Count - 1);
        }

        internal void Prune() =>
            _pool.PruneDead(CloakMaterialApplier.IsMaterialAlive, CloakMaterialApplier.DestroyMaterial);

        internal void Dispose()
        {
            while (_bindings.Count != 0)
                Release(_bindings[_bindings.Count - 1]);
            _pool.DestroyAll(CloakMaterialApplier.DestroyMaterial, CloakMaterialApplier.IsMaterialAlive);
        }
    }
}
