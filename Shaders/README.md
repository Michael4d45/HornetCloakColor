# Cloak hue-shift shader (ColorFlash-compatible fork)

This folder contains **CloakHueShift** — mask-weighted HSV cloak tint plus Silksong
`Sprites/Default-ColorFlash` hit-flash (`_FlashAmount` / `_FlashColor`).

The shader runs in the built-in render pipeline, replaces flash-capable sprite materials
when a cloak mask exists, and is shipped as an `AssetBundle` embedded in `HornetCloakColor.dll`.

Flash blend order was reconstructed from decompiled ColorFlash DXBC (see
`ColorFlashFlashMath.reconstructed.md`): cloak recolor → vertex and character tint → ambient lighting → desaturation → flash → premultiplied output.

## Files

| File | Purpose |
| ---- | ------- |
| `CloakHueShift.shader` | Mask HSV cloak tint + `_FlashAmount`/`_FlashColor` hit flash (ColorFlash-compatible). |
| `ColorFlashFlashMath.reconstructed.md` | Notes from decompiled `Sprites/Default-ColorFlash` GPU programs. |
| `Editor/BuildCloakShaderBundle.cs` | Unity CLI entry point and Editor menu for building bundles. |

## Build all three bundles with Unity CLI

Run this after changing the shader. Changes to C# code or mask PNGs alone do not require a shader rebuild. Commit all three generated bundles alongside shader changes so release builds use the new shader.

### Prerequisites

- The verified Linux setup uses **Unity CLI 1.0.1** and **Unity Editor 6000.0.50f1**. This is the bake project's Editor version. The game can use a different patch version.
- Install standalone build support for Windows, Linux and macOS. In Unity Hub, use **Installs → Manage → Add modules** for any missing targets. Restart the Editor after adding modules.
- Run `unity --version` and `unity editors path 6000.0.50f1`. If the Editor is already installed but missing from the list, register it with `unity editors add "/absolute/path/to/Editor/Unity"` on Linux.

### Bake and install

Run the following block in Bash from the repository root. It creates a temporary Unity project, copies the current sources and builds all targets in one invocation. Set `TMPDIR` first if you want the project and logs on another disk.

```bash
(
  set -euo pipefail
  work=$(mktemp -d "${TMPDIR:-/tmp}/cloak-bake.XXXXXXXX")
  project="$work/project"
  out="$work/bundles"
  echo "Build log and temporary files in $work"
  mkdir -p "$project"/{Assets/Editor,Assets/Shaders,Packages,ProjectSettings}
  cp Shaders/CloakHueShift.shader "$project/Assets/Shaders/"
  cp Shaders/Editor/BuildCloakShaderBundle.cs "$project/Assets/Editor/"
  echo 'm_EditorVersion: 6000.0.50f1' > "$project/ProjectSettings/ProjectVersion.txt"
  echo '{"dependencies":{"com.unity.modules.assetbundle":"1.0.0"}}' > "$project/Packages/manifest.json"

  unity run "$project" --non-interactive --timeout 600 --log-file "$work/build.log" --no-tail -- \
    -nographics -executeMethod HornetCloakColor.EditorTools.BuildCloakShaderBundle.BuildAllFromCli \
    -cloakOutDir "$out"

  grep -F 'BuildAllFromCli succeeded for all targets' "$work/build.log"
  for target in windows linux mac; do
    test "$(head -c 7 "$out/$target/cloakshader.bundle")" = UnityFS
  done
  for target in windows linux mac; do
    mkdir -p "Resources/$target"
    cp "$out/$target/cloakshader.bundle" "Resources/$target/"
  done
)
```

The CLI manages `-batchmode`, `-quit`, the project path and the log file. Pass only the remaining Editor arguments after `--`. If a build fails, inspect `build.log` in the printed directory. The block checks all three bundle headers before overwriting any repo copies. You can delete the temporary directory after verification.

### Package the mod

With the .NET 10 SDK and a built SSMP assembly, run this from the repository root. Replace the example path if your SSMP checkout is elsewhere.

```bash
dotnet build HornetCloakColor.csproj -c Release -p:SilksongPluginsFolder= \
  -p:SSMPDll="$PWD/../SSMP/bin/Release/netstandard2.1/SSMP.dll"
```

This embeds the bundles in the core DLL and creates the Thunderstore ZIP without installing it in the game. **Packaging clears `thunderstore/dist/` first.** Save any earlier archives you need elsewhere. For a development build without packaging, add `-p:SkipThunderstorePack=true`.

### Editor menu alternative

Use a separate Unity project with the same two source files under `Assets/Shaders/` and `Assets/Editor/`. Choose **HornetCloakColor → Build Shader Bundle** for each platform. Copy `Build/<target>/cloakshader.bundle` from the Unity project to `Resources/<target>/cloakshader.bundle` in this repo. The target directories are `windows`, `linux` and `mac`. Then run the packaging step above.

## Runtime behavior

* If the bundle is embedded, the mod swaps `Sprites/Default-ColorFlash` (and similar) for
  `CloakHueShift`, binds the per-atlas **R mask** from `CloakMasks/...`, uploads the user's
  tint in HSV, and leaves `SpriteFlash` MPB `_FlashAmount`/`_FlashColor` working for hit flash.
* Missing mask PNGs are left untouched; the mod no longer bakes masks at runtime.
* If the bundle is missing, the mod falls back to tinting the whole sprite via vertex color.

## Mask PNGs

The mod loads mask PNGs from `CloakMasks/<tk2d collection>/<atlas>.png` next to the DLL
(then a compatibility alias folder, e.g. `Knight` for `Player Prefab`). The R channel is the recolor weight.

**CloakHueShift** fragment: mask R × `_Strength` → white-overlay unmixing (`s_ref = 0.44`, separating excess achromatic overlay brightness so overlapping white slashes, silk, flashes, and mist stay bright without pink bleed-through) → HSV recolor on the cloak component + overlay add-back → tint → scene lighting and desaturation → hit flash → premultiplied output. See the [lighting reconstruction and in-game check](ColorFlashFlashMath.reconstructed.md#hero-lighting-in-silksong-build-33404).
