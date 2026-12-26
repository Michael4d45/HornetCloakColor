#!/usr/bin/env bash
set -euo pipefail

version=$(dotnet msbuild HornetCloakColor.csproj -nologo -getProperty:Version)
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ || ( -n "${RELEASE_TAG:-}" && "${RELEASE_TAG#v}" != "$version" ) ]]; then
    echo "Expected a stable release tagged v$version or $version, got ${RELEASE_TAG:-no tag}" >&2
    exit 1
fi

# Compile against the same public SSMP version used in the multiplayer checks.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
curl --fail --silent --show-error --location --retry 3 \
    https://thunderstore.io/package/download/SSMP/SSMP/0.3.2/ -o "$work/ssmp.zip"
echo "9d089da7f4c50d1b2cb269b0ea2590e9aac3d6c552de8383c3fbbe6c1c1ac699  $work/ssmp.zip" | sha256sum --check
unzip -p "$work/ssmp.zip" SSMP.dll > "$work/SSMP.dll"

args=(-c Release -p:SilksongPluginsFolder= -p:SSMPDll="$work/SSMP.dll")
dotnet test HornetCloakColor.sln "${args[@]}"
dotnet run -c Release --project HornetCloakColor.Tests/Headless

file="Michael4d45-HornetCloakColor-$version.zip"
zip="thunderstore/dist/$file"
unzip -tq "$zip"
unzip -p "$zip" manifest.json | jq -e --arg version "$version" \
    '.namespace == "Michael4d45" and .name == "HornetCloakColor" and .version_number == $version'
for dll in HornetCloakColor{,.Protocol,.SSMP.Client,.SSMP.Server}.dll; do
    unzip -p "$zip" "plugins/$dll" | cmp - "bin/Release/netstandard2.1/$dll"
done
digest=$(sha256sum "$zip" | cut -d' ' -f1)
printf 'file=%s\ndigest=%s\n' "$file" "$digest" >> "${GITHUB_OUTPUT:-/dev/stdout}"
