using System.Collections.Generic;
using HornetCloakColor.Client;
using HornetCloakColor.Protocol;
using Xunit;

namespace HornetCloakColor.Tests
{
    public class MaterialLifecycleTests
    {
        private sealed class FakeMaterial
        {
            public string Name { get; }
            public bool Alive { get; set; } = true;
            public FakeMaterial(string name) => Name = name;
        }

        [Fact]
        public void DimensionRejectionCache_BlocksSameSizeAndRetriesWhenTextureResizes()
        {
            var cache = new MaskCache.DimensionRejectionCache();
            var key = new MaskCache.MaskCacheKey(101, "Knight", "atlas0");

            Assert.False(cache.IsRejectedFor(key, 1024, 1024));
            Assert.True(cache.ShouldRetryAndClear(key, 1024, 1024));

            // Record dimension mismatch for an in-place resized texture -> suppresses retry loop at 512x512.
            cache.Record(key, 512, 512);
            Assert.True(cache.IsRejectedFor(key, 512, 512));
            Assert.False(cache.ShouldRetryAndClear(key, 512, 512));

            // Once the texture resizes back to 1024x1024, rejection clears and lookup retries.
            Assert.False(cache.IsRejectedFor(key, 1024, 1024));
            Assert.True(cache.ShouldRetryAndClear(key, 1024, 1024));
            Assert.False(cache.IsRejectedFor(key, 512, 512));

            // Explicit removal clears recorded rejections (e.g. during transient eviction).
            cache.Record(key, 256, 256);
            cache.Remove(key);
            Assert.False(cache.IsRejectedFor(key, 256, 256));
        }

        [Fact]
        public void SpriteRendererTint_ClassifiesOwnCloneInstancesAndSourceSwapsWithoutNameGrowth()
        {
            Assert.Equal("Sprites-Default (CloakSpriteRecolor)", CloakSpriteRendererTint.FormatCloneName("Sprites-Default"));
            Assert.Equal(
                "Sprites-Default (CloakSpriteRecolor)",
                CloakSpriteRendererTint.FormatCloneName("Sprites-Default (CloakSpriteRecolor) (Instance)"));
            Assert.True(CloakSpriteRendererTint.IsCloakCloneName("Sprites-Default (CloakSpriteRecolor) (Instance)"));
            Assert.False(CloakSpriteRendererTint.IsCloakCloneName("Sprites-Default"));

            // Initial bind creates a clone.
            Assert.Equal(
                CloakSpriteRendererTint.SpriteMaterialAction.CreateClone,
                CloakSpriteRendererTint.ClassifyMaterialChange(
                    hasClone: false, isSameCloneRef: false, isSameOriginalRef: false, sharedIsOwnClone: false));

            // Re-applying with our own clone reference reuses it.
            Assert.Equal(
                CloakSpriteRendererTint.SpriteMaterialAction.ReuseClone,
                CloakSpriteRendererTint.ClassifyMaterialChange(
                    hasClone: true, isSameCloneRef: true, isSameOriginalRef: false, sharedIsOwnClone: false));

            // Returning to the same original source after Restore() reuses the existing clone.
            Assert.Equal(
                CloakSpriteRendererTint.SpriteMaterialAction.ReuseClone,
                CloakSpriteRendererTint.ClassifyMaterialChange(
                    hasClone: true, isSameCloneRef: false, isSameOriginalRef: true, sharedIsOwnClone: false));

            // Unity renderer.material duplication of our clone syncs properties in-place without re-cloning.
            Assert.Equal(
                CloakSpriteRendererTint.SpriteMaterialAction.SyncOwnInstance,
                CloakSpriteRendererTint.ClassifyMaterialChange(
                    hasClone: true, isSameCloneRef: false, isSameOriginalRef: false, sharedIsOwnClone: true));

            // Swapping to a genuinely different source material updates the existing clone in-place.
            Assert.Equal(
                CloakSpriteRendererTint.SpriteMaterialAction.UpdateCloneFromNewSource,
                CloakSpriteRendererTint.ClassifyMaterialChange(
                    hasClone: true, isSameCloneRef: false, isSameOriginalRef: false, sharedIsOwnClone: false));
        }

        [Fact]
        public void MaterialPool_ReusesClonesAcrossRepeatedAtlasSwapsWithoutLeaking()
        {
            var pool = new CloakMaterialPool<FakeMaterial>();
            var atlas0 = new FakeMaterial("atlas0");
            var atlas1 = new FakeMaterial("atlas1");
            var atlas2 = new FakeMaterial("atlas2");

            var createdCount = 0;
            FakeMaterial Factory(FakeMaterial src)
            {
                createdCount++;
                return new FakeMaterial($"{src.Name} (CloakRecolor)");
            }

            FakeMaterial? firstClone0 = null;
            for (var i = 0; i < 500; i++)
            {
                var src = (i % 3) switch { 0 => atlas0, 1 => atlas1, _ => atlas2 };
                var maskId = 100 + (i % 3);
                var clone = pool.GetOrCreateClone(src, maskId, Factory, m => m.Alive);
                if (i == 0) firstClone0 = clone;
                if (i % 3 == 0) Assert.Same(firstClone0, clone);

                Assert.True(pool.TryGetSourceMaterial(clone, out var resolvedSrc));
                Assert.Same(src, resolvedSrc);
            }

            Assert.Equal(3, createdCount);
            Assert.Equal(3, pool.Count);

            var destroyed = new List<FakeMaterial>();
            pool.DestroyAll(m => { m.Alive = false; destroyed.Add(m); }, m => m.Alive);

            Assert.Equal(3, destroyed.Count);
            Assert.Equal(0, pool.Count);
        }

        [Fact]
        public void MaterialPool_PrunesClonesWhenSourceMaterialIsDestroyed()
        {
            var pool = new CloakMaterialPool<FakeMaterial>();
            var sceneAtlas = new FakeMaterial("sceneAtlas");
            var persistentAtlas = new FakeMaterial("KnightAtlas");

            var c1 = pool.GetOrCreateClone(sceneAtlas, 1, s => new FakeMaterial(s.Name + " clone"), m => m.Alive);
            var c2 = pool.GetOrCreateClone(persistentAtlas, 2, s => new FakeMaterial(s.Name + " clone"), m => m.Alive);

            sceneAtlas.Alive = false;
            var destroyed = new List<FakeMaterial>();
            pool.PruneDead(m => m.Alive, m => { m.Alive = false; destroyed.Add(m); });

            Assert.Single(destroyed);
            Assert.Same(c1, destroyed[0]);
            Assert.Equal(1, pool.Count);
            Assert.True(c2.Alive);
            Assert.True(pool.TryGetSourceMaterial(c2, out var src2));
            Assert.Same(persistentAtlas, src2);
        }
    }
}
