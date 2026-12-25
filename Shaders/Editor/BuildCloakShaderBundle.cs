// Drop this file into a Unity 6000.0.50 project under Assets/Editor/ together with
// Assets/Shaders/CloakHueShift.shader.
//
// Interactive menu:
//     HornetCloakColor -> Build Shader Bundle (Windows / macOS / Linux)
//
// Headless CLI (bakes all supported targets into Build/{windows,linux,mac}/cloakshader.bundle):
//     Unity -batchmode -nographics -quit -projectPath <proj> \
//           -executeMethod HornetCloakColor.EditorTools.BuildCloakShaderBundle.BuildAllFromCli \
//           -cloakOutDir <repo>/Resources
#if UNITY_EDITOR
using System;
using System.IO;
using UnityEditor;
using UnityEngine;

namespace HornetCloakColor.EditorTools
{
    public static class BuildCloakShaderBundle
    {
        private const string CloakHueShiftPath = "Assets/Shaders/CloakHueShift.shader";
        private const string BundleName = "cloakshader.bundle";

        [MenuItem("HornetCloakColor/Build Shader Bundle (Windows)")]
        public static void BuildWindows() => Build(BuildTarget.StandaloneWindows64, interactive: true);

        [MenuItem("HornetCloakColor/Build Shader Bundle (macOS)")]
        public static void BuildMac() => Build(BuildTarget.StandaloneOSX, interactive: true);

        [MenuItem("HornetCloakColor/Build Shader Bundle (Linux)")]
        public static void BuildLinux() => Build(BuildTarget.StandaloneLinux64, interactive: true);

        /// <summary>
        /// Headless CLI entry point (<c>-batchmode -quit -executeMethod</c>) baking Windows, Linux, and macOS
        /// shader bundles directly into <c>&lt;outRoot&gt;/{windows,linux,mac}/cloakshader.bundle</c>.
        /// Pass <c>-cloakOutDir &lt;path&gt;</c> to write straight into the mod repo's <c>Resources/</c> folder.
        /// </summary>
        public static void BuildAllFromCli()
        {
            var outRoot = ParseCliArg("-cloakOutDir") ?? Path.Combine(Application.dataPath, "../Build");
            var targets = new[]
            {
                BuildTarget.StandaloneWindows64,
                BuildTarget.StandaloneLinux64,
                BuildTarget.StandaloneOSX,
            };

            var failures = 0;
            foreach (var target in targets)
            {
                if (!Build(target, interactive: false, outRootOverride: outRoot))
                    failures++;
            }

            if (failures > 0)
            {
                Debug.LogError($"[HornetCloakColor] BuildAllFromCli finished with {failures} failed target(s).");
                EditorApplication.Exit(1);
            }
            else
            {
                Debug.Log($"[HornetCloakColor] BuildAllFromCli succeeded for all targets under '{outRoot}'.");
            }
        }

        private static string ParseCliArg(string flag)
        {
            var args = Environment.GetCommandLineArgs();
            for (var i = 0; i < args.Length - 1; i++)
            {
                if (string.Equals(args[i], flag, StringComparison.OrdinalIgnoreCase))
                    return args[i + 1];
            }
            return null;
        }

        private static bool IsBuildTargetReady(BuildTarget target)
        {
            var group = BuildPipeline.GetBuildTargetGroup(target);
            return BuildPipeline.IsBuildTargetSupported(group, target);
        }

        private static string PlatformSubdir(BuildTarget target) =>
            target switch
            {
                BuildTarget.StandaloneWindows64 => "windows",
                BuildTarget.StandaloneLinux64 => "linux",
                BuildTarget.StandaloneOSX => "mac",
                _ => target.ToString().ToLowerInvariant(),
            };

        private static string HubModuleHint(BuildTarget target) =>
            target switch
            {
                BuildTarget.StandaloneWindows64 =>
                    "Unity Hub -> Installs -> your version -> Add modules -> enable Windows Build Support.",
                BuildTarget.StandaloneLinux64 =>
                    "Unity Hub -> Installs -> your version -> Add modules -> enable Linux Build Support.",
                BuildTarget.StandaloneOSX =>
                    "Unity Hub -> Installs -> your version -> Add modules -> enable macOS Build Support.",
                _ => "Unity Hub -> Installs -> Add modules -> enable build support for that platform.",
            };

        private static void ShowBuildSupportMissingDialog(BuildTarget target, string extra = null)
        {
            var body = "This editor install cannot build AssetBundles for " + PlatformSubdir(target) +
                       " because the matching build-support module is not installed.\n\n" +
                       HubModuleHint(target) +
                       "\n\nAfter install finishes, restart Unity and run the menu item again.";

            if (!string.IsNullOrEmpty(extra))
                body += "\n\nDetails: " + extra;

            EditorUtility.DisplayDialog("HornetCloakColor — platform module missing", body, "OK");
        }

        private static bool Build(BuildTarget target, bool interactive, string outRootOverride = null)
        {
            if (!IsBuildTargetReady(target))
            {
                if (interactive) ShowBuildSupportMissingDialog(target);
                Debug.LogError($"[HornetCloakColor] Add {target} build support in Unity Hub, then retry.");
                return false;
            }

            var shader = AssetDatabase.LoadAssetAtPath<Shader>(CloakHueShiftPath);
            if (shader == null)
            {
                Debug.LogError($"[HornetCloakColor] Shader not found at {CloakHueShiftPath}.");
                return false;
            }

            var importer = AssetImporter.GetAtPath(CloakHueShiftPath);
            if (importer == null)
            {
                Debug.LogError($"[HornetCloakColor] Could not get asset importer for {CloakHueShiftPath}.");
                return false;
            }

            importer.assetBundleName = BundleName;
            importer.SaveAndReimport();

            var sub = PlatformSubdir(target);
            var outDir = outRootOverride != null
                ? Path.Combine(outRootOverride, sub)
                : Path.Combine(Application.dataPath, "../Build", sub);
            Directory.CreateDirectory(outDir);

            AssetBundleManifest manifest;
            try
            {
                manifest = BuildPipeline.BuildAssetBundles(outDir, BuildAssetBundleOptions.None, target);
            }
            catch (Exception ex)
            {
                Debug.LogError($"[HornetCloakColor] BuildAssetBundles threw for {target}: {ex}");
                if (interactive)
                {
                    EditorUtility.DisplayDialog(
                        "HornetCloakColor — shader bundle build failed",
                        $"BuildAssetBundles failed for {sub}:\n\n{ex.Message}\n\nCheck the Unity Console for details.",
                        "OK");
                }
                return false;
            }

            if (manifest == null)
            {
                Debug.LogError($"[HornetCloakColor] BuildAssetBundles returned null for {target}.");
                if (interactive)
                {
                    EditorUtility.DisplayDialog(
                        "HornetCloakColor — shader bundle build failed",
                        $"BuildAssetBundles returned null for {sub}. Check the Unity Console for shader compile or I/O errors.",
                        "OK");
                }
                return false;
            }

            foreach (var sidecar in new[] { BundleName + ".manifest", sub, sub + ".manifest" })
            {
                var sidecarPath = Path.Combine(outDir, sidecar);
                if (File.Exists(sidecarPath))
                    File.Delete(sidecarPath);
            }

            var produced = Path.Combine(outDir, BundleName);
            Debug.Log($"[HornetCloakColor] Built {produced} for {target}. Copy to Resources/{sub}/{BundleName} in the mod repo.");
            return File.Exists(produced);
        }
    }
}
#endif
