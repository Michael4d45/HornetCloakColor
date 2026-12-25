# Mask Lab

Use the desktop tool to train a profile, predict a grayscale cloak mask and inspect changes before saving. Training and prediction run locally on the CPU. The game, build and release package have no Python dependency.

## Launch

Run from the repository root. Use Python 3.12 with Tk support. With uv installed, the first two commands set up the local environment once.

```sh
uv venv --python 3.12 .venv
uv pip install -r tools/masklab/requirements.txt
.venv/bin/python tools/masklab/masklab.py
```

On Windows use `.venv\Scripts\python.exe` in place of `.venv/bin/python`. A regular Python virtual environment with pip also works. The command-line operations work without Tk.

## Choose examples

1. Put exported originals beside their matching masks in `CloakMasks`. For example, pair `Knight/atlas0-original.png` with `Knight/atlas0.png`. Original dumps are local and excluded from Git. The mod's debug settings include `DumpDiscoveredTextures` and `MissingMaskDumpAllowlist`.
2. Open **Train profile**, name the profile, and select trusted pairs. **Browse** can add multiple PNGs from other folders before you train. An ordinary `example.png` outside the dump naming convention pairs with `example-mask.png`. Check dimensions and alignment. Blank red channels count as unlabelled templates unless the exact artwork has been reviewed as cloak-free.
3. Start with a profile of similar artwork. For the local starter profiles, **Gameplay** uses Knight, Hornet CrestWeapon, Tools, Hornet CP1 and Hornet Patch atlases, **Effects** uses the cursed death and witch slash Texture2D sheets, and **All sheets** uses all eligible pairs. These profiles are local. Recreate them on another machine by selecting those groups. The training dialog omits reserved benchmark sheets.
4. Include several examples with the blur or glow you expect. Leave pink electricity black in training masks wherever it should keep its color. Check difficult edges manually. To update a profile, use **Load selected profile**, include any newly reviewed pairs and train again. Only reviewed masks should become training examples.

[reviewed_empty.json](reviewed_empty.json) records the second Spinner and Wood Witch atlases as confirmed no-cloak examples. Each entry names the source for reference. Mask Lab checks the fingerprint of the decoded RGBA artwork and requires a saved mask. A changed sheet with a blank mask needs a fresh review. Remove an entry and rebuild affected profiles to revoke it.

For custom skins, compare the pose, outline and interior details before transferring any labels. A matching silhouette can hide a different cloak boundary. Keep a separate profile for a different palette and test it on poses absent from training. The sprite filter and edge rules assume red or pink cloth. Compare with both options disabled when testing a different color.

Identical decoded RGBA sheets count once. Conflicting masks for identical artwork require choosing one example. Each profile stores the model, sampled features and source paths in `.masklab/profiles`. During review, a matching training sheet and all its exact copies are excluded by refitting from stored samples. Include at least two distinct sheets to audit a profile. Near-duplicate frames can still make agreement look high.

The pixel and edge samplers assign each pixel a repeatable priority from its sheet fingerprint and coordinates. A correction to a small region can change which examples qualify for each training group. Pixels elsewhere keep their priority. An edit to the original artwork changes the fingerprint. This sampling change takes effect on retraining, and previously built profiles remain usable.

## How the sprite filter works

**Sprite filter** is on by default. It uses transparency to split each sheet into groups of visible pixels connected through edges or corners. Touching sprites can merge. Disconnected parts of one character can split. No game metadata is needed.

During training, a group with any nonzero mask weight becomes a cloak example. Other groups on the same labelled sheet become negative examples. A second LightGBM model uses shape, opacity and color distributions to decide which groups likely have no cloak. All learned stages exclude the sheet being reviewed and its exact duplicates.

The classifier uses sprite shape, opacity, color distributions and the amount of white, dark red and pink in each group. Groups scoring below 0.20 are usually removed. The score is a ranking signal. The filter protects small or bright flashed sprites with strong color evidence. It can also veto saturated props with very little white, such as red drill bits. These decisions are reversible in the review desk. Groups under 64 pixels skip the classifier. Fully opaque sheets and profiles with fewer than ten examples of either class after exclusion skip sprite filtering.

## Edge and transparency model

New profiles include a separate LightGBM regressor trained on soft mask weights, the interior and exterior of a three-pixel boundary, and reddish pixels farther away. The model uses color ratios, opacity, local color averages weighted by opacity, and local contrast at 3, 7 and 15 pixels. The stored targets are grayscale mask values. The shader already applies source transparency. Multiplying the entire mask by alpha again would weaken blurry edges.

**Refine edges** is on by default. The first pixel model locates candidate cloth. The edge model revisits a two-pixel neighborhood of that prediction and partially transparent interiors. It can soften a hard edge but can miss an isolated fold if the first model misses the whole area. A profile needs at least 64 sampled soft pixels and some negative examples after exclusion. Otherwise it falls back to the first pixel model.

After regression, weak tint is reduced on brown straps and isolated dark outlines. A 5 × 5 neighborhood check reinforces confident red cloth and reduces weak spill near neutral surfaces or on faint outlines without nearby red. A smooth limit reduces excessive tint on nearly neutral dark edges. This extra calibration changes only partial weights, by at most 64 mask units. Existing edge profiles pick it up on their next prediction. A second segmentation pass ignores alpha of 8 or less to separate effects connected by faint pixels.

Before routing effects, a separate recovery pass checks each eligible sprite for gaps. It can restore a fully missed patch inside a large connected red fold when the model already recognizes at least 30% of that fold and at least 20 pixels in it. The pass uses the original prediction for every vote, so repaired pixels cannot spread coverage across a needle or into another sprite. It also checks for warm props and violet tendrils, limits changes on dark seams and tapers extra coverage on motion trails. Reviewed fold and outline decisions adjust weak votes separately. These rules were tuned using the known poses. Check new palettes and overlapping effects in the recolor previews before saving.

- A shape and color check identifies pink rings, including faint crescents and spins with a visible character in the center. It measures pink coverage separately, extends it into the faint fringe and keeps white highlights clear. With the sprite filter active it can also reject isolated bright slashes lacking dark fabric.
- Bright attack flashes can wash out the cloak and turn dark outlines pink. If most of a sprite has the characteristic red tint, white highlights and little transparency, the tool checks how much cloth the model found. It remaps the full sprite from the tint only if the model has found some cloth and predicted less than 95% of the estimated coverage. In a moderately lit flash with good overall coverage, it can still reduce tint on pale metal. It strengthens partial weights along the red border only if the model also falls short of 95% there. An intense flash can make the cloth as bright as the needle, so that local adjustment is disabled. The desk and audit report the number of corrected flashes.
- Faded poses with gray outlines can have uneven mask weights across a flat pink fill. The tool checks for a narrow range of low saturation on the predicted cloth. If most of that cloth has partial coverage, it caps bright patches using the lower fifth of the predicted fill weights. Extremely washed-out colors can also lower the cap. This pass never adds coverage. Inspect poses with a deliberate change of lighting across the cloak.

During edge refinement the tool also checks for overlapping effects on connected sprites. It requires model evidence for a red cloak first. At a magenta boundary, intermediate shades between the cloak and a pink light guide the coverage estimate. On a bright motion trail, nearby red pigment can recover coverage where a white streak washed out the cloth. The check protects opaque outlines, dark slashes, isolated white effects and other sprites in the same box. Compare **Black** and **Green** against the original to inspect the result. This step is part of **Refine edges** and works with existing profiles. The **Motion** toggle controls only the learned blur model.

On pale trails, an equal green and blue channel can make a faint red streak hard to distinguish from white metal. Where the first overlay estimate already predicts some coverage, nearby pink pixels can raise that estimate by up to 48 mask units. The correction stays below both the local pigment estimate and the smoothed ceiling. Pure white stays clear.

On mixed violet boundaries, the second pass checks the two sides of the rim separately. It reduces isolated purple tint on the dark side and recovers partial red folds beside strongly predicted cloth. This only runs near a violet effect with a band of intermediate colors. Inspect the grayscale coverage beside glowing tendrils and check the **Green** preview.

After the overlay check, a second 5 × 5 check uses only neighbors on the same connected sprite. It restores partial coverage on saturated folds next to confident cloth and reduces stray color on warm edges next to brown props. It also removes weak tint on neutral highlights. On washed-out sprites it preserves a small amount of coverage proportional to the remaining red pigment. It leaves empty and fully covered pixels unchanged. Swirl and flash handling and manual decisions still run afterward.

For sharp poses with dark outlines and bright highlights, the tool checks weak predictions along the ink. It removes faint spill on flat fills and restores dark red pixels only where several neighboring pixels support the cloak. On textured poses touching a large brown object, it gives extra weight to red folds while keeping the brown side clear. Gray shells and small bronze details can also appear warm. When there is little distinctly brown material or the cloak core is tiny, the extra coverage is limited by the remaining pigment. Strongly saturated red can still indicate a fold. Near-black pixels can look nearly identical with quite different mask weights, so compare the rendered color as well as the grayscale mask.

For blurred folds with dark outlines, this check looks for gradual pigment changes across predicted cloth and substantial translucency elsewhere on the sprite. This helps separate motion from shading on opaque props. Strong local support can restore up to 64 mask units on saturated pink highlights or 96 on dark, violet-tinged folds. Low opacity tapers the increase. This runs under **Refine edges** even when the learned **Motion** detector skips the pose. Existing profiles pick up the change on their next prediction. Saved masks stay unchanged.

On crisp poses with dark outlines, white highlights and a strongly predicted bright pink cloak, the tool also checks individual connected patches of pigment. This can fill a missing stripe inside a fold even if some pixels were predicted as zero. Each patch needs its own model evidence, so a needle crossing the cloth can separate two folds. Low opacity and weak pigment taper the fill. Inspect overlapping pink effects and shaded folds in **Green**, then check for tinted metal in **Black**.

These rules were tuned on the local artwork. Check swirls, flashes, red enemies and tools manually, especially on new art. Disable **Refine edges** to bypass the regressor and these adjustments.

### Retraining after a small ink review

Guarded version 7 ink profiles store the previous pixel and edge models alongside the retrained pair. With **Refine edges** enabled, Mask Lab checks dark pixels with partial coverage against corrected examples from other sheets. It matches the pixel's exact RGBA value and the sorted red and opacity values in its 3 × 3 neighborhood, ignoring separate sprites. Conflicting examples cancel the match. This is intentionally limited to familiar artwork.

For a match, the new prediction can move only toward the example weight and cannot pass it. Reducing coverage without a positive ink review requires at least two neighboring red-channel values of 64 or more. Increasing coverage requires a reviewed `ink-feather` or `ink-preserve` decision for the sprite and profile. With no match or with **Refine edges** off, the previous prediction stands. A matching sheet may require a second prediction pass. Both fits and the example lookup exclude the sheet under review, including identical copies.

Ordinary training stages a plain version 7 profile. Replacement checks compare it with the current profile, including any guarded version 7 protection. To reproduce a guarded ink update from two plain version 7 profiles, keep the original training order and a backup of the earlier mask PNGs under the same relative paths as in `CloakMasks`. From Python with `tools/masklab` on the import path, call `model.pack_reviewed_ink(prior, refit, target, previous_masks)` with four `Path` arguments. Use a staging directory and keep the profile filename for reviewed decisions. This helper checks the artwork and mask fingerprints for each changed sheet. Changes to region or motion training require a full rebuild. Check the frozen benchmark and the affected poses before promotion.

### Retraining after a spill review

Spill-guarded version 7 profiles keep the prior prediction as the starting point, including any ink checks above. With **Refine edges** enabled, a fresh pixel, edge and motion fit gets a second vote on isolated neutral marks of one to three pixels away from red pigment. Both predictions must give the entire mark at most 16/255 coverage. Each pixel needs at least two reviewed corrections within three units per RGB channel and 16 units of alpha. A nearby partial label vetoes removal. Matching marks are cleared. The other weights stay unchanged, including ambiguous flashes and soft folds. The review queues can still flag those regions.

Use `model.pack_reviewed_spill(prior, refit, target, previous_masks)` with a version 7 profile, a fresh plain version 7 refit in the same training order, a separate output, and the backup directory from the review. The helper verifies old and new mask hashes and requires unchanged region samples. It preserves the earlier predictors, including the motion model, and stores the new samples for independent review. All fits and the color lookup exclude the entire artwork under review. Run the same sprite, animation and frozen checks before publishing a staged profile.

### Retraining after a fade and transparency review

The local Gameplay, All sheets and Effects profiles use version 7 (or version 8 with a version 7 base). With **Refine edges** enabled, Mask Lab can reduce excess tint on pale fills. It learns from sprites with at least 100 reviewed reductions to one partial weight. For a matching dominant pink, it caps nearly opaque pixels within four RGB levels of that color at the reviewed weight plus four. Conflicting weights cancel the match. The cap leaves lighter mask weights and translucent rims alone.

With **Motion** also enabled, tall pale trails can use a separate cap. For each red minus green value, at least two other training sheets must provide examples. Mask Lab keeps the highest reviewed weight, including unchanged pixels, plus 12 levels of tolerance. The fresh prediction must also favor less coverage. The higher of the cap and the fresh prediction sets the limit. The previous predictor handles areas outside these checks and the earlier ink and speck checks.

Use `model.pack_reviewed_coverage(prior, refit, target, previous_masks)` with a version 7 profile and a fresh plain version 7 refit. Use the same training order and unchanged region samples. Supply the previous mask directory and a separate output as above. Compare individual sprites, animation flags and frozen cases before activation. These rules were tuned on reviewed artwork, so inspect unfamiliar effects visually.

## Motion blur model

**Motion** runs alongside **Refine edges** in version 7 and version 8 profiles. Switch Motion off and predict again to compare the same sheet without this stage. The command-line equivalent is `predict --no-motion`.

The detector checks connected sprites for a white highlight or head, a red fabric core, partial opacity and smooth red gradients. It discounts flat fills and sharp ink and skips mixed flash poses. Training includes nearby slashes so the model can see examples of blurred non-cloth. The specialist learns mask weights from the reviewed labels with LightGBM. It compares color and opacity in 5, 15 and 31 pixel neighborhoods and measures how far pigment extends horizontally, vertically and along both diagonals. Training holds out the same complete sheets and duplicates as the other stages.

The general motion model can only raise coverage within 15 pixels of existing model support on the same sprite. It tapers the increase near highlights. Neutral ink, pure white and transparent padding are protected. Swirl rules, sprite filtering and reviewed decisions still run afterward. Check the result on pale trails where an increase can spill onto adjacent artwork. The model cannot recover a fully missed cloak. It skips components under 1,024 visible pixels and boxes larger than 1,048,576 pixels. It falls back to ordinary edge refinement when training lacks sufficient positive, empty or partial samples. The JSON report records `motion_active` and the number of sprites refined before effect rules and filtering in `motion_sprites`.

### White streaks across translucent cloth

Effects and All sheets include an extra pass for tall, pale motion trails. Enable **Motion** and **Refine edges** to use it. Ordinary training now fits one small model per distinct qualifying artwork with enough partial, light and dark mask samples. The model uses RGB, opacity, pigment differences and local averages within the sprite. Profiles without these models retain their earlier behavior.

When reviewing an existing sheet, Mask Lab excludes its vote and all identical copies. At least three other models must remain. Each predicts a mask weight, and the pass can move the existing prediction toward their range in either direction. It leaves sharp crossings and nearly transparent pixels alone, and reduces the adjustment where the models disagree. This corrects the cloak weight while preserving the source alpha. Region exclusions still apply at the end. Inspect unfamiliar effects manually, especially where white light crosses a dark seam.

### Neural Residual U-Net profiles (version 8)

With optional PyTorch installed in `.venv` (CUDA GPU recommended, CPU supported), `masklab.py train` can build a **version-8 K-fold Residual U-Net** (`neural.py`) on top of an existing base profile (or standalone for non-red custom skins):

```sh
.venv/bin/python tools/masklab/masklab.py train "All sheets" --neural
.venv/bin/python tools/masklab/masklab.py train "CustomSkin" --neural --standalone --steps 1200
```

Each fold takes 8 shader-aware input channels (`RGBA`, red excess, `B - G`, saturation, and the shader's `s_ref = 0.44` white-overlay decomposition) plus the strictly held-out base prior and its gradient, predicts probability-space residual refinements with 4× dihedral test-time augmentation, gates updates by ensemble+TTA agreement, and preserves zero spill on rejected islands. Known training sheets predict with their strictly held-out fold; unseen artwork uses the full fold ensemble. All existing replacement safety gates (`safety.py`), benchmarks, and desktop review tools work transparently with version-8 profiles.

## Inspect a prediction

Select a sheet and profile, then click **Predict**. The summary identifies the active review. After changing a selection, click **Predict** again to start another review.

- **Existing mask** opens in Difference view. Teal shows proposed increases and orange shows decreases. Your draft begins as a copy of the existing mask. **Next** jumps to the 128 × 128 region with the largest total absolute difference, then moves down the list. **Use prediction in box** accepts that region into the draft. **Restore box** returns it to the starting draft.
- **New sheet or unreviewed blank template** opens with the prediction as the draft. There is no reference score. Regions with intermediate weights and substantial predicted coverage come first. Inspect the entire original as well. A missed cloak can have no predicted pixels and no ranked region.
- The menu beside **Fit sheet** switches between **Overlay**, **Cyan**, **White**, **Black**, **Green** and **Blue**. **Four colors** in the review queue jumps to the strongest local disagreement in each sprite. Each jump picks the color with the greatest overall impact on that sprite. Switch between Existing and Prediction to inspect the change, then check the other colors before accepting.
- **Cyan** previews the recolor on Existing, Prediction, Draft and the two intermediate views. It uses the shader's hue shift with hue 0.5, saturation multiplier 1.8, unchanged brightness and full strength, before scene lighting or flashes. Compare views at native resolution or above for fine edges.
- **Tint changes** turns on that preview and ranks regions by the visible difference between Existing and Prediction. It sums the largest absolute RGB channel change per pixel after applying sprite opacity and rounding to 8 bits. This keeps black ink differences from dominating the queue. It appears only when the tint changes visibly and a reference exists. Staged reports include the same order in `tint_tiles_xy`. Use **All regions** to inspect differences hidden by this choice of tint.
- **Edge changes** in the region selector ranks the differences between **Before edges** and **Before filter**. When filtering is off, compare with **Prediction**. The selector only offers queues with changes. Choose **All regions** to return to the main review.
- **Filter changes** ranks the areas most affected by sprite rejection. Compare **Before filter** with **Prediction**. **Recover filtered pixels** copies back just the suppressed values inside the current box. Turn off **Sprite filter** and run **Predict** again to bypass this step for the entire sheet.
- In **Edit draft**, select **Clear sprite** to erase one connected island with a click. **Recover sprite** restores that island from the unfiltered pixel prediction. Check for touching artwork and use Undo if needed.
- Zoom with the wheel and pan with right-drag. Compare Original, Prediction, Draft and Draft mask at the same position. Use Paint, Erase or Copy prediction for local edits. Undo retains six edits. **Use entire prediction** replaces the working draft.
- **Approve and save** shows the draft and asks for confirmation of the destination. The saved file is an 8-bit grayscale PNG. The tool checks for changed artwork and mask weights and stores the previous file as `before.png` in the displayed review directory. To revert, copy that backup over the saved mask. Closing without saving discards the draft.

Edge error is the mean absolute difference in mask units (0–255) on visible pixels where the existing mask varies within a 5 × 5 neighborhood. Lower values indicate closer agreement. The audit also reports error on soft mask pixels (weights 1–254) and translucent edges (source alpha 1–244). Groups without samples have no score.

Overlap is soft intersection over union on visible pixels, computed as the sum of smaller weights divided by the sum of larger weights. Added and removed counts use a threshold of 128. The values compare the model output with the existing mask before draft edits. Low agreement flags a place to look. Either the model or the existing mask could be wrong.

## Four-color checks

White exposes dark edges, black reveals missed highlights, green makes leftover pink easy to see, and blue helps spot tint on nearby artwork. These previews simulate full strength with the default texture saturation boost before lighting and flashes. They preserve source opacity and use the [game color settings](../../src/HornetCloakColor.Protocol/ColorMath.cs) for the four pure color picks. White desaturates and raises value by a factor of 1.38, black keeps 18% value, and green and blue shift hue with the original texture saturation and 1.38 value multiplier. Value is capped at full brightness.

Each staged prediction includes `colors.png` for the top eight sprites and a full `color_checks` ranking in `review.json`. Each row lists the sprite box, review center, mean visible change per color and the strongest color. For each pixel, the score uses the greatest absolute RGB change across all four previews. The highest sum in a 25 × 25 window sets the sprite priority, so small fringes on a large pose still surface. On new artwork the queue uses intermediate mask weights and some confident coverage to suggest places to look. Those scores are review priorities only. A fully missed sprite can be absent.

For a longer review, run the following command and compare each numbered page with its matching `.colors.png`. The same decision and approval steps apply as in [manual review](#manual-review-for-automation).

```sh
.venv/bin/python tools/masklab/masklab.py triage Gameplay "CloakMasks/Hornet CrestWeapon Whip Cln/atlas0-original.png" --mode colors --limit 24
```

## Learned error review

With the local detector installed, use **Predict** and select **Prediction risk** or **Saved risk** in the review desk. **Next** jumps to the highest ranked 32 × 32 region. The yellow box limits the copy, restore and recovery actions. A missing mask still gets a prediction queue, even on a sprite with no predicted coverage. The queues describe the initial prediction and saved mask. Predict again after saving edits.

For read-only inspection outside the desk, run the following from the repository root.

```sh
.venv/bin/python tools/masklab/masklab.py scan Gameplay "CloakMasks/Hornet CP1 Cln/atlas0-original.png" --limit 12
```

Each folder under `.masklab/risks` contains all scores in `risks.json` and zoomed PNGs for the first few regions in each queue. Higher scores suggest a larger correction. They are not probabilities. The cue describes a prominent feature of the region. A separate count shows how many visible pixels differ between masks. Neither disagreement nor a high score proves that a mask needs changing.

### Teaching the detector

Supply earlier masks under the same relative paths as today's reviewed PNGs in `CloakMasks`. Optionally include independent predictions from prior audits. A prediction tree must use the original filenames, including `-original.png`, for the predicted grayscale images. Use the same artwork and packing throughout. The loader checks dimensions, which cannot detect repacked sprites of the same size. Each option is repeatable.

```sh
.venv/bin/python tools/masklab/masklab.py train-detector --before path/to/previous/CloakMasks --proposals path/to/held-out-predictions
```

Use at least five distinct labelled sheets with history and distribute corrections across multiple sheets. The learner skips benchmark sheets and duplicate artwork. Its inputs describe the artwork and the single mask being scored, including opacity, boundary gradients, pink pigment, dark ink, unmixed shader overlay/impact, soft-transition roughness, visible-pixel densities, 3 × 3 neighboring tile context, and local frame changes in indexed clips contained in that sheet. Current reviewed labels enter the loss only. For each region, the target sums the strongest channel change over the four test recolors at each pixel, plus one thirty-second of the absolute mask difference to retain dark seams. LightGBM fits a listwise `rank_xendcg` ranker over 300 boosting rounds (chunking sheets above 4,000 tiles), weighting prediction examples four times historical revisions. Validation averages each group separately without this weighting.

The local archive `.masklab/detector.npz` contains five validation models and one model for new artwork. Known sheets use the model trained without their group, including all historical versions and identical copies. The companion JSON records the fraction of cost found in the first tenth of visible regions. It averages that fraction across examples with any cost separately for historical edits and predictions. The uncertainty baseline ranks by the sum of partial mask weights' distances from the nearest endpoint. Detector training is independent of profile retraining and does not update any cloak mask.

## Batch operations

```sh
.venv/bin/python tools/masklab/masklab.py train "All sheets"
.venv/bin/python tools/masklab/masklab.py audit "All sheets"
.venv/bin/python tools/masklab/masklab.py predict "All sheets" "CloakMasks/Knight/atlas1-original.png"
.venv/bin/python -m unittest discover -s tools/masklab
```

`train` stages a new profile or a checked replacement. An existing name reuses its training list by default. A new name starts from all exports. Pass original paths after the name to specify a different list. `audit` ranks each distinct training sheet by increasing agreement in `.masklab/<profile>.csv`. `first_x` and `first_y` locate the first review region. Compare `before_filter_iou` with `soft_iou` to assess the filter. At a threshold of 128, `extra_pixels_filtered` counts proposed additions the filter prevented and `matching_pixels_lost` counts pixels the model and mask previously agreed to include. Inspect the PNG in the `preview` column. The **Edges** row shows the top refinement. The **Filtered** row shows the largest change, **Check loss** flags potential lost coverage and **Review** shows the top remaining region. Rows appear when applicable. `predict` accepts one or more paths, stages a candidate PNG and JSON report per sheet under `.masklab/reviews`, and leaves source files untouched. The review folder includes `comparison.png` and, when applicable, `coarse.png` and `unfiltered.png` for the two earlier stages. Use `predict --no-edges` to retain sprite filtering while skipping refinement. Use `predict --pixels-only` for just the initial pixel model. Reopen the same sheet and profile in the desktop tool to review it.

The model uses LightGBM regression on color, opacity, color differences and local averages at 5, 17 and 49 pixels. Sampling includes soft edges and reddish background pixels. The prediction maps values below 0.40 to black and above 0.74 to white with a linear transition to reduce faint color spill. These values are a tuning choice. The model sees local texture and color, so similarly colored effects, motion blur and unusual lighting can confuse it. Existing fully transparent padding is preserved. The overlay is a selection preview. Verify the final lighting and animation in game.

## Animation consistency

Select a profile in the desk and open **Animation review**. On first use, select the installed `Hollow Knight Silksong_Data` folder. Only the index builder needs the optional UnityPy dependency. Enter part of a clip name or leave it empty for a full run. Clear the comparison checkbox to review saved masks against the original art. A comparison runs the profile with standard filters and reviewed decisions, including the usual training sheet exclusions. The desk leaves unsaved edits alone.

The same workflow is available on the command line. Rebuild the index after changing game versions or replacing the exported atlases. Use originals from the same build because even an atlas of the same size can be repacked.

```sh
uv pip install UnityPy==1.25.4
.venv/bin/python tools/masklab/masklab.py animation-index "/path/to/Hollow Knight Silksong_Data"
.venv/bin/python tools/masklab/masklab.py animate --clip "Knight / Run" --clip "SpinBall"
.venv/bin/python tools/masklab/masklab.py animate --profile Gameplay --limit 20
```

The importer reads clip order, timing, pivots and packing from the local Windows game bundles. It includes resolvable multi-frame hero clips with matching originals under `CloakMasks`. All preview pixels come from those originals. A separate filename fallback accepts small, consecutive four-digit Texture2D frames of identical dimensions and marks its assumed 12 fps. Clip playback omits dynamic layering, scene lighting and runtime speed changes.

Open the printed `review.html` file locally. Use the bars to seek, the arrows to step, or **Play** at ⅛× through 1×. Click a pixel to zoom both views together and click again to reset. Try white and black to inspect soft edges, green or blue to spot residual pink, and **Original** to check the underlying motion. The player repeats one-shot clips for inspection. Only real loop boundaries count in the audit. The number next to a clip is its largest local change across the available layers. Each bar shows the strongest transition into that frame. A marked top edge indicates a flag.

Each run creates a separate folder under `.masklab/animations`. The HTML embeds the selected artwork and can be large. Use `--limit` to keep only the highest-scoring clips in playback. The adjacent `audit.json` always covers every matching clip. Filter by name with `--clip` to reduce processing time. Missing masks and unreviewed blank templates have no saved score. The comparison can still show a prediction.

### Reading the flags

- **Local change** estimates how visible a mask jump would be on similar artwork. The check aligns pivots and estimates motion from the original pixels, comparing color, alpha and nearby details. Unmatched regions contribute no evidence. For each match it measures the strongest change across four tints, weighted by opacity and match quality. The score is the highest 13×13 average in 8-bit color units. A score of 8 or more prompts review. The reported point is a changed pixel in that window on the destination atlas.
- **Stable pigment** cross-checks local flags. It repeats the score with more weight on pixels where the red minus green signal, adjusted for opacity, stays similar both at that pixel and in a 5×5 neighborhood. A moving white highlight can produce a large raw change as pink fades underneath it. If the second score is much smaller, check the original artwork for that motion. The raw score, ranking, location and flags remain available. A low second score alone cannot rule out a missed mask.
- **Coverage** estimates how much of the darker red cloth-like pigment the mask covers. **Pink** estimates how much pink pigment escapes the mask. A shift of 25 percentage points triggers either flag. **Soft** tracks the fraction of visible mask weight carried by partial values and flags shifts of 35 points. A dash means insufficient evidence. Pink props, electrical effects, intentional flashes and rapidly changing strokes can trigger these checks.
- Check neighboring frames before acting. The audit never propagates pixels or writes masks. For an actual error, use the displayed sheet and coordinates in the desk or follow [manual review](#manual-review-for-automation). Run the affected clip again after approval.

Custom sheets can use `animate --index my-clips.json` without UnityPy. Use sheet paths relative to `CloakMasks`, exclusive right and bottom box coordinates, and the displayed top left of each trimmed frame relative to a shared pivot. Set `loop` to a zero-based repeat point or omit it for a one-shot clip. The optional `packed` flag undoes tk2d counterdiagonal packing.

```json
{"clips": [{"name": "Custom run", "fps": 24, "loop": 0, "frames": [
  {"name": "step1", "sheet": "Custom/run-original.png", "box": [0, 0, 80, 96], "origin": [-40, -96]},
  {"name": "step2", "sheet": "Custom/run-original.png", "box": [80, 0, 156, 95], "origin": [-38, -95]}
]}]}
```

## Fixed benchmark

Run this check after changing training examples, model features, thresholds or filtering. It evaluates 14 cloak sprites and four negative controls from Coral Tendril, Dustroach, Whip and Swamp Barnacle. The [case list](benchmark/cases.json) records the crop, review rationale and fingerprints. Each grayscale reference is a separate, frozen mask for one connected sprite. The original RGBA exports must be available at the listed paths under `CloakMasks`.

```sh
.venv/bin/python tools/masklab/masklab.py benchmark "All sheets"
.venv/bin/python tools/masklab/masklab.py benchmark "Gameplay" --against "tools/masklab/benchmark/baseline/Gameplay.json"
```

### Automatic replacement checks

The desktop trainer and `train` use the same checks. Every replacement backs up the active profile and trains a candidate in a separate directory. Both use the same filename so profile-specific review decisions still apply. The active profile stays available during the run. Use `--guard-against` to add a second, explicitly saved benchmark to the automatic comparison.

```sh
.venv/bin/python tools/masklab/masklab.py benchmark Gameplay
.venv/bin/python tools/masklab/masklab.py train Gameplay --like Gameplay --guard-against .masklab/benchmarks/Gameplay.json
```

The checks run before publishing a replacement.

1. Compare the candidate to a fresh benchmark of the current profile. Reject lower overlap, greater tint, worst-color, edge, soft or translucent error on any case, and any negative-control spill.
2. Run both profiles with reviewed decisions on the exported sheets and their training paths. Use the existing leave-one-sheet-out behavior. Compare visible pixels on each connected sprite separately. An increase in total absolute mask error, four-color impact, edge error, partial-weight error, translucent edge error or spill onto empty pixels blocks replacement. Unlabelled sheets have no saved-mask score.
3. If the clip index exists, compare both sets of predictions over the same transitions. Any new flag on a clip, frame pair and check blocks replacement.
4. Recheck the inputs and profile fingerprints. Only a passing candidate replaces the active archive atomically. A failed check keeps the entire previous profile, including its behavior on unseen artwork.

Inspect `.masklab/retraining/<profile>/<timestamp>/checks.json` for the result and changed sprite boxes. The run folder retains the previous profile, candidate, benchmark reports and previews. Positive deltas in the sprite report are increases in error. A new profile has no previous predictions and runs the frozen checks when the four stock source sheets are available. For a custom profile created without those sheets, the archive records that the benchmark was skipped so it can still be retrained without them (while still running full sprite and animation audits). Replacements of benchmarked profiles always require the benchmark and the previous training pairs.

- Training automatically excludes the four whole sheets, identical copies and sheets containing an exact repacked benchmark sprite. This applies to all four learned stages. Profiles predating the split need rebuilding before scoring. Predictions on a reserved sheet still work normally.
- The benchmark disables saved sprite decisions and scores only the verified island. Edits to working masks cannot silently change the answers. A different source, sprite identity, reference mask or benchmark version invalidates the relevant comparison.
- The JSON and PNG under `.masklab/benchmarks` contain per-case scores and crops ranked by tint error. The optional comparison reports current minus baseline. Inspect rows with falling overlap or rising errors. The three recorded baselines use the same exclusions with the training labels from before this audit. Keep a separate copy of any local result you want to compare later.
- Mean soft IoU gives each positive sprite equal weight. Error means include only cases with samples in the relevant region. Tint error averages the largest absolute channel difference per visible sprite pixel in the cyan preview, in 8-bit units. Negative spill sums stray mask weight divided by 255, so even weak false positives count.

The additional `.colors.png` ranks cases by `worst_color_mae`, the mean of the largest absolute channel error across the four colors at each visible pixel. The four individual color errors and this aggregate use 8-bit RGB units and give each case equal weight. Older baselines compare only the fields they contain. To isolate the effect of the specialist, run both commands with the same profile.

```sh
.venv/bin/python tools/masklab/masklab.py benchmark Gameplay --no-motion
.venv/bin/python tools/masklab/masklab.py benchmark Gameplay --against .masklab/benchmarks/Gameplay.no-motion.json
```

These cases were reviewed on existing artwork that informed earlier development. They provide a fixed regression check for future changes. They cannot establish accuracy on a new style. Avoid tuning rules on individual cases. If a reference needs correction, review it independently, update its fingerprint, rebuild the profiles and establish new baselines.

## Manual review for automation

Use this workflow for a visual review from the command line. Run it from the project root. A profile audit measures model and effect-rule agreement without any remembered decisions. Normal predictions, the desk and triage also apply reviewed decisions while the sprite filter is on.

```sh
.venv/bin/python tools/masklab/masklab.py triage "All sheets" "CloakMasks/Tools Cln/atlas0-original.png" --mode empty
.venv/bin/python tools/masklab/masklab.py triage "Gameplay" "CloakMasks/Knight/atlas1-original.png" --mode translucent --limit 36
```

1. Open the printed review folder. Inspect each numbered sprite on the page PNGs. The columns show the original, saved coverage, proposed coverage and changes. Teal in the last column means an increase and orange means a decrease. The default mode ranks total change. Colors mode ranks the local visual impact across all four previews. Empty mode isolates additions to completely unmasked sprites. Translucent mode ranks changes where source alpha is below 245. A new sheet uses zero as the starting point for ranking only. Also inspect the full sheet for omissions.
2. In the corresponding `cases.json` item, set `decision` and add a `note` explaining the visual evidence. Use `keep`, `defer` or leave `pending` for no change. Use `extend` to add coverage while protecting stronger existing pixels, or `accept` to replace the whole connected sprite with the proposal. Review edge colors at full resolution before accepting. For mixed results use the desktop editor. New sheets require full draft review in the desk.
3. Use `retain` when the Before filter image shows real cloak coverage that the filter removed. This preserves the model’s unfiltered output for the matched sprite. Use `exclude` for a confirmed non-cloak sprite. If two objects touch, add a `rect` array of left, top, right and bottom offsets from the top left of the sprite box. Right and bottom are exclusive. Exclusions are rejected if they overlap any saved weight. The exact visible sprite shape and RGBA must match again, even if it moves in a repacked atlas. Nearby sprites in the bounding box are unaffected.
4. Run the dry run and check the changed pixel and exclusion counts before applying. The tool rechecks the artwork, mask, prediction and each selected sprite. A written review saves a receipt and mask edits have a backup. The original review is stale after a mask edit.

```sh
.venv/bin/python tools/masklab/masklab.py resolve "$review/cases.json"
.venv/bin/python tools/masklab/masklab.py resolve "$review/cases.json" --write
```

When two dark edges look alike, check the saved mask and the rendered color at high zoom. Choose an ink treatment in the `decision` field and add a review note.

- `ink-preserve` keeps weak predictions through the black line of a shadowed interior fold.
- `ink-outline` clears faint spill and skips the extra ink lift on bare outlines.
- `ink-feather` adjusts partial weights on soft seams. It keeps more cloth in nearly black midtones and reduces spill where the neighboring cloth barely supports a thin red edge. It leaves the ordinary trim in place on the far side of a warm prop.

These choices affect future predictions with the sprite filter and **Refine edges** on. The dry run reports `ink_styles`. Re-run the prediction to inspect the result before approving any mask change.

Ink decisions are scoped to the profile name because models can disagree on faint pixels. Each one requires a match on the whole visible sprite, even after repacking. A renamed profile needs a new review. Benchmark poses cannot be assigned an ink style. These choices leave saved masks untouched and never fill empty predictions. To undo one, remove the corresponding profile from the sprite’s `ink` object in [reviewed.json](reviewed.json). Remove the sprite entry when that object becomes empty.

Other reviewed decisions in [reviewed.json](reviewed.json) take effect across profiles without retraining. The reviewed Warrior opening crescent, two blurred Grind sprites and three SpinBall cloak arcs have `"stroke": true` entries. With the sprite filter and edge model active, these exact matches use the same pink stroke estimator as the spin rings. This can recover a completely empty prediction. It reads the original sprite and leaves any separate component inside the same box untouched. Remove an entry to revoke it. To measure their effect, compare a normal prediction with `predict --ignore-decisions`. Check `reviewed_matches` in the staged JSON. A different frame or changed artwork may need a new decision.

After a mask edit, retrain each affected profile. Review the check report and verify the compiled mask tests. To include a newly approved sheet, add it in the desktop training dialog.

```sh
.venv/bin/python tools/masklab/masklab.py train Gameplay
.venv/bin/python tools/masklab/masklab.py audit Gameplay
```
