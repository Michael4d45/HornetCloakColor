using System;
using BepInEx.Configuration;
using HornetCloakColor.Protocol;
using HornetCloakColor.Shared;
using Silksong.ModMenu.Plugin;

namespace HornetCloakColor.Client
{
    /// <summary>
    /// SSMP multiplayer name tint (separate RGB from cloak).
    /// Editing <see cref="CustomHex"/> while another preset is active automatically switches
    /// <see cref="PresetChoice"/> to <see cref="UsernamePreset.Custom"/>.
    /// </summary>
    internal class UsernameColorConfig
    {
        public ConfigEntry<UsernamePreset> PresetChoice { get; }
        public ConfigEntry<string> CustomHex { get; }

        public event Action? UsernameTintChanged;

        public UsernameColorConfig(ConfigFile config)
        {
            PresetChoice = config.Bind(
                "Multiplayer Username",
                "Username Color Preset",
                UsernamePreset.Disabled,
                new ConfigDescription(
                    "Off / match cloak / same presets as cloak / custom hex.",
                    null,
                    new ConfigurationManagerAttributes { Order = 4 }));

            CustomHex = config.Bind(
                "Multiplayer Username",
                "Custom Username Color",
                ColorPresetCatalog.DefaultCustom.ToString(),
                new ConfigDescription(
                    "Only used when preset is Custom. #RRGGBB, RRGGBB, or r,g,b.",
                    null,
                    new ConfigurationManagerAttributes { Order = 5 },
                    (ConfigEntryFactory.MenuElementGenerator)HexColorModMenuElement.TryCreateElement));

            PresetHexConfigBinding.Bind(
                PresetChoice,
                CustomHex,
                UsernamePreset.Custom,
                () => UsernameTintChanged?.Invoke());
        }

        internal bool IsDisabled => PresetChoice.Value == UsernamePreset.Disabled;

        internal CloakColor ResolveRgb(CloakColorConfig cloakConfig) =>
            ColorPresetCatalog.ResolveUsername(PresetChoice.Value, CustomHex.Value, cloakConfig.EffectiveColor);
    }
}
