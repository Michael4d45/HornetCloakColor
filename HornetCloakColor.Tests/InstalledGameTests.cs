using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.Loader;
using HornetCloakColor.Client;
using Xunit;

namespace HornetCloakColor.Tests
{
    // Keep the installed assemblies separate from the publicized GameLibs in the test host.
    // Inspect managed methods only. Native Unity operations require a running player.
    public class InstalledGameTests
    {
        private static readonly string? GameFolder = typeof(InstalledGameTests).Assembly
            .GetCustomAttributes<AssemblyMetadataAttribute>()
            .FirstOrDefault(a => a.Key == "SilksongFolder")?.Value;

        private sealed class InstalledGameFactAttribute : FactAttribute
        {
            public InstalledGameFactAttribute()
            {
                if (string.IsNullOrWhiteSpace(GameFolder))
                    Skip = "Set SilksongFolder to the game installation to check the installed assemblies.";
            }
        }

        private sealed class GameContext : AssemblyLoadContext, IDisposable
        {
            private readonly string _managed = Path.GetFullPath(Path.Combine(
                GameFolder!, "Hollow Knight Silksong_Data", "Managed"));

            public GameContext() : base(isCollectible: true) { }

            public Assembly Open(string name) => LoadFromAssemblyPath(Path.Combine(_managed, name + ".dll"));

            protected override Assembly? Load(AssemblyName name)
            {
                // Resolve Unity components here before the default context finds its stubs.
                if (name.Name!.StartsWith("UnityEngine", StringComparison.Ordinal) ||
                    name.Name.StartsWith("TeamCherry.", StringComparison.Ordinal) ||
                    name.Name.StartsWith("Unity.", StringComparison.Ordinal) || name.Name == "Assembly-CSharp")
                    return Open(name.Name);
                return null;
            }

            public void Dispose() => Unload();
        }

        [InstalledGameFact]
        public void Recorder_CanTimeInstalledForcedCollection()
        {
            using var context = new GameContext();
            var game = context.Open("Assembly-CSharp");
            var method = game.GetType("GCManager", true)!.GetMethod("ForceCollect",
                BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic,
                null, new[] { typeof(bool), typeof(bool) }, null);
            Assert.NotNull(method);
            Assert.Equal(typeof(void), method.ReturnType);
            Assert.NotNull(method.GetMethodBody());
        }

        [InstalledGameFact]
        public void ScenePreparation_UsesPublicTransitionAndTextureApis()
        {
            using var context = new GameContext();
            var game = context.Open("Assembly-CSharp");
            var load = game.GetType("SceneLoad", true)!;
            var transition = game.GetType("GameManager", true)!.GetEvent(
                "SceneTransitionBegan", BindingFlags.Public | BindingFlags.Static);
            Assert.NotNull(transition);
            var invoke = transition.EventHandlerType!.GetMethod("Invoke")!;
            Assert.Equal(load, Assert.Single(invoke.GetParameters()).ParameterType);
            Assert.Equal(typeof(string), load.GetProperty("TargetSceneName")?.PropertyType);

            var unity = context.Open("UnityEngine.CoreModule");
            var texture = unity.GetType("UnityEngine.Texture2D", true)!;
            var format = unity.GetType("UnityEngine.TextureFormat", true)!;
            Assert.NotNull(texture.GetConstructor(new[] {
                typeof(int), typeof(int), format, typeof(bool), typeof(bool), typeof(bool)
            }));
            var native = unity.GetType("Unity.Collections.LowLevel.Unsafe.UnsafeUtility", true)!;
            Assert.NotNull(native.GetMethod("MemClear", new[] { typeof(void).MakePointerType(), typeof(long) }));
        }

        [InstalledGameFact]
        public void Tk2dPatcher_DiscoversInstalledSpriteImplementations()
        {
            using var context = new GameContext();
            var tk = context.Open("TeamCherry.TK2D");
            var targets = CloakTk2dHarmonyPatcher.DiscoverTargetMethods(
                tk.GetType("tk2dBaseSprite", true)!, tk.GetType("tk2dSprite", true)!, "tk2d");

            void Require(string type, string method) =>
                Assert.Contains(targets, m => m.DeclaringType == tk.GetType(type, true) && m.Name == method);

            Require("tk2dSprite", "Awake");
            Assert.DoesNotContain(targets, m => m.Name == "SetColors");
            foreach (var type in new[] { "tk2dSprite", "tk2dClippedSprite", "tk2dSlicedSprite", "tk2dTiledSprite" })
            {
                Require(type, "UpdateMaterial");
                Require(type, "UpdateColors");
            }
            Assert.All(targets, m => Assert.NotNull(m.GetMethodBody()));
        }

        [InstalledGameFact]
        public void Ssmp_FirstPositionWithoutVisibility_StoresCoordinatesButLeavesMarkerHidden()
        {
            using var context = new GameContext();
            var ssmp = context.LoadFromAssemblyPath(typeof(global::SSMP.Api.Client.IClientApi).Assembly.Location);
            var map = ssmp.GetType("SSMP.Game.Client.MapManager", true)!;
            var vector = ssmp.GetType("SSMP.Math.Vector2", true)!;
            const BindingFlags fields = BindingFlags.Instance | BindingFlags.NonPublic;
            // Bypass the live networking constructor, then exercise the actual SSMP packet handler.
            var manager = System.Runtime.CompilerServices.RuntimeHelpers.GetUninitializedObject(map);
            var entries = map.GetField("_mapEntries", fields)!;
            var storage = (System.Collections.IDictionary)Activator.CreateInstance(entries.FieldType)!;
            entries.SetValue(manager, storage);
            var position = Activator.CreateInstance(vector, 2f, 3f)!;
            const ushort id = 7;
            map.GetMethod("UpdatePlayerIcon", new[] { typeof(ushort), vector })!
                .Invoke(manager, new object[] { id, position });
            var entry = storage[id]!;
            Assert.Same(position, entry.GetType().GetProperty("Position")!.GetValue(entry));
            Assert.False((bool)entry.GetType().GetProperty("HasMapIcon")!.GetValue(entry)!);
            Assert.Null(entry.GetType().GetProperty("GameObject")!.GetValue(entry));
        }

        [InstalledGameFact]
        public void Ssmp_ExposesMapAndUsernameHooksWithInstalledUnityTypes()
        {
            using var context = new GameContext();
            var ssmp = context.LoadFromAssemblyPath(typeof(global::SSMP.Api.Client.IClientApi).Assembly.Location);
            var unity = context.Open("UnityEngine.CoreModule");
            const BindingFlags flags = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;

            var map = ssmp.GetType("SSMP.Game.Client.MapManager", true)!;
            var create = map.GetMethod("CreatePlayerIcon", flags, null,
                new[] { typeof(ushort), ssmp.GetType("SSMP.Math.Vector2", true)! }, null);
            Assert.NotNull(create);
            Assert.Equal("id", create.GetParameters()[0].Name);
            var entries = map.GetField("_mapEntries", flags);
            Assert.NotNull(entries);
            var entry = entries.FieldType.GenericTypeArguments[1];
            Assert.Equal(unity.GetType("UnityEngine.GameObject", true), entry.GetProperty("GameObject")?.PropertyType);

            var manager = ssmp.GetType("SSMP.Game.Client.PlayerManager", true)!;
            var change = manager.GetMethod("ChangeNameColor", flags);
            Assert.NotNull(change);
            var parameters = change.GetParameters();
            Assert.Equal(2, parameters.Length);
            Assert.True(unity.GetType("UnityEngine.Component", true)!.IsAssignableFrom(parameters[0].ParameterType));
            Assert.Equal(ssmp.GetType("SSMP.Game.Team", true), parameters[1].ParameterType);
        }

        [InstalledGameFact]
        public void InstalledGame_ExposesHeroAndCompassHooks()
        {
            using var context = new GameContext();
            var game = context.Open("Assembly-CSharp");
            var hero = game.GetType("HeroController", true)!;
            Assert.NotNull(hero.GetEvent("OnHeroInstanceSet", BindingFlags.Public | BindingFlags.Static));
            Assert.NotNull(game.GetType("GameMap", true)!.GetMethod("PositionCompassAndCorpse"));

            // If the type leaves Assembly-CSharp, the hook still works through the slow all-assembly lookup.
            var wideMap = game.GetType("InventoryWideMap", true)!;
            Assert.Same(wideMap, MapMaskHarmonyPatcher.FindWideMapType(game));
            Assert.NotNull(wideMap.GetMethod("UpdatePositions"));
            var transform = context.Open("UnityEngine.CoreModule").GetType("UnityEngine.Transform", true);
            Assert.Equal(transform, MapMaskHarmonyPatcher.FindCompassField(wideMap)?.FieldType);
            var position = wideMap.GetMethod("PositionIcon",
                BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            Assert.NotNull(position);
            Assert.Contains(position.GetParameters(), p => p.Name == "icon" && p.ParameterType == transform);
            Assert.Contains(position.GetParameters(), p => p.Name == "isActive" && p.ParameterType == typeof(bool));
        }
    }
}
