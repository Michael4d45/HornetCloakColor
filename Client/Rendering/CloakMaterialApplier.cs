using System;
using System.Collections.Generic;
using System.Reflection;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using UnityEngine;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Shared per-renderer cloak shader and property binding. Used by
    /// both <see cref="CloakRecolor"/> (per-player hierarchy) and <see cref="CloakSceneScanner"/>
    /// (scene-wide mask pass).
    ///
    /// <para>
    /// Uses a caller-owned <see cref="CloakMaterialPool{TMat}"/> instead of <c>renderer.material</c>
    /// so tk2d animation atlas swaps (<c>atlas0 ↔ atlas1 ↔ atlas2 ↔ atlas3</c>) reuse pooled material
    /// clones instead of leaking a new native <see cref="Material"/> on every swap. Unmasked renderers
    /// and <see cref="CloakColor.Default"/> never clone materials and retain their vanilla shaders.
    /// </para>
    /// </summary>
    internal static class CloakMaterialApplier
    {
        /// <summary>
        /// tk2d usually puts <see cref="tk2dBaseSprite"/> on the same GameObject as the <see cref="MeshRenderer"/>.
        /// Some attack prefabs put the mesh on one child and the sprite on the parent or a <b>sibling</b> child;
        /// <see cref="UnityEngine.Component.GetComponentInParent{T}"/> alone does not see siblings, so we walk the
        /// parent's other children here. Mask lookup needs that sprite's <see cref="tk2dBaseSprite.Collection"/>.
        /// </summary>
        internal static tk2dBaseSprite? ResolveTk2dSprite(MeshRenderer renderer)
        {
            if (renderer == null) return null;

            var t = renderer.transform;
            var c = t.GetComponent<tk2dBaseSprite>();
            if (c != null) return c;

            if (t.parent != null)
            {
                var onParent = t.parent.GetComponent<tk2dBaseSprite>();
                if (onParent != null) return onParent;

                for (var i = 0; i < t.parent.childCount; i++)
                {
                    var child = t.parent.GetChild(i);
                    if (child == t) continue;

                    c = child.GetComponent<tk2dBaseSprite>();
                    if (c != null) return c;
                }
            }

            return t.GetComponentInParent<tk2dBaseSprite>();
        }

        // Return the final binding for the registry's fast path. A null result requests
        // another check (for example while a newly spawned atlas has no texture).
        internal static Material? Apply(MeshRenderer renderer, tk2dBaseSprite? sprite, Material current,
            CloakAppearance appearance, CloakMaterialPool<Material> pool, out Material? watchedSource, out Texture? watchedTexture)
        {
            watchedSource = null;
            watchedTexture = null;
            var source = pool.TryGetSourceMaterial(current, out var original) && original != null
                ? original : current;
            // SSMP can copy the local hero's tinted material into a new remote body.
            // A copy has no pool identity. Recover the same source tk2d would bind.
            if (source == current && sprite != null && source.shader != null &&
                source.shader == CloakShaderManager.Shader && sprite.Collection != null)
            {
                var originalMaterial = sprite.CurrentSprite?.materialInst;
                if (originalMaterial != null && originalMaterial.shader != source.shader)
                    source = originalMaterial;
            }
            if (!source.HasProperty(CloakShaderManager.MainTexId))
                return Bind(renderer, current, source);

            if (appearance.IsVanilla)
                return Bind(renderer, current, source);

            var shader = CloakShaderManager.Shader;
            var texture = source.mainTexture;
            Texture2D? mask = null;
            if (shader != null)
            {
                if (texture == null)
                {
                    Bind(renderer, current, source);
                    return null;
                }
                watchedSource = source;
                watchedTexture = texture;
                var collection = sprite != null && sprite.Collection != null ? sprite.Collection.name : null;
                var materialName = source.name;
                if (!MaskCache.TryGetMaskForMainTexture(texture, collection, out mask, materialName))
                {
                    mask = null;
                    // A skin can change the source texture without changing the material.
                    if (!MaskCache.IsMaskConfirmedAbsentForBinding(texture, collection, materialName))
                    {
                        Bind(renderer, current, source);
                        return null;
                    }
                }
            }

            var intent = CloakMaterialPool<Material>.DecideIntent(appearance.Color, shader != null, mask != null);
            if (intent == CloakApplyIntent.RestoreVanilla)
                return Bind(renderer, current, source);

            var key = MaskCache.GetStableMaskPoolKey(mask);
            var clone = pool.GetOrCreateClone(source, key, CreateCloakMaterialClone, IsMaterialAlive);
            var targetShader = shader;
            if (targetShader != null && clone.shader != targetShader)
                clone.shader = targetShader;
            if (texture != null && clone.mainTexture != texture)
                clone.mainTexture = texture;

            ApplyCloakShaderProperties(clone, appearance, mask!);

            return Bind(renderer, current, clone);
        }

        private static Material Bind(MeshRenderer renderer, Material current, Material target)
        {
            if (!ReferenceEquals(current, target))
                renderer.sharedMaterial = target;
            return target;
        }

        private static Material CreateCloakMaterialClone(Material source)
        {
            var clone = new Material(source)
            {
                // Preserve first token (e.g. "atlas0") so Patchwork MaterialSpritesheetStem keeps working.
                name = $"{source.name} (CloakRecolor)",
            };
            return clone;
        }

        internal static bool IsMaterialAlive(Material mat) => mat != null;

        internal static void DestroyMaterial(Material mat)
        {
            if (mat != null)
                UnityEngine.Object.Destroy(mat);
        }

        internal static void ApplyCloakShaderProperties(Material mat, CloakAppearance appearance, Texture2D mask)
        {
            // Keep sprite.vertex color as authored (attack flashes, tk2d animation). The fragment
            // shader multiplies by IN.color; stomping to white broke dash/hit presentation.

            if (appearance.IsVanilla)
            {
                mat.SetFloat(CloakShaderManager.StrengthId, 0f);
                mat.SetTexture(CloakShaderManager.CloakMaskTexId, mask);
                return;
            }

            appearance.Color.ToHSV(out var h, out var s, out var v);
            mat.SetFloat(CloakShaderManager.TargetHueId, h);
            mat.SetFloat(CloakShaderManager.TargetSatId, ColorMath.ComputeShaderTargetSat(s, appearance.Saturation));
            mat.SetFloat(CloakShaderManager.TargetValId, ColorMath.ComputeShaderTargetVal(v));
            mat.SetFloat(CloakShaderManager.StrengthId, 1f);
            mat.SetTexture(CloakShaderManager.CloakMaskTexId, mask);
        }

        private static readonly Dictionary<Type, FieldInfo?> MeshColorsFieldBySpriteType = new();

        private static Array? GetCachedMeshColorsArray(tk2dBaseSprite sprite)
        {
            var type = sprite.GetType();
            if (!MeshColorsFieldBySpriteType.TryGetValue(type, out var field))
            {
                for (var t = type; t != null && typeof(tk2dBaseSprite).IsAssignableFrom(t); t = t.BaseType)
                {
                    field = t.GetField("meshColors", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public | BindingFlags.DeclaredOnly);
                    if (field != null)
                        break;
                }
                MeshColorsFieldBySpriteType[type] = field;
            }

            return field?.GetValue(sprite) as Array;
        }

        /// <summary>
        /// tk2d sets <see cref="Mesh.colors"/> from <c>sprite.color</c> via its cached <c>meshColors</c>
        /// array. During some rebuild frames the mesh vertex count and cached <c>meshColors</c> length can
        /// disagree; Unity then logs "Mesh.colors is out of bounds". Skip the sprite write in that state
        /// without touching <see cref="Mesh.colors"/> (which allocates a managed array copy every call).
        /// </summary>
        internal static bool Tk2dSpriteVertexColorsSafeToMutate(tk2dBaseSprite sprite)
        {
            if (sprite == null) return false;
            var mf = sprite.GetComponent<MeshFilter>();
            var mesh = mf != null ? mf.sharedMesh : null;
            if (mesh == null) return false;
            var vc = mesh.vertexCount;
            if (vc <= 0) return false;
            var cols = GetCachedMeshColorsArray(sprite);
            if (cols != null && cols.Length > 0 && cols.Length != vc)
                return false;
            return true;
        }
    }
}
