using System;
using System.Collections.Generic;
using HarmonyLib;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Narrow SpriteRenderer support for standalone Texture2D animation frames that have masks
    /// under <c>CloakMasks/Texture2D/&lt;texture-or-sprite&gt;.png</c>.
    /// </summary>
    [DefaultExecutionOrder(10000)]
    [DisallowMultipleComponent]
    internal sealed class CloakSpriteRendererTint : MonoBehaviour
    {
        private static readonly HashSet<CloakSpriteRendererTint> Instances = new();
        private static CloakAppearance _appearance = new(CloakColor.Default, 1f);

        private SpriteRenderer? _renderer;
        private Material? _originalMaterial;
        private Material? _clonedMaterial;
        private int _lastSpriteId;
        private int _lastMaterialId;
        private bool _applied;

        internal static void SetAppearance(CloakAppearance appearance)
        {
            if (!appearance.IsVanilla) MaskCache.WarmStandaloneFrames();
            _appearance = appearance;
            InvalidateAll();
        }

        internal static void InvalidateAll()
        {
            foreach (var inst in Instances)
            {
                if (inst != null) inst.ForceApply();
            }
        }

        /// <summary>
        /// Attach a lightweight watcher even if the current sprite has no mask. This is needed
        /// for SpriteRenderer animations whose first masked frame appears after scene load (Unity
        /// animations can update the native sprite without going through the C# property setter).
        /// No-mask states are memoized by sprite/material id, so watched static SpriteRenderers
        /// cost only a couple of integer comparisons per frame.
        /// </summary>
        internal static void Watch(SpriteRenderer renderer, Dictionary<int, bool>? slice = null)
        {
            if (renderer == null) return;
            if (!IsLikelyMaskCandidate(renderer, slice)) return;
            var comp = renderer.GetComponent<CloakSpriteRendererTint>();
            if (comp == null)
            {
                // OnEnable applies immediately on active objects and on first activation otherwise.
                renderer.gameObject.AddComponent<CloakSpriteRendererTint>();
            }
            else if (comp.isActiveAndEnabled)
            {
                comp.ApplyIfNeeded(force: false);
            }
        }

        /// <summary>
        /// Avoid attaching watchers to every inactive SpriteRenderer in the scene. A renderer is
        /// worth watching if the current frame already has a mask, or if its object/sprite/texture
        /// name points at one of the known standalone Texture2D-mask animation families.
        /// </summary>
        private static bool IsLikelyMaskCandidate(SpriteRenderer renderer, Dictionary<int, bool>? slice)
        {
            // Check object/renderer names first: inactive animated SpriteRenderers (e.g. diving-bell grab)
            // can start with sprite == null and later swap frames natively without hitting the C# setter.
            // Component.name already returns the GameObject name.
            if (MaskResolver.Index.MatchesTexture2DFamily(renderer.name)) return true;
            var sprite = renderer.sprite;
            if (sprite == null) return false;

            // Many scenery renderers share a Sprite. Only memoize its part of the
            // decision within a synchronous scan slice, never across animation frames.
            if (slice != null && slice.TryGetValue(sprite.GetInstanceID(), out var eligible))
                return eligible;

            var spriteName = sprite.name;
            var texture = sprite.texture;
            var textureName = texture == null ? null : texture.name;
            // Discovery only needs the index. Decoding here uploads inactive animation frames.
            if (CloakDebugConfig.DumpDiscoveredTextures)
                MaskCache.TryGetTexture2DMask(texture, spriteName, out _);
            var result = MaskResolver.Index.TryResolveTexture2DMaskPath(textureName, spriteName, out _)
                || MaskResolver.Index.MatchesTexture2DFamily(spriteName)
                || MaskResolver.Index.MatchesTexture2DFamily(textureName);
            if (slice != null) slice[sprite.GetInstanceID()] = result;
            return result;
        }

        private void Awake()
        {
            _renderer = GetComponent<SpriteRenderer>();
            Instances.Add(this);
        }

        private void OnEnable()
        {
            Instances.Add(this);
            ForceApply();
        }

        private void OnBecameVisible()
        {
            ForceApply();
        }

        private void OnDisable()
        {
            Instances.Remove(this);
            Restore();
        }

        private void OnDestroy()
        {
            Instances.Remove(this);
            Restore();
            if (_clonedMaterial != null)
            {
                Destroy(_clonedMaterial);
                _clonedMaterial = null;
            }
        }

        private void LateUpdate()
        {
            ApplyIfNeeded(force: false);
        }

        private void ForceApply()
        {
            _lastSpriteId = 0;
            _lastMaterialId = 0;
            ApplyIfNeeded(force: true);
        }

        private void ApplyIfNeeded(bool force)
        {
            _renderer ??= GetComponent<SpriteRenderer>();
            var renderer = _renderer;
            if (renderer == null || renderer.sprite == null) return;

            var sprite = renderer.sprite;
            var shared = renderer.sharedMaterial;
            if (shared == null) return;
            var spriteId = sprite.GetInstanceID();
            var materialId = shared.GetInstanceID();
            // Config changes and mask eviction call ForceApply on all active watchers.
            if (!force && _lastSpriteId == spriteId && _lastMaterialId == materialId)
                return;
            if (!shared.HasProperty(CloakShaderManager.MainTexId)) return;

            if (_appearance.IsVanilla
                || !MaskCache.TryGetTexture2DMask(sprite.texture, sprite.name, out var mask))
            {
                Restore();
                var currentShared = renderer.sharedMaterial;
                _lastSpriteId = spriteId;
                _lastMaterialId = currentShared != null ? currentShared.GetInstanceID() : materialId;
                return;
            }

            var shader = CloakShaderManager.Shader;
            if (shader == null) return;

            var sourceMat = ReferenceEquals(shared, _clonedMaterial) && _originalMaterial != null
                ? _originalMaterial
                : shared;
            var sourceChanged = !ReferenceEquals(sourceMat, _originalMaterial);
            _originalMaterial = sourceMat;

            if (_clonedMaterial == null || sourceChanged)
            {
                if (_clonedMaterial != null)
                    Destroy(_clonedMaterial);
                _clonedMaterial = new Material(sourceMat)
                {
                    name = $"{sourceMat.name} (CloakSpriteRecolor)",
                };
            }

            var tex = sprite.texture;
            if (_clonedMaterial.shader != shader)
                _clonedMaterial.shader = shader;
            if (tex != null && _clonedMaterial.mainTexture != tex)
                _clonedMaterial.mainTexture = tex;

            CloakMaterialApplier.ApplyCloakShaderProperties(_clonedMaterial, _appearance, mask);
            if (!ReferenceEquals(renderer.sharedMaterial, _clonedMaterial))
                renderer.sharedMaterial = _clonedMaterial;

            _lastSpriteId = spriteId;
            _lastMaterialId = _clonedMaterial.GetInstanceID();
            _applied = true;
        }

        private void Restore()
        {
            if (!_applied || _renderer == null) return;
            if (_originalMaterial != null && ReferenceEquals(_renderer.sharedMaterial, _clonedMaterial))
                _renderer.sharedMaterial = _originalMaterial;
            _applied = false;
        }
    }

    /// <summary>
    /// Hooks SpriteRenderer sprite changes so masked standalone Texture2D frames are tinted as
    /// soon as animation swaps to them.
    /// </summary>
    internal static class CloakSpriteRendererTintPatcher
    {
        private static bool _applied;

        internal static void Apply(Harmony harmony)
        {
            if (_applied) return;
            _applied = true;

            var setter = AccessTools.PropertySetter(typeof(SpriteRenderer), nameof(SpriteRenderer.sprite));
            if (setter == null)
            {
                Log.Warn("CloakSpriteRendererTintPatcher: SpriteRenderer.sprite setter not found; Texture2D SpriteRenderer tint disabled.");
                return;
            }

            harmony.Patch(
                setter,
                postfix: new HarmonyMethod(AccessTools.Method(typeof(CloakSpriteRendererTintPatcher), nameof(SpriteRenderer_SetSprite_Postfix))));
            Log.Info("Hooked SpriteRenderer.sprite setter for Texture2D mask tint.");
        }

        private static void SpriteRenderer_SetSprite_Postfix(SpriteRenderer __instance)
        {
            try
            {
                CloakSpriteRendererTint.Watch(__instance);
            }
            catch (Exception ex)
            {
                Log.Warn($"CloakSpriteRendererTintPatcher: postfix failed: {ex.Message}");
            }
        }
    }
}
