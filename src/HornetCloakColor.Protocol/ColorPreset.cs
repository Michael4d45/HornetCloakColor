using System;

namespace HornetCloakColor.Protocol
{
    public enum CloakPreset
    {
        Custom = 0,
        Default,
        Crimson,
        Scarlet,
        Amber,
        Gold,
        Emerald,
        Teal,
        Azure,
        Royal,
        Violet,
        Magenta,
        Obsidian,
        Ivory,
        White,
    }

    public enum UsernamePreset
    {
        Disabled,
        MatchCloak,
        Custom,
        Default,
        Crimson,
        Scarlet,
        Amber,
        Gold,
        Emerald,
        Teal,
        Azure,
        Royal,
        Violet,
        Magenta,
        Obsidian,
        Ivory,
        White,
    }

    /// <summary>
    /// Single source of truth for named color presets shared by cloak and username configuration.
    /// </summary>
    public static class ColorPresetCatalog
    {
        public static readonly HornetCloakColor.Shared.CloakColor DefaultCustom = new(200, 60, 60);

        public static HornetCloakColor.Shared.CloakColor ResolveCloak(CloakPreset preset, string customHex) =>
            preset switch
            {
                CloakPreset.Default => HornetCloakColor.Shared.CloakColor.Default,
                CloakPreset.Crimson => new(156, 36, 48),
                CloakPreset.Scarlet => new(220, 56, 72),
                CloakPreset.Amber => new(230, 140, 40),
                CloakPreset.Gold => new(232, 190, 64),
                CloakPreset.Emerald => new(56, 170, 90),
                CloakPreset.Teal => new(60, 180, 180),
                CloakPreset.Azure => new(64, 148, 230),
                CloakPreset.Royal => new(72, 92, 210),
                CloakPreset.Violet => new(140, 80, 210),
                CloakPreset.Magenta => new(220, 80, 180),
                CloakPreset.Obsidian => new(40, 40, 55),
                CloakPreset.Ivory => new(240, 230, 205),
                CloakPreset.White => HornetCloakColor.Shared.CloakColor.PureWhite,
                CloakPreset.Custom => HornetCloakColor.Shared.CloakColor.TryParse(customHex, out var parsed)
                    ? (parsed.Equals(HornetCloakColor.Shared.CloakColor.Default)
                        ? HornetCloakColor.Shared.CloakColor.PureWhite
                        : parsed)
                    : HornetCloakColor.Shared.CloakColor.Default,
                _ => HornetCloakColor.Shared.CloakColor.Default,
            };

        public static HornetCloakColor.Shared.CloakColor ResolveUsername(
            UsernamePreset preset,
            string customHex,
            HornetCloakColor.Shared.CloakColor effectiveCloakColor) =>
            preset switch
            {
                UsernamePreset.Disabled => HornetCloakColor.Shared.CloakColor.Default,
                UsernamePreset.MatchCloak => effectiveCloakColor,
                UsernamePreset.Custom => HornetCloakColor.Shared.CloakColor.TryParse(customHex, out var parsed)
                    ? parsed
                    : HornetCloakColor.Shared.CloakColor.Default,
                UsernamePreset.Default => ResolveCloak(CloakPreset.Default, customHex),
                UsernamePreset.Crimson => ResolveCloak(CloakPreset.Crimson, customHex),
                UsernamePreset.Scarlet => ResolveCloak(CloakPreset.Scarlet, customHex),
                UsernamePreset.Amber => ResolveCloak(CloakPreset.Amber, customHex),
                UsernamePreset.Gold => ResolveCloak(CloakPreset.Gold, customHex),
                UsernamePreset.Emerald => ResolveCloak(CloakPreset.Emerald, customHex),
                UsernamePreset.Teal => ResolveCloak(CloakPreset.Teal, customHex),
                UsernamePreset.Azure => ResolveCloak(CloakPreset.Azure, customHex),
                UsernamePreset.Royal => ResolveCloak(CloakPreset.Royal, customHex),
                UsernamePreset.Violet => ResolveCloak(CloakPreset.Violet, customHex),
                UsernamePreset.Magenta => ResolveCloak(CloakPreset.Magenta, customHex),
                UsernamePreset.Obsidian => ResolveCloak(CloakPreset.Obsidian, customHex),
                UsernamePreset.Ivory => ResolveCloak(CloakPreset.Ivory, customHex),
                UsernamePreset.White => ResolveCloak(CloakPreset.White, customHex),
                _ => HornetCloakColor.Shared.CloakColor.Default,
            };

        /// <summary>Vanilla SSMP team username RGBs (0=None, 1=Moss, 2=Hive, 3=Grimm, 4=Lifeblood).</summary>
        public static HornetCloakColor.Shared.CloakColor GetVanillaTeamColor(int teamOrdinal) =>
            teamOrdinal switch
            {
                1 => new(0, 150, 0),
                2 => new(200, 150, 0),
                3 => new(250, 50, 50),
                4 => new(50, 150, 200),
                _ => HornetCloakColor.Shared.CloakColor.Default,
            };
    }
}
