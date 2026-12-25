using System.IO;
using System.Reflection;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;

namespace HornetCloakColor.Client
{
    internal static class MaskResolver
    {
        private static string? _pluginDir;
        private static MaskIndex? _maskIndex;
        internal static string PluginDir
        {
            get
            {
                if (_pluginDir != null) return _pluginDir;
                var dir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
                _pluginDir = string.IsNullOrEmpty(dir) ? string.Empty : dir;
                return _pluginDir;
            }
        }

        internal static MaskIndex Index
        {
            get
            {
                if (_maskIndex != null) return _maskIndex;
                var dir = string.IsNullOrEmpty(PluginDir) ? string.Empty : Path.Combine(PluginDir, "CloakMasks");
                _maskIndex = MaskIndex.BuildFromDirectory(dir);
                if (CloakDebugConfig.DebugLogging)
                {
                    Log.Info($"[CloakMasks] Indexed {_maskIndex.Tk2dMaskCount} tk2d mask(s) and {_maskIndex.Texture2DMaskCount} Texture2D mask(s).");
                }
                return _maskIndex;
            }
        }

        /// <summary>Eagerly builds the startup <see cref="MaskIndex"/> during plugin <c>Awake</c>.</summary>
        internal static void InitializeIndex() => _ = Index;
    }
}
