using System;
using System.IO;
using System.Linq;
using System.Text;
using HornetCloakColor.Client;
using HornetCloakColor.Shared;
using HornetCloakColor.SSMP.Client;
using HornetCloakColor.SSMP.Server;
using Xunit;

namespace HornetCloakColor.Tests
{
    public class AssetIntegrityTests
    {
        internal static string RepoRoot
        {
            get
            {
                var dir = new DirectoryInfo(AppContext.BaseDirectory);
                while (dir != null && !File.Exists(Path.Combine(dir.FullName, "HornetCloakColor.csproj")))
                    dir = dir.Parent;
                Assert.NotNull(dir);
                return dir!.FullName;
            }
        }

        [Theory]
        [InlineData("windows/cloakshader.bundle")]
        [InlineData("linux/cloakshader.bundle")]
        [InlineData("mac/cloakshader.bundle")]
        public void EmbeddedShaderBundles_PresentAndValidUnityFs(string resourceName)
        {
            var asm = typeof(HornetCloakColorPlugin).Assembly;
            using var stream = asm.GetManifestResourceStream(resourceName);
            Assert.NotNull(stream);

            var header = new byte[7];
            var read = stream!.Read(header, 0, header.Length);
            Assert.Equal(7, read);
            Assert.Equal("UnityFS", Encoding.ASCII.GetString(header));
        }

        [Fact]
        public void ShippedCloakMasks_AreValidNonEmptyPngs()
        {
            var masksRoot = Path.Combine(RepoRoot, "CloakMasks");
            Assert.True(Directory.Exists(masksRoot));

            var pngs = Directory.GetFiles(masksRoot, "*.png", SearchOption.AllDirectories)
                .Where(p => !Path.GetFileName(p).EndsWith("-original.png", StringComparison.OrdinalIgnoreCase))
                .ToArray();

            Assert.True(pngs.Length >= 70, $"Expected at least 70 shipped mask PNGs, found {pngs.Length}.");

            byte[] pngMagic = { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A };
            foreach (var path in pngs)
            {
                var bytes = File.ReadAllBytes(path);
                Assert.True(bytes.Length >= 24, $"Mask PNG too small: {path}");
                Assert.Equal(pngMagic, bytes.Take(8).ToArray());

                var width = (bytes[16] << 24) | (bytes[17] << 16) | (bytes[18] << 8) | bytes[19];
                var height = (bytes[20] << 24) | (bytes[21] << 16) | (bytes[22] << 8) | bytes[23];
                Assert.True(width > 0 && height > 0, $"Invalid PNG dimensions in {path}: {width}x{height}");
            }
        }

        [Fact]
        public void AllFourAssemblies_ShareSynchronizedVersion()
        {
            var protocolVer = typeof(CloakColor).Assembly.GetName().Version;
            var mainVer = typeof(HornetCloakColorPlugin).Assembly.GetName().Version;
            var serverVer = typeof(ServerAddon).Assembly.GetName().Version;
            var clientVer = typeof(SsmpClientIntegration).Assembly.GetName().Version;

            Assert.NotNull(mainVer);
            Assert.Equal(mainVer, protocolVer);
            Assert.Equal(mainVer, serverVer);
            Assert.Equal(mainVer, clientVer);
        }
    }
}
