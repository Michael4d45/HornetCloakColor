# Hornet Cloak Color

Choose a new color for Hornet’s cloak in *Hollow Knight: Silksong*. Pick a preset or enter a custom color, adjust the saturation, and see changes as you play. The mod is cosmetic and works in solo play without SSMP.

## Getting started

1. Install **Hornet Cloak Color** with your mod manager. Make sure **BepInEx** and **Silksong.ModMenu 1.0.0 or later** are enabled.
2. Launch the game and open **Hornet Cloak Color** in Mod Menu.
3. Under **Appearance**, change **Cloak Color Preset** from **Default** to a color such as **Azure** or **Emerald**.

Choose **Default** at any time to restore the original cloak.

### Custom colors

Enter a hex or RGB value in **Custom Cloak Color**. Editing the value automatically selects **Custom**. For example, `#4094E6`, `4094E6`, and `64,148,230` all give you the same blue.

**Cloak Texture Saturation Boost** adjusts how vivid the cloak looks after recoloring. Start at `1` to preserve the texture’s saturation. Move toward `0` for muted colors or toward `2` for a stronger effect.

## Multiplayer

With [SSMP](https://thunderstore.io/c/hollow-knight-silksong/p/SSMP/SSMP/), players can see each other’s cloak colors and saturation changes. **The server and every player must use the same version of HornetCloakColor.**

- **Usernames** — Under **Multiplayer Username**, leave tinting disabled, match your cloak, or choose a separate preset or custom color. Team colors take priority by default.
- **Map markers** — The mod tints existing markers to match each player’s cloak. The game and compass mods control your own marker. SSMP controls when and where other players appear.

## Manual installation and upgrades

For a manual install, copy the contents of the release ZIP’s `plugins/` folder into a single folder under `BepInEx/plugins/`. Keep `HornetCloakColor.dll`, `HornetCloakColor.Protocol.dll`, `HornetCloakColor.SSMP.Client.dll`, `HornetCloakColor.SSMP.Server.dll` and the `CloakMasks/` folder together.

**Upgrading from 1.x?** Remove the old `HornetCloakColor.SSMP.dll` from clients and dedicated servers. You can also remove `cloak_palette.json`. If you customized debug or mask-authoring settings, transfer them to `BepInEx/config/hornet.cloak.color.debug.cfg`.

### Dedicated SSMP servers

Copy these two files into your `SSMPServer/` folder.

- `HornetCloakColor.SSMP.Server.dll`
- `HornetCloakColor.Protocol.dll`

To let custom username colors take priority over team colors, create `HornetCloakColor.server.json` beside the server DLL with the following contents.

```json
{
  "customUsernameColorsOverrideTeamColors": true
}
```

## Authoring masks

[Mask Lab](tools/masklab/README.md) trains local profiles from exported sheets and their masks. Use it to draft a new mask or review the largest differences on an existing sheet. Use [Animation review](tools/masklab/README.md#animation-consistency) to inspect recolored clips and find sudden changes between frames. The tool is optional and runs outside the game.

## Building from source

The release includes compiled shaders. After changing the shader, follow the [Unity CLI shader build guide](https://github.com/Michael4d45/HornetCloakColor/blob/main/Shaders/README.md) to generate the Windows, Linux, and macOS bundles before packaging. See [Running the tests](https://github.com/Michael4d45/HornetCloakColor/blob/main/HornetCloakColor.Tests/README.md) for game and SSMP verification.

**Source:** [github.com/Michael4d45/HornetCloakColor](https://github.com/Michael4d45/HornetCloakColor) · **License:** [MIT](https://github.com/Michael4d45/HornetCloakColor/blob/main/LICENSE.txt)
