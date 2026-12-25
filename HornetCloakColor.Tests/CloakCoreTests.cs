using System;
using System.IO;
using HornetCloakColor.Client;
using HornetCloakColor.Interop;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using Xunit;

namespace HornetCloakColor.Tests
{
    public class CloakCoreTests
    {
        private static string RepoRoot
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
        [InlineData("#FF0080", 255, 0, 128)]
        [InlineData("00ffaa", 0, 255, 170)]
        [InlineData("  #123456  ", 0x12, 0x34, 0x56)]
        [InlineData("10, 20, 30", 10, 20, 30)]
        [InlineData("0,0,0", 0, 0, 0)]
        [InlineData("255,255,255", 255, 255, 255)]
        public void CloakColor_TryParse_ValidInputs(string input, byte r, byte g, byte b)
        {
            Assert.True(CloakColor.TryParse(input, out var color));
            Assert.Equal(new CloakColor(r, g, b), color);
        }

        [Theory]
        [InlineData("")]
        [InlineData("   ")]
        [InlineData("#FFF")]
        [InlineData("#GGGGGG")]
        [InlineData("256,0,0")]
        [InlineData("+1,+2,+3")]
        [InlineData("-0,-0,-0")]
        [InlineData("1,2")]
        [InlineData("not-a-color")]
        public void CloakColor_TryParse_InvalidInputsReturnFalse(string input)
        {
            Assert.False(CloakColor.TryParse(input, out var color));
            Assert.Equal(CloakColor.Default, color);
        }

        [Fact]
        public void CloakColor_FormattingAndHsv()
        {
            var c = new CloakColor(64, 148, 230);
            Assert.Equal("#4094E6", c.ToString());

            c.ToHSV(out var h, out var s, out var v);
            Assert.InRange(h, 0.55f, 0.62f);
            Assert.InRange(s, 0.70f, 0.75f);
            Assert.InRange(v, 0.88f, 0.92f);

            new CloakColor(0, 0, 0).ToHSV(out var bh, out var bs, out var bv);
            Assert.Equal(0f, bh);
            Assert.Equal(0f, bs);
            Assert.Equal(0f, bv);

            CloakColor.Default.ToHSV(out var wh, out var ws, out var wv);
            Assert.Equal(0f, wh);
            Assert.Equal(0f, ws);
            Assert.Equal(1f, wv);

            new CloakColor(255, 0, 0).ToHSV(out var rh, out var rs, out var rv);
            Assert.Equal(0f, rh, precision: 4);
            Assert.Equal(1f, rs, precision: 4);
            Assert.Equal(1f, rv, precision: 4);

            new CloakColor(0, 255, 0).ToHSV(out var gh, out _, out _);
            Assert.Equal(1f / 3f, gh, precision: 4);

            new CloakColor(0, 0, 255).ToHSV(out var blh, out _, out _);
            Assert.Equal(2f / 3f, blh, precision: 4);
        }

        [Fact]
        public void CloakNetAppearance_ClampsMultiplierTo0Through200()
        {
            Assert.Equal((byte)0, CloakNetAppearance.CentiFromMultiplier(-1f));
            Assert.Equal((byte)100, CloakNetAppearance.CentiFromMultiplier(1f));
            Assert.Equal((byte)155, CloakNetAppearance.CentiFromMultiplier(1.55f));
            Assert.Equal((byte)200, CloakNetAppearance.CentiFromMultiplier(5f));

            var a = new CloakNetAppearance(new CloakColor(10, 20, 30), 125);
            Assert.Equal(1.25f, a.TextureSaturationMultiplier, precision: 3);
        }

        [Fact]
        public void ColorMath_ComputesSmoothSaturationAndDarkValueCurves()
        {
            Assert.Equal(0f, ColorMath.ComputeShaderTargetSat(0f, 1f));
            Assert.Equal(0f, ColorMath.ComputeShaderTargetSat(0.0005f, 1.5f));
            Assert.Equal(0f, ColorMath.ComputeShaderTargetSat(0.8f, 0f));

            Assert.Equal(1f, ColorMath.ComputeShaderTargetSat(0.75f, 1f), precision: 4);
            Assert.Equal(1.6f, ColorMath.ComputeShaderTargetSat(1.0f, 1.6f), precision: 4);

            ColorPresetCatalog.ResolveCloak(CloakPreset.Ivory, "").ToHSV(out _, out var ivoryS, out _);
            ColorPresetCatalog.ResolveCloak(CloakPreset.Obsidian, "").ToHSV(out _, out var obsidianS, out var obsidianV);
            var ivoryTarget = ColorMath.ComputeShaderTargetSat(ivoryS, 1f);
            var obsidianTarget = ColorMath.ComputeShaderTargetSat(obsidianS, 1f);

            Assert.InRange(ivoryTarget, 0.15f, 0.30f);
            Assert.InRange(obsidianTarget, 0.35f, 0.50f);
            Assert.True(ivoryTarget < obsidianTarget);

            // Dark/black values actually darken below the old 0.60 floor while staying monotonic
            var blackVal = ColorMath.ComputeShaderTargetVal(0f);
            var obsidianVal = ColorMath.ComputeShaderTargetVal(obsidianV);
            var midVal = ColorMath.ComputeShaderTargetVal(0.5f);
            var whiteVal = ColorMath.ComputeShaderTargetVal(1f);

            Assert.InRange(blackVal, 0.15f, 0.22f);
            Assert.True(blackVal < obsidianVal);
            Assert.True(obsidianVal < 0.55f);
            Assert.True(obsidianVal < midVal);
            Assert.True(midVal < whiteVal);
            Assert.InRange(whiteVal, 1.35f, 1.40f);
        }

        [Fact]
        public void ColorPresetCatalog_MatchesAllCloakAndUsernamePresets()
        {
            var cloak = new CloakColor(12, 34, 56);
            Assert.Equal(CloakColor.Default, ColorPresetCatalog.ResolveUsername(UsernamePreset.Disabled, "#FF0000", cloak));
            Assert.Equal(cloak, ColorPresetCatalog.ResolveUsername(UsernamePreset.MatchCloak, "#FF0000", cloak));
            Assert.Equal(new CloakColor(0x11, 0x22, 0x33), ColorPresetCatalog.ResolveUsername(UsernamePreset.Custom, "#112233", cloak));
            // Custom #FFFFFF recolors to pure white instead of falling back to the vanilla red sentinel;
            // Default still returns CloakColor.Default, and custom #FFFFFF usernames stay exact #FFFFFF.
            Assert.Equal(CloakColor.Default, ColorPresetCatalog.ResolveCloak(CloakPreset.Default, "#FFFFFF"));
            Assert.Equal(CloakColor.PureWhite, ColorPresetCatalog.ResolveCloak(CloakPreset.White, ""));
            Assert.Equal(CloakColor.PureWhite, ColorPresetCatalog.ResolveCloak(CloakPreset.Custom, "#FFFFFF"));
            Assert.Equal(CloakColor.PureWhite, ColorPresetCatalog.ResolveCloak(CloakPreset.Custom, "255,255,255"));
            Assert.Equal(CloakColor.Default, ColorPresetCatalog.ResolveUsername(UsernamePreset.Custom, "#FFFFFF", cloak));
            Assert.Equal(
                CloakApplyIntent.ApplyCloakShader,
                CloakMaterialPool<object>.DecideIntent(
                    ColorPresetCatalog.ResolveCloak(CloakPreset.Custom, "#FFFFFF"),
                    hasCloakShader: true,
                    hasMask: true));

            foreach (CloakPreset p in Enum.GetValues(typeof(CloakPreset)))
            {
                if (p == CloakPreset.Custom) continue;
                var usernamePreset = (UsernamePreset)((int)p + (int)UsernamePreset.Custom);
                Assert.Equal(p.ToString(), usernamePreset.ToString());
                Assert.Equal(
                    ColorPresetCatalog.ResolveCloak(p, ""),
                    ColorPresetCatalog.ResolveUsername(usernamePreset, "", cloak));
            }
        }

        [Fact]
        public void CloakDiskNames_HandlesAliasesPatchworkMaterialsAndSanitization()
        {
            Assert.Equal(CloakDiskNames.NoCollectionFolder, CloakDiskNames.CollectionFolder(null));
            Assert.Equal(CloakDiskNames.NoCollectionFolder, CloakDiskNames.CollectionFolder("   "));
            Assert.Equal("Knight", CloakDiskNames.MaskCollectionNameForLookup("Player Prefab"));
            Assert.Equal("Knight", CloakDiskNames.MaskCollectionNameForLookup("player prefab"));
            Assert.Equal("Hornet Cln", CloakDiskNames.MaskCollectionNameForLookup("Hornet Cln"));

            Assert.Equal("atlas0", CloakDiskNames.MaterialSpritesheetStem("atlas0 (Instance)"));
            Assert.Equal("atlas2", CloakDiskNames.MaterialSpritesheetStem("atlas2"));
            Assert.Null(CloakDiskNames.MaterialSpritesheetStem("(Instance)"));
            Assert.Null(CloakDiskNames.MaterialSpritesheetStem("(Clone)"));
            Assert.Null(CloakDiskNames.MaterialSpritesheetStem("   "));

            Assert.Equal("tex", CloakDiskNames.SanitizeFileStem(".."));
            Assert.Equal("tex", CloakDiskNames.SanitizeFileStem(""));
        }

        [Fact]
        public void MaskIndex_CollectionFilterPreservesEveryLookupRoute()
        {
            var index = new MaskIndex(new[]
            {
                ("Knight", "atlas0", "knight.png"),
                ("Custom_A", "atlas0", "custom.png"),
                (CloakDiskNames.NoCollectionFolder, "atlas0", "fallback.png")
            }, Array.Empty<(string, string)>());

            foreach (var name in new string?[] { "Knight", "knight", "PLAYER PREFAB", "Custom/A", null, "  " })
            {
                Assert.True(index.HasCollection(name));
                Assert.True(index.TryResolveTk2dMaskPath(name, "reskinned", "atlas0 (Instance)", out _));
            }

            Assert.False(index.HasCollection("Knight Extra"));
            Assert.False(MaskIndex.Empty.HasCollection(null));
        }

        [Fact]
        public void MaskStem_UnchangedNamesReuseTheOriginalString()
        {
            const string clean = "Knight É_纹";
            Assert.Same(clean, CloakDiskNames.SanitizeFileStem(clean));
            Assert.Equal("A_B_C_", CloakDiskNames.SanitizeFileStem("A/B\tC\0"));
            foreach (char invalid in Path.GetInvalidFileNameChars())
                Assert.Equal("A_B", CloakDiskNames.SanitizeFileStem($"A{invalid}B"));
        }

        [Fact]
        public void MaskIndex_IndexesShippedMasksAndResolvesAliasesAndPatchworkStems()
        {
            var masksRoot = Path.Combine(RepoRoot, "CloakMasks");
            var index = MaskIndex.BuildFromDirectory(masksRoot);

            Assert.True(index.Tk2dMaskCount + index.Texture2DMaskCount >= 70);
            Assert.True(index.Texture2DFamilyPrefixes.Count > 0);

            // Direct lookup + Player Prefab -> Knight alias
            Assert.True(index.TryResolveTk2dMaskPath("Knight", "atlas0", "atlas0 (Instance)", out var knightPath));
            Assert.True(index.TryResolveTk2dMaskPath("Player Prefab", "atlas0", "atlas0 (Instance)", out var aliasPath));
            Assert.Equal(knightPath, aliasPath);

            // Patchwork spritesheet swap: texture renamed to a custom name, material still says "atlas0 (Instance)"
            Assert.True(index.TryResolveTk2dMaskPath("Knight", "patchwork_custom_sheet", "atlas0 (Instance)", out var patchworkPath));
            Assert.Equal(knightPath, patchworkPath);

            // Absent atlas resolves cleanly in O(1) without disk access
            Assert.False(index.TryResolveTk2dMaskPath("NonExistentCollection", "atlas99", null, out _));

            // Resident vs transient classification
            Assert.True(MaskIndex.IsResidentCollection("Knight"));
            Assert.True(MaskIndex.IsResidentCollection("Player Prefab"));
            Assert.True(MaskIndex.IsResidentCollection("Hornet Cln"));
            Assert.False(MaskIndex.IsResidentCollection("Boss Cutscene Cln"));
        }

        [Fact]
        public void MaskCacheKey_IsolatesDifferentMaterialStemsOnSameTexture()
        {
            var k1 = new MaskCache.MaskCacheKey(42, "Knight", "atlas0");
            var k2 = new MaskCache.MaskCacheKey(42, "Knight", "ATLAS0");
            var k3 = new MaskCache.MaskCacheKey(42, "Knight", "atlas1");
            var k4 = new MaskCache.MaskCacheKey(42, "Knight", null);

            Assert.Equal(k1, k2);
            Assert.Equal(k1.GetHashCode(), k2.GetHashCode());
            Assert.NotEqual(k1, k3);
            Assert.NotEqual(k1, k4);
        }

        [Fact]
        public void CloakDebugConfig_ParsesAllowlistWildcardsAndSweepDelays()
        {
            CloakDebugConfig.ApplyDefaults();
            try
            {
                Assert.False(CloakDebugConfig.DebugLogging);
                Assert.False(CloakDebugConfig.MaskResolutionDebugLogging);
                Assert.False(CloakDebugConfig.MapIconDebugLogging);
                Assert.False(CloakDebugConfig.DumpDiscoveredTextures);
                Assert.False(CloakDebugConfig.SpritesheetOverlayText);
                Assert.Equal(4, CloakDebugConfig.HeroMeshRescanIntervalFrames);

                CloakDebugConfig.ParseAllowlist("exact_frame.png, witch_*, WITCH_*, *, .png, ., .., ..*, .*");
                Assert.True(CloakDebugConfig.ShouldAutoDumpMissingMask("exact_frame"));
                Assert.True(CloakDebugConfig.ShouldAutoDumpMissingMask("EXACT_FRAME.png"));
                Assert.True(CloakDebugConfig.ShouldAutoDumpMissingMask("witch_down_slash0001"));
                Assert.False(CloakDebugConfig.ShouldAutoDumpMissingMask("other_frame"));
                Assert.False(CloakDebugConfig.ShouldAutoDumpMissingMask("tex"));
                Assert.False(CloakDebugConfig.ShouldAutoDumpMissingMask("texture_something"));
                Assert.Single(CloakDebugConfig.MissingMaskDumpAllowlist);
                Assert.Single(CloakDebugConfig.MissingMaskDumpAllowlistPrefixes);

                Assert.Equal("CloakMasks/Texture2D/(no name)", CloakSpritesheetPaths.FormatTexture2DMaskPath(null));
                Assert.Equal("CloakMasks/Texture2D/(no name)", CloakSpritesheetPaths.FormatTexture2DMaskPath(""));
                Assert.Equal("CloakMasks/Texture2D/(no name)", CloakSpritesheetPaths.FormatTexture2DMaskPath("   "));
                Assert.Equal("CloakMasks/Texture2D/frame_01.png", CloakSpritesheetPaths.FormatTexture2DMaskPath("frame_01"));

                var delays = CloakDebugConfig.ParseSweepDelays("5, 30.5, -1, invalid");
                Assert.Equal(new[] { 5f, 30.5f }, delays);
            }
            finally
            {
                CloakDebugConfig.ApplyDefaults();
            }
        }

        [Fact]
        public void HornetCloakColorInterop_PriorityModifiersOrderAndDisposeCleanly()
        {
            using var high = HornetCloakColorInterop.RegisterCloakModifier(
                priority: 100,
                c => new CloakColor(c.R, c.G, (byte)(c.B + 50)));
            using var low = HornetCloakColorInterop.RegisterCloakModifier(
                priority: 10,
                c => new CloakColor((byte)(c.R + 10), c.G, c.B));

            var combined = HornetCloakColorInterop.ApplyCloakColorModifiers(new CloakColor(1, 2, 3));
            Assert.Equal(new CloakColor(11, 2, 53), combined);

            high.Dispose();
            var afterDispose = HornetCloakColorInterop.ApplyCloakColorModifiers(new CloakColor(1, 2, 3));
            Assert.Equal(new CloakColor(11, 2, 3), afterDispose);

            // A throwing third-party modifier must be isolated without breaking subsequent modifiers.
            using var throwing = HornetCloakColorInterop.RegisterCloakModifier(
                priority: 1,
                _ => throw new InvalidOperationException("broken third-party mod"));
            var resilient = HornetCloakColorInterop.ApplyCloakColorModifiers(new CloakColor(1, 2, 3));
            Assert.Equal(new CloakColor(11, 2, 3), resilient);
        }

        [Fact]
        public void CloakAndUsernameConfig_EditingCustomHexAutoSwitchesPresetOnce()
        {
            var tmpCfg = Path.Combine(Path.GetTempPath(), $"hcc_test_{Guid.NewGuid():N}.cfg");
            try
            {
                var cfgFile = new BepInEx.Configuration.ConfigFile(tmpCfg, saveOnInit: false);
                var cloakCfg = new CloakColorConfig(cfgFile);
                var userCfg = new UsernameColorConfig(cfgFile);

                var cloakEvents = 0;
                cloakCfg.ColorChanged += _ => cloakEvents++;
                var userEvents = 0;
                userCfg.UsernameTintChanged += () => userEvents++;

                Assert.Equal(CloakPreset.Default, cloakCfg.PresetChoice.Value);
                // Reformatting the existing default custom color (C83C3C == #C83C3C) must NOT flip preset to Custom.
                cloakCfg.CustomHex.Value = "c83c3c";
                Assert.Equal(CloakPreset.Default, cloakCfg.PresetChoice.Value);
                cloakEvents = 0;

                cloakCfg.CustomHex.Value = "#112233";

                Assert.Equal(CloakPreset.Custom, cloakCfg.PresetChoice.Value);
                Assert.Equal(new CloakColor(0x11, 0x22, 0x33), cloakCfg.CurrentColor);
                Assert.Equal(1, cloakEvents);

                Assert.Equal(UsernamePreset.Disabled, userCfg.PresetChoice.Value);
                userCfg.CustomHex.Value = "#445566";

                Assert.Equal(UsernamePreset.Custom, userCfg.PresetChoice.Value);
                Assert.Equal(new CloakColor(0x44, 0x55, 0x66), userCfg.ResolveRgb(cloakCfg));
                Assert.Equal(1, userEvents);
            }
            finally
            {
                if (File.Exists(tmpCfg)) File.Delete(tmpCfg);
            }
        }

        [Fact]
        public void HornetCloakColorInterop_ChainsModifiersInOrder()
        {
            Func<CloakColor, CloakColor> mod1 = c => new CloakColor((byte)(c.R + 10), c.G, c.B);
            Func<CloakColor, CloakColor> mod2 = c => new CloakColor(c.R, (byte)(c.G + 20), c.B);

            HornetCloakColorInterop.ModifyLocalCloakColorBeforeApply += mod1;
            HornetCloakColorInterop.ModifyLocalCloakColorBeforeApply += mod2;
            try
            {
                var result = HornetCloakColorInterop.ApplyCloakColorModifiers(new CloakColor(1, 2, 3));
                Assert.Equal(new CloakColor(11, 22, 3), result);
            }
            finally
            {
                HornetCloakColorInterop.ModifyLocalCloakColorBeforeApply -= mod1;
                HornetCloakColorInterop.ModifyLocalCloakColorBeforeApply -= mod2;
            }
        }

        [Fact]
        public void Appearance_PreservesLocalPrecisionAndUsesRemoteSaturation()
        {
            var color = new CloakColor(8, 95, 30);
            var local = new CloakAppearance(color, 1.237f);
            var remote = CloakAppearance.FromNetwork(new CloakNetAppearance(color, 87));

            Assert.Equal(1.237f, local.Saturation);
            Assert.Equal(0.87f, remote.Saturation);
            Assert.Equal(color, remote.Color);
            Assert.False(remote.IsVanilla);
            Assert.True(CloakAppearance.FromNetwork(CloakNetAppearance.Default).IsVanilla);
            Assert.Equal(2f, new CloakAppearance(color, 3f).Saturation);
            Assert.Equal(0f, new CloakAppearance(color, -1f).Saturation);
        }

        [Fact]
        public void RemoteReapplyTracker_SupersedesStaleGenerations()
        {
            var tracker = new RemoteReapplyTracker();
            var older = new CloakNetAppearance(new CloakColor(255, 0, 0), 100);
            var newer = new CloakNetAppearance(new CloakColor(0, 255, 0), 150);

            var g1 = tracker.Register(targetId: 99, older);
            var g2 = tracker.Register(targetId: 99, newer);

            Assert.True(g2 > g1);
            Assert.False(tracker.TryGetCurrent(99, g1, out _));
            Assert.True(tracker.TryGetCurrent(99, g2, out var resolved));
            Assert.Equal(newer, resolved);

            tracker.Complete(targetId: 99, g1);
            Assert.True(tracker.TryGetCurrent(99, g2, out resolved));
            Assert.Equal(newer, resolved);

            tracker.Complete(targetId: 99, g2);
            Assert.False(tracker.TryGetCurrent(99, g2, out _));
        }

        [Fact]
        public void ModMenuHexDescription_MatchesColorInputValidation()
        {
            Assert.DoesNotContain("#", HexColorModMenuElement.ModMenuHexDescription);
            Assert.DoesNotContain("r,g,b", HexColorModMenuElement.ModMenuHexDescription);
        }

        [Fact]
        public void RemoteReapplyTracker_CancelAndReuseNeverRevivesStaleWork()
        {
            var tracker = new RemoteReapplyTracker();
            var first = tracker.Register(99, CloakNetAppearance.Default);
            tracker.Cancel(99);
            Assert.False(tracker.TryGetCurrent(99, first, out _));

            var next = tracker.Register(99, CloakNetAppearance.Default);
            tracker.Complete(99, first);
            Assert.True(tracker.TryGetCurrent(99, next, out _));
            Assert.False(tracker.TryGetCurrent(99, first, out _));
        }
    }
}
