using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
using HornetCloakColor.Shared;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// Event-driven scene coordinator for orphan Hornet sprites (steam-vent recoil, item-get pose,
    /// <c>Knight Spike Death(Clone)</c>, diving-bell <see cref="SpriteRenderer"/>s) and post-scan
    /// eviction of transient masks.
    ///
    /// <para>
    /// Discovery runs via <see cref="CloakTk2dHarmonyPatcher"/> (<c>Awake</c> + <c>UpdateMaterial</c>)
    /// plus a single budget-sliced scan on <see cref="SceneManager.activeSceneChanged"/> for pre-placed
    /// inactive <see cref="SpriteRenderer"/>s — no periodic <c>FindObjectsByType</c> polling.
    /// </para>
    /// </summary>
    [DefaultExecutionOrder(10000)]
    [DisallowMultipleComponent]
    internal class CloakSceneScanner : MonoBehaviour
    {
        public static CloakSceneScanner? Instance { get; private set; }

        private const double SceneScanBudgetMs = 1.5;

        private readonly CloakRendererRegistry _renderers = new();

        private readonly Dictionary<int, bool> _spriteCandidates = new();
        private readonly HashSet<int> _loggedTextureIds = new();
        private readonly HashSet<int> _loggedRendererIds = new();

        private bool _useMasks;
        private Coroutine? _preparation;
        private bool _pendingSceneScan = true;
        private Coroutine? _scanCo;

        public static void EnsureCreated()
        {
            if (Instance != null) return;
            var go = new GameObject("HornetCloakColorSceneScanner");
            DontDestroyOnLoad(go);
            Instance = go.AddComponent<CloakSceneScanner>();
        }

        public static void SetAppearance(CloakAppearance appearance)
        {
            EnsureCreated();
            Instance!._useMasks = !appearance.IsVanilla;
            Instance._renderers.Configure(appearance);
        }

        private void OnEnable()
        {
            GameManager.SceneTransitionBegan += OnTransition;
            SceneManager.activeSceneChanged += OnActiveSceneChanged;
        }

        private void OnDisable()
        {
            GameManager.SceneTransitionBegan -= OnTransition;
            CancelPreparation();
            SceneManager.activeSceneChanged -= OnActiveSceneChanged;
        }

        private void OnDestroy()
        {
            _renderers.Dispose();
        }

        private void CancelPreparation()
        {
            if (_preparation != null) StopCoroutine(_preparation);
            _preparation = null;
        }

        private void OnTransition(SceneLoad load)
        {
            CancelPreparation();
            if (_useMasks && load.TargetSceneName == "Cradle_03")
                _preparation = StartCoroutine(PrepareBossAtlases());
        }

        // These two masks are used immediately by the Cradle's incoming sprites.
        // A direct room load or an early activation still falls back to normal demand loading.
        private IEnumerator PrepareBossAtlases()
        {
            yield return null;
            if (_useMasks) MaskCache.PrepareAtlas("Silk Boss Cln", "atlas1");
            yield return null;
            if (_useMasks) MaskCache.PrepareAtlas("Silk Boss Cln", "atlas0");
            _preparation = null;
        }

        private void OnActiveSceneChanged(Scene from, Scene to)
        {
            CancelPreparation();
            MaskCache.OnActiveSceneChanged();
            _pendingSceneScan = true;

            if (_scanCo != null)
            {
                StopCoroutine(_scanCo);
                _scanCo = null;
            }

            CloakRendererRegistry.InvalidateAll();
            _loggedTextureIds.Clear();
            _loggedRendererIds.Clear();
        }

        private void LateUpdate()
        {
            _renderers.Prune();

            if (_pendingSceneScan && _scanCo == null)
            {
                _pendingSceneScan = false;
                _scanCo = StartCoroutine(OneShotSceneScanCo());
            }

            _renderers.ApplyAll();
        }

        internal static void EnrollDetached(MeshRenderer renderer)
        {
            if (Instance == null || Instance._renderers.Owns(renderer)) return;
            var sprite = CloakMaterialApplier.ResolveTk2dSprite(renderer);
            if (sprite != null && Instance.TryEvaluateScannerEligibility(renderer, sprite, out _))
                Instance._renderers.Register(renderer, sprite);
        }

        /// <summary>
        /// Called from <see cref="CloakTk2dHarmonyPatcher"/> on sprite spawn or material/color updates.
        /// Enrolls eligible orphan sprites immediately and applies tint on the same frame.
        /// </summary>
        internal static void OnTk2dSpriteUpdated(tk2dBaseSprite sprite)
        {
            if (Instance == null || sprite == null)
                return;

            Instance.TryEnrollEligible(sprite, source: "Tk2dHook");
        }

        private bool TryEvaluateScannerEligibility(
            MeshRenderer renderer,
            tk2dBaseSprite sprite,
            out bool wouldLogMissingMask)
        {
            wouldLogMissingMask = false;

            if (renderer == null || sprite == null) return false;

            var collection = sprite.Collection;
            var collectionName = collection != null ? collection.name : null;
            if (!CloakDebugConfig.DumpDiscoveredTextures && !CloakDebugConfig.DebugLogging
                && !MaskResolver.Index.HasCollection(collectionName)) return false;

            var shared = renderer.sharedMaterial;
            if (shared == null || !shared.HasProperty(CloakShaderManager.MainTexId)) return false;

            var tex = shared.mainTexture;
            if (tex == null) return false;

            var materialName = shared.name;
            if (MaskCache.IsMaskConfirmedAbsentForBinding(tex, collectionName, materialName)) return false;
            if (IsUnderSsmpPlayerContainer(renderer.transform)) return false;
            // SilentInstance can discover a partially initialized hero and synchronously
            // raise OnHeroInstanceSet from tk2d.Awake, before SSMP can read the hero FSMs.
            if (renderer.GetComponentInParent<HeroController>(includeInactive: true) != null) return false;
            if (renderer.GetComponentInParent<CloakRecolor>() != null) return false;
            if (IsCompassIcon(renderer.transform)) return false;

            // Enroll inactive candidates for later preset changes without uploading their masks.
            if (!_useMasks && !CloakDebugConfig.DumpDiscoveredTextures)
            {
                wouldLogMissingMask = !MaskResolver.Index.TryResolveTk2dMaskPath(
                    collectionName, tex.name, materialName, out _);
                return !wouldLogMissingMask;
            }

            if (MaskCache.TryGetMaskForMainTexture(tex, collectionName, out _, materialName))
                return true;

            wouldLogMissingMask = true;
            return false;
        }

        private void TryEnrollEligible(tk2dBaseSprite sprite, string source)
        {
            var renderer = sprite.GetComponent<MeshRenderer>();
            if (renderer == null) return;
            if (_renderers.Owns(renderer))
            {
                _renderers.Register(renderer, sprite);
                return;
            }

            if (!TryEvaluateScannerEligibility(renderer, sprite, out var wouldLogMissingMask))
            {
                if (wouldLogMissingMask)
                    MaybeLogIgnoredTexture(renderer, sprite);
                return;
            }

            _renderers.Register(renderer, sprite);

            if (CloakDebugConfig.DebugLogging && _loggedRendererIds.Add(renderer.GetInstanceID()))
            {
                var tex = renderer.sharedMaterial != null ? renderer.sharedMaterial.mainTexture : null;
                var texName = tex != null ? tex.name : "(null)";
                var texId = tex != null ? tex.GetInstanceID() : 0;
                var collectionName = sprite.Collection != null ? (sprite.Collection.name ?? string.Empty) : string.Empty;
                Log.Info($"[Scanner/{source}] Tinting masked orphan renderer '{FormatTransformPath(renderer.transform)}' " +
                         $"(tex={texName}, collection='{collectionName}', id={texId})");
            }
        }

        private void MaybeLogIgnoredTexture(MeshRenderer renderer, tk2dBaseSprite sprite)
        {
            if (!CloakDebugConfig.DebugLogging) return;
            var shared = renderer.sharedMaterial;
            if (shared == null || !shared.HasProperty(CloakShaderManager.MainTexId)) return;
            var tex = shared.mainTexture;
            if (tex == null || !_loggedTextureIds.Add(tex.GetInstanceID())) return;

            var collectionName = sprite.Collection != null ? (sprite.Collection.name ?? string.Empty) : string.Empty;
            Log.Info($"[Scanner] Ignored texture (no CloakMasks PNG): {tex.name} " +
                     $"(id={tex.GetInstanceID()}) on '{FormatTransformPath(renderer.transform)}' " +
                     $"(collection='{collectionName}')");
        }

        /// <summary>
        /// One-shot budget-sliced scan run once per scene load to enroll pre-placed inactive
        /// <see cref="SpriteRenderer"/>s (e.g. diving-bell grab) and any tk2d sprites already alive
        /// before hooks ran. Runtime spawns and material swaps are handled directly by Harmony hooks.
        /// </summary>
        private IEnumerator OneShotSceneScanCo()
        {
            var sw = Stopwatch.StartNew();

            ScannerProfile.Begin(ScannerProfile.Phase.FindUnity);
            var spriteRenderers = FindObjectsByType<SpriteRenderer>(
                FindObjectsInactive.Include,
                FindObjectsSortMode.None);
            ScannerProfile.End(ScannerProfile.Phase.FindUnity);
            if (spriteRenderers != null)
            {
                var slice = CloakDebugConfig.DumpDiscoveredTextures ? null : _spriteCandidates;
                slice?.Clear();
                foreach (var sr in spriteRenderers)
                {
                    ScannerProfile.Begin(ScannerProfile.Phase.WatchUnity);
                    if (sr != null)
                        CloakSpriteRendererTint.Watch(sr, slice);
                    ScannerProfile.End(ScannerProfile.Phase.WatchUnity);

                    if (sw.Elapsed.TotalMilliseconds > SceneScanBudgetMs)
                    {
                        slice?.Clear();
                        yield return null;
                        sw.Restart();
                    }
                }
            }

            yield return null;

            ScannerProfile.Begin(ScannerProfile.Phase.FindTk2d);
            var sprites = FindObjectsByType<tk2dBaseSprite>(FindObjectsSortMode.None);
            ScannerProfile.End(ScannerProfile.Phase.FindTk2d);
            if (sprites != null)
            {
                foreach (var sprite in sprites)
                {
                    ScannerProfile.Begin(ScannerProfile.Phase.EnrollTk2d);
                    if (sprite != null)
                        TryEnrollEligible(sprite, source: "SceneLoad");
                    ScannerProfile.End(ScannerProfile.Phase.EnrollTk2d);

                    if (sw.Elapsed.TotalMilliseconds > SceneScanBudgetMs)
                    {
                        yield return null;
                        sw.Restart();
                    }
                }
            }

            // Additive transitions can Awake incoming sprites before activeSceneChanged
            // and unload the old room before LateUpdate. Allow live bindings to refresh
            // their generation before retiring the old room's masks.
            _scanCo = null;
            ScannerProfile.Begin(ScannerProfile.Phase.Evict);
            MaskCache.EvictTransientMasks();
            ScannerProfile.End(ScannerProfile.Phase.Evict);
            ScannerProfile.Report();
        }

        private static bool IsCompassIcon(Transform t) =>
            t != null && t.name.StartsWith("Compass Icon", StringComparison.Ordinal);

        private static bool IsUnderSsmpPlayerContainer(Transform t)
        {
            for (var p = t; p != null; p = p.parent)
            {
                if (p.name.StartsWith(SsmpSceneNames.PlayerContainerPrefix, StringComparison.Ordinal))
                    return true;
            }

            return false;
        }

        internal static string FormatTransformPath(Transform? t)
        {
            if (t == null) return "(null)";
            var sb = new StringBuilder();
            while (t != null)
            {
                if (sb.Length > 0) sb.Insert(0, '/');
                sb.Insert(0, t.name);
                t = t.parent;
            }
            return sb.ToString();
        }
    }
}
