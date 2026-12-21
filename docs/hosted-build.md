# Hosted WebView build plan

Build on GitHub-hosted Linux using the same pinned Debian 13 image and build commands as the local build. Release publication follows verification of the candidate APK and its license material.

## Run a candidate build

Select **Build WebView** in GitHub Actions and choose the branch to build. The x86_64 and arm64-v8a checkboxes are both enabled by default. Both builds use the same Linux x86_64 host toolchain and the same source cache preparation job. On a stage cache miss, each build runner prepares the source tree and SDK from the repository locks before running GN. The hosted and local paths share the [input preparation script](../scripts/intake.py).

The inputs job fills the private GHCR source caches on a miss, including when both build plans are reused. The Chromium source cache is tagged by Chromium commit. The build-input bundle is keyed by its immutable inputs and the Chromium commit, which supplies the npm lock. The inputs job uses the shared per-download cache for eligible third-party URLs, so an unchanged dependency can be reused across bundle revisions and branches. Build jobs pull the two source archives by OCI digest and verify their contents against the locks before extraction. Each runner downloads SDK Platform, Build Tools, system stubs and NDK from their pinned releases as needed, verifies their digests, and applies the patches from its own checkout.

Find the x86_64 candidate and its license material in `apk.tar.zst` and the ARM64 candidate in `apk-arm64-v8a.tar.zst` in the branch's draft Release. APK verification runs after the upload and also runs when an APK is reused.

After all selected APKs pass verification on `main`, one job publishes their `aosstudio-webview-<abi>.tar.zst` archives to the `latest` Nightly prerelease. Each archive contains the APK, NOTICE and SPDX inventory. A single-ABI run updates only its own Nightly asset.

## Publish a versioned release

Run **Release** on `main` with a positive `build_revision`, starting at `1`. The workflow reads the Chromium version from the [input lock](../locks/inputs.json). It checks the NOTICE and SPDX inventory and verifies the APK version, package, target SDK, ABI, alignment and signing certificate for both Android targets. If a single-ABI build left the other package on an older version, update that package in Nightly first.

Release copies both verified archives to `v<chromium-version>-<build_revision>` without recompiling Chromium. It shares a publication queue with Nightly. Repeating the same release skips identical files. Use a new revision for changed packages.

## Stage boundaries

The local Chromium 156.0.8078.93 build for Android API 37.0 x86_64 recorded 45,723 Ninja actions for `apks/SystemWebView64.apk`. Action times below are summed across parallel work and describe the local build. GitHub job durations remain to be measured.

| Stage | Prerequisites | Actions | Summed local action time | Outputs |
| --- | --- | ---: | ---: | --- |
| Prepare | Pinned sources, toolchain and GN configuration | 11,524 | 7.515 h | Build graph, generated sources and headers, host tools, and shared native prerequisites |
| Native compile matrix | Prepare | 29,791 | 45.042 h | 24 batches of Android object files |
| Java and resources | Prepare | 2,437 | 0.190 h | R8 DEX and optimized resources |
| Native link | All native batches and prepare | 1,970 | 0.145 h | `libwebviewchromium.so` and its link inputs |
| Package APK | Native link and Java and resources | 1 | 0.001 h | `SystemWebView64.apk` |

Preparation brings forward 1,556 Android objects needed by resource compilation and DEX generation, as well as the remaining actions shared by Java and native linking. For example, the resource target depends through GN's order-only edges on the Crashpad handler trampoline, which reaches Perfetto objects. With that closure in preparation, no declared dependency runs between native batches or from the Java job to native linking. Preserve the 48 additional checks and wrapper actions reached by the public `system_webview_apk` target when validating the completed APK.

## Job sizes and feedback

The planning job emits both compile matrices from the Ninja stage plan. The workflow expands their stage lists with `fromJSON`. Preparation and linking use those same lists to locate their prerequisite assets, including when the plan comes from the branch's draft Release.

Balance native batches by recorded Ninja action times. Blink contributes 9,125 objects and about 45% of native batch time, so split its objects across batches. The layouts below cover the same objects with no declared dependencies between batches.

| Native jobs | Summed action time per job | Raw primary objects per job |
| ---: | ---: | ---: |
| 8 | 5.63 h | 398–631 MiB |
| 16 | 2.82 h | 180–342 MiB |
| 24 | 1.88 h | 118–233 MiB |
| 32 | 1.41 h | 74–187 MiB |

The workflow uses 24 batches and balances targets by source directory using a profile from the pilot. Against the pilot's per-action timings, these batches range from 1.79 to 1.92 summed action-hours. That gives about 27–29 minutes of idealized compile work with four workers at the recorded rates. GitHub Free permits 20 concurrent standard jobs, so account for queueing when measuring a full run. Evaluate 32 batches if individual jobs remain too slow and repeated setup and transfer costs are small. [Runner specifications](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#standard-github-hosted-runners-for-public-repositories) · [Concurrency limits](https://docs.github.com/en/actions/reference/limits#job-concurrency-limits-for-github-hosted-runners)

Split preparation as well. The first job builds the prerequisites of the preparation object files. Four jobs then compile 4,905 independent host and Android objects. The final preparation job completes the remaining archives, tools, and generated outputs. The stages account for 0.87 summed action-hours in the first job, 1.46–1.57 per compile job, and 0.60 in the final job. The static split covers the original 11,524 preparation actions.

The standalone CI workflow runs lint. The manual Build starts with the toolchain job. After source staging and GN generation, the compile smoke job runs in parallel with full preparation. The selected zlib, base, and Blink Mojo objects exercise both direct compilation and generated C++ inputs. Their combined cold Ninja closure is 4,478 actions and 1.45 summed action-hours, or about 22 idealized minutes with four workers at the recorded rates. Measure checkout, download, GN and compile separately. Use the smoke job for fast feedback on build input changes, and keep the full compile matrix for APK builds.

The final link invocation took 53.5 seconds locally. Its full input inventory spans 34,267 files and 4.14 GiB before toolchain, resources and debug sidecars.

## Reuse between commits

Store reusable Debian build output in one draft GitHub Release per branch. Both ABIs share `toolchain-x86_64-aarch64.tar.zst`. Stage assets use names such as `plan.json` and `native-07.tar.zst` for x86_64, and `plan-arm64-v8a.json` and `native-07-arm64-v8a.tar.zst` for ARM64. Each upload records the source commit and run URL in its label. [GitHub Releases API](https://docs.github.com/en/rest/releases/releases)

Each job reuses its complete asset if present and builds it on a miss. Before extracting a prerequisite, the job verifies the asset against GitHub's published digest. The shared cache splits archives larger than 1 GiB and uploads the fixed-name manifest, such as `link.tar.zst.json`, after the parts. [Release asset API](https://docs.github.com/en/rest/releases/assets)

To force a rebuild, delete the job's asset in the draft Release, or delete its manifest for a multipart asset. Delete each downstream asset that also needs rebuilding. Other stages keep using their existing assets, including when the commit or an upstream asset changes.

The default branch's cleanup workflow delegates branch deletion events to `build-common` and uses the same concurrency group as builds of the deleted branch. Cache writers check that the branch still exists. Cleanup rechecks that the exact branch ref is absent, then deletes only the matching draft in the CI cache namespace by release ID. A recreated branch or an already absent draft requires no action. [GitHub Actions delete event](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#delete) · [Delete a release](https://docs.github.com/en/rest/releases/releases#delete-a-release)

## Hosted runner qualification

The stage runner restores outputs at their original relative paths. It treats restored files as inputs to the stage's Ninja graph, checks that the remaining actions match the plan, and lets Ninja reconstruct the thin archives and generate the link response file.

The pilot transferred a 15-object zlib fixture and produced a byte-identical archive in the receiving workspace. The full build still needs a clean cross-runner handoff test that restores generated headers and host tools, accounts for compiler dependency files, and confirms that archive reconstruction and linking reuse the transferred objects. The preparation graph names about 2.69 GiB of existing outputs. Measure the actual selected transfer set, peak disk use, time spent on transfers, and linker memory in hosted CI.

Qualify reuse by deleting the packaging asset before a packaging-only fix. Check that the native and Java outputs are reused and that deleting the branch removes only its draft Release.

One standard Ubuntu 26.04 runner had 86.69 GiB free after checkout. Its workspace and temporary directories share one filesystem. The local prepared source tree occupied 18 GiB. Use the hosted peak measurements to decide whether source subsets or larger runners are needed. Use 90 minutes as the cold per-job qualification target, including downloads and uploads, to leave margin within the six-hour platform limit. [Runner measurement](https://github.com/aosstudio/webview/actions/runs/46031914677) · [Actions limits](https://docs.github.com/en/actions/reference/limits)
