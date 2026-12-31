# Verification record

These checks were performed on 6–7 October 2026. Synthetic fixtures establish software behavior, not segmentation accuracy for an experimental dataset.

## Current overlay and 3D acceptance (7 October)

Full-volume browser loading now includes exact compressed label IDs. Cached source and segmentation publish together; 3D slice planes use the same source cache and keep their previous texture and physical position until replacement. The complete suite passed **351 tests and 8 subtests**, with **one optional live-GPU test skipped**, in 203.81 seconds. [Complete test output](evidence/overlay-3d-tests.txt). After the final occupied-voxel lookup and dense-mesh allocation guard, the 16 label-cache tests, 13 surface tests and 7 application integration journeys passed. The latter exercise actual WebGL surface clicks in both Four views and full 3D, resolve a background preview hit to its occupied full-resolution label, and suppress delayed selection after project, tool or revision changes. [Final integration output](evidence/overlay-3d-selection-tests.txt).

Native Windows Edge loaded the existing **408 × 1024 × 1024** volume and all label slices. Thirty 2D scroll steps produced **30 slice changes, zero missing overlays, and zero image requests**. Thirty 3D steps produced **30 texture/position changes, zero hidden planes, and zero image requests**. No error notifications appeared. [Native browser results](evidence/overlay-3d-windows.json), [reproduction script](evidence/overlay-3d-windows.mjs), [3D screenshot](screenshots/overlay-3d-windows.png). The restart preserved all three projects' metadata, revisions and annotations and restored the previously loaded source cache. [Preservation record](evidence/overlay-3d-live-preservation.json).

The existing segmentation compresses from 816 MiB to **8.99 MiB** across all 408 Z planes and loaded in **5.79 seconds** in the isolated benchmark. Cached Z overlay bitmaps took a median **11.4 ms**, and full orthogonal label extraction required no HTTP requests. These measurements describe this volume and environment, not every segmentation. [Label-cache benchmark](evidence/label-cache-benchmark.json).

Surface previews now pool each material's occupied blocks instead of sampling individual points. Synthetic regressions retain a one-voxel wall and a continuous oblique sheet while keeping a resolvable hole open. Separate materials, physical bounds, partial edge blocks, outward face winding and the triangle budget are checked. Dense-grid preflight avoids allocating an excessive marching-cubes mesh. The existing label volume produces **289,500 faces at 5-voxel blocks** on High, versus 116,026 faces at 8-voxel blocks on Standard. [Read-only surface benchmark](evidence/surface-preview.json), [native Windows checks](evidence/surface-windows.json). Pooling can thicken thin walls or merge smaller gaps; the interface reports the actual step.

The rebuilt wheel includes the label transfer and browser cache modules; all 34 packaged runtime files match the working source. [Package record](evidence/overlay-3d-package.json).

## Previous scrolling and cursor acceptance (6 October)

The prototype's browser-side raw source cache is now used for scrolling, contrast and averaging. A 100 ms navigation timer was replaced with animation-frame scheduling. Source and overlay requests finish independently, and unchanged orthogonal panes retain their bitmaps. Brush, eraser and other editing cursors have black/white edges and remain visible outside the image.

The full suite passed **318 tests and 8 subtests**, with **one optional live-GPU test skipped**, in 165.14 seconds. See [the complete output](evidence/scroll-tests.txt). After a final late-frame disposal guard, all 17 navigation/cursor/race workflows passed again and the added [project-removal disposal regression](evidence/scroll-late-source-test.txt) passed separately.

On an isolated 24 × 1024 × 1024 float32 volume, thirty Shift-wheel inputs displayed **30 slice changes versus 10 before**. Measured source-paint rate increased from **8.2 to 23.6 per second**, with zero source HTTP requests while scrolling after browser loading. Both runs had source data in server RAM; the old browser PNG cache was also primed. These are measurements of this environment, not a guaranteed frame rate. [Benchmark and method](evidence/scroll-browser-benchmark.json), [reproduction script](evidence/scroll-browser-benchmark.py).

Native Windows Edge also loaded the existing **408 × 1024 × 1024** tomogram into browser RAM (**1.59 GiB**) and displayed all thirty test scroll changes without further raw-source requests or error notifications. [Native browser evidence](evidence/scroll-windows-browser.json), [screenshot](screenshots/scroll-windows.png). The app restart preserved all three projects' revisions, materials, picks, measurements and calibration, and restored the previously loaded server cache. [Preservation record](evidence/scroll-live-preservation.json).

Precision tests cover float16/32/64, integers including uint64, endianness, nonfinite values, local display pixel equivalence, averaging cancellation, and cache-clear races. Other checks cover independently cancelled shared requests, decoded-image ownership, memory reservations across projects, oversized-plane fallback, delayed overlays, stale snapshots, unchanged quad panes, and visible brush/eraser/polygon cursors over black, white and outside-image margins. [Cursor evidence](screenshots/cursor-contrast.png), [native backend checks](evidence/scroll-windows-backend.json), [backend timings](evidence/scroll-backend-benchmark.json).

The rebuilt wheel includes the new browser source module; all 32 packaged runtime files match the working source. [Package record](evidence/scroll-package.json). The RAM dialog now reports browser and server source caches separately, with a source budget per process.

## Previous workbench acceptance

The AMIRA-inspired refinement is implemented and active in the native Windows app. The earlier full run with browser checks enabled passed **285 tests and 8 subtests in 133.94 seconds**, with **one optional live-GPU browser test skipped**. See [the complete output](evidence/workbench-tests.txt) and the [requirement-by-requirement record](amira-workbench.md).

This run includes independent selection/assignment/refinement, material operations and saved label objects, real four-pane navigation, volume/MIP rendering, calibrated clipping, complete component/pick tables, source-cache/histogram/result-review regressions, and task lifecycle/cancellation. Six delayed-response browser cases verify project identity, monotonic selection status, full 3D assignment scope, snapshot overlay identity, job-dialog identity, and usable controls after undo. Real framebuffer tests verify global and per-material opacity multiplication. Component analysis releases the workspace lock after its consistent private label copy; concurrent slice reads and deletion-safe captured results are tested on Linux and Windows.

The [native Windows smoke](evidence/workbench-windows.json) passed nine groups using a temporary synthetic workspace. Its 513-axis case has a small cross-section and establishes removal of the fixed dimension guard, not a large-memory stress result. The [live restart audit](evidence/workbench-live-preservation.json) verified three existing projects and matching SHA-256 hashes for all six source/label arrays, with unchanged revisions and annotations. Native Edge rendered the new interface against the existing 408 × 1024 × 1024 dataset. Desktop, 1000 px, and 390 px browser layouts have no horizontal page overflow.

The [wheel check](evidence/workbench-package.json) verifies all bundled Python/UI files against source and serves new modules and API routes from an isolated extracted package. Screenshots under `screenshots/` show the current interface. The earlier records below document baseline features and real GPU verification; they are not additional runs of the current code.

## Baseline acceptance

| Requested capability | Current evidence |
| --- | --- |
| Refined, local Pickasso application in this directory | Working Python host, bundled offline UI, native Windows and WSL launchers, screenshots in `screenshots/`, and a successfully built wheel containing all runtime assets. No source prototype was modified. |
| Import tomograms | Unit tests cover MRC geometry/axis mapping, NPY, TIFF/OME-TIFF, mask validation, and portable archives. A browser journey imports an MRC through the file picker. An actual **559 × 375 × 559 int16 MRC (234,361,774 bytes)** was imported in 1.56 s, browsed on all three axes, edited, exported at full size, and undone. Its source SHA-256 remained unchanged. See [real-volume evidence](evidence/real-volume.json). |
| Visualization | Browser tests exercise slice and orthogonal views, calibration, threshold previews, 3D surfaces, wireframe and PNG capture. Separate viewer checks cover nonzero origins, anisotropic spacing, pixel-center alignment, hidden labels, concurrent loads, disposal, and readable WebGL failure. Six reloads kept the same renderer resource counts. |
| Manual segmentation and useful tools | Tests exercise continuous brush/erase, polygons, seeded region grow, raw thresholds, all morphology operations, interpolation, locked labels, source immutability and undo/redo. Browser tests verify voxel changes on different axes rather than only screenshot changes. |
| ETSAM with editable reference settings | The UI defaults to per-slice 2–98%, block 64, handoff −0.75, no user seed, center-out from the middle, start repair and border crop. Real CUDA jobs ran both stages, crossed block boundaries, repaired the start, cropped constant borders, and mapped the selected interval to the full source grid. Optional start-slice label seeds were also exercised through the browser. |
| Picking and classification | Browser journey adds a coordinate, checks its XYZ position, changes class, performs bulk reassignment and verifies exported CSV class names. Algorithm tests cover component centroids and intensity peaks, spacing, class restrictions and duplicate handling. |
| Measurements and exports | Geometry tests check voxel/physical coordinates, MRC headers, OME-TIFF, NPY, CSV, STAR, metadata and portable archives. Browser tests measure a distance, download CSV and a complete project, reload the application and reopen the project with exact label-array equality. |
| Saved workspace, history and jobs | Persistence tests cover metadata, plane and full-mask transactions, simulated interruption recovery, bounded undo/redo, sequential subprocess execution, logs, failure/retry, process-tree cancellation and explicit result application. OS writer locks were checked on Linux and native Windows. |
| Windows usability | First-time setup installed all dependencies into `.venv-windows` using Python 3.14. Native server startup, asset MIME types, 21 workspace tests, GPU queue execution, duplicate-writer rejection and Edge rendering were exercised. The native visual review caught and corrected UTF-8 HTML/snapshot decoding; native Unicode undo was then verified. |
| UX and responsive access | Chromium journeys reported no page errors. Screenshots were reviewed for Slice/Segment, Orthogonal and 3D layouts. The 1000 px layout had no horizontal overflow, and compact 540 px layout retained access to both side panels through drawers. Empty and import-error states are exercised. |

## Viewer and cache refinements

The October 6 refinement pass removes promotional interface copy and the fixed 512³ processing cutoff, adds a compact blue layout, raw histogram contrast handles, paired sliders, saved-score result review, job durations, and RAM controls. Browser checks cover source-frame reuse without another image request, full preload, unchanged cache-budget precision, histogram dragging, averaging by 10, wheel/Shift+wheel navigation, expanded viewing, threshold preview/application/replacement, and undo. The original import/edit/export/3D journeys also pass.

The refinement backend run passed **140 tests and 8 subtests**; subsequent precision/resource checks passed **11 focused tests**. All **four non-GPU browser journeys** passed.

The source cache has nine focused tests covering shared budgets, immutable slices, bounded sampled reads, pause/resume, error recovery, revision independence, and concurrent cleanup. Seven HTTP result-review tests cover authentication, geometry, fractional thresholds, locked labels, replacement, undo and releasing score files. A real sparse 513×512×512 array passes thresholding, component statistics and picking. Eighteen independently checked randomized slab morphology cases match dense SciPy. Native Windows separately passes cache loading, orthogonal reads, histogram, volume threshold, statistics, undo and cleanup.

## Earlier automated results

The complete run with both browser and real-GPU browser checks enabled passed **109 tests and 8 subtests in 72.04 seconds**. After the native encoding fix, **28 HTTP/workspace/locking tests and 8 subtests** passed. A further relaunch regression verified that the same workspace reconnects while a different workspace is rejected on an occupied port. The HTTP suite then passed all six tests, and native relaunch returned successfully. The default suite skips five opt-in browser journeys, including the two new viewer/cache/result-review journeys.

There are dependency deprecation warnings from NumPy 2.5 record-array and array-shape assignments in `mrcfile` and `scikit-image`. No test failed because of them.

The application environments are recorded in [WSL packages](evidence/python-wsl-environment.txt) and [Windows packages](evidence/python-windows-environment.txt). Browser verification used Playwright Chromium with SwiftShader on WSL and headless Microsoft Edge on Windows. The model worker used PyTorch 2.7.1+cu128, CUDA 12.8 and the workstation's NVIDIA GeForce RTX 4050 Laptop GPU.

## Actual GPU evidence

[WSL run](evidence/etsam-wsl.json) and [native Windows run](evidence/etsam-windows.json) used a 9 × 48 × 64 synthetic volume, block size 3, a selected Z interval and constant borders. Both verified:

- Real two-stage CUDA execution with the pinned repository and checked model files.
- Center-out processing, multiple blocks and propagated handoffs.
- Start repair and source-grid restoration after border cropping.
- Separate result files until explicit application.
- Source immutability, applying a result to a class, and Undo.

The two platforms produced different foreground voxel counts (406 and 392 in the recorded fixtures); this is not a claim of bit-identical numerical behavior. The full browser GPU journey additionally submitted and applied an unseeded job, then ran a user-seeded job and checked its provenance.

## Reproduce

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q

# Browser dependencies and full UI journeys
.venv/bin/python -m playwright install --with-deps chromium
PICKASSO_BROWSER_TESTS=1 .venv/bin/python -m pytest tests/test_browser.py -q

# Existing model installation and CUDA required; downloads no models
.venv/bin/python -m scripts.verify_inference --output /tmp/pickasso-gpu-check
PICKASSO_BROWSER_TESTS=1 PICKASSO_GPU_BROWSER=1 .venv/bin/python -m pytest -q
```

On this WSL environment, Chromium's available shared libraries required `LD_LIBRARY_PATH=/tmp/tiltseg-browser-libs/unpack/usr/lib/x86_64-linux-gnu`. A standard Playwright `--with-deps` installation supplies those libraries normally. Native Windows uses `.venv-windows\Scripts\python.exe`; install the development requirements there before running pytest.

## Practical limits

- The application is a local volume workbench, not a reproduction of every Amira module. Model training, CLEM registration, 4D/5D data, advanced filament tracing and RELION optimisation-set generation are not offered as working controls.
- Model accuracy, automated pick validity, long-run reliability and multi-gigavoxel processing need evaluation beyond these checks. The large real-volume check covers import/view/edit/export, not a full experimental-volume GPU segmentation.
- 3D surfaces are a bounded occupied-block preview. Thin walls can appear thicker and sub-block gaps may merge; exported label arrays retain full resolution.
- Full-volume CPU operations have no fixed voxel-count guard; actual memory and disk constraints still apply. GPU RAM budgets are monitored soft limits. Disk capacity includes working copies, snapshots, scores and exports.
- Firefox, Safari and macOS have not been tested. Concurrent native Windows and WSL writers to a shared workspace are not a supported workflow.

## Live ETSAM surface review — 14 October 2026

Score-threshold review now updates slice overlays and 3D label surfaces without
applying labels. Numeric input updates without blur; a viewport/dock indicator
reports calculation, completion, or a retryable failure. Surface requests are
serialized, with obsolete responses discarded and only the latest waiting
threshold requested. Switching preview off restores working-label surfaces.

The targeted result-review, surface-preview, viewer-controls and 3D-integration
suites passed 39 tests. Checks include immutable working data, threshold geometry,
nonfinite/unprocessed score exclusion, thin-structure pooling, physical geometry,
cache invalidation, out-of-order responses, focus-preserving numeric input,
camera preservation, and connection-failure recovery. Chromium visual inspection
confirmed both the calculation indicator and the completed surface in Four views.

Native Windows read-only HTTP checks against the existing 693 × 1117 × 1117
project returned 380,746 faces at threshold 0 and 264,756 at threshold 5, using
5-voxel blocks. First-request time was 11.19 seconds; the subsequent threshold
request took 0.74 seconds (HTTP plus JSON decoding, excluding browser rendering).
The reduced score cache used 26.6 MiB. Full project metadata, including revision 3,
was identical before and after these requests. No labels were applied by these
checks. Times depend on filesystem caches, hardware, and result complexity.

## Resident ETSAM overlays during scrolling — 14 October 2026

The active score threshold now has an exact compressed slice cache. Load all
includes this cache, and In RAM requires it to be complete. Changing the threshold
invalidates the old mask; colors reuse its binary values. Read-only preview-frame
responses retain all source voxels and exclude nonfinite/unprocessed scores.
Resident source and overlay images publish as a pair. Redraws between slice
updates retain the previous matched pair rather than dropping its overlay.

The [1024² browser benchmark](evidence/result-scroll-browser.json) used a synthetic
32 × 1024 × 1024 volume and 90 slider inputs, requesting 16 ms between inputs.
Browser work extended the loop to 4.72 seconds: 88 changed slices were displayed,
and all 194 source redraws included the matching result overlay. There were zero
image-data HTTP requests during scrolling, no browser errors, and the final
requested/displayed slices matched. This is an observed software-rendered browser
run, not a claim of 60 FPS on every volume or workstation.

The targeted HTTP, result review, label cache, continuous scrolling, viewer-control,
and 3D integration checks passed **67 tests**. The scrolling regression also
injects delayed local overlay delivery and frequent redraws, checks zero image
requests after RAM loading, and verifies that changing the threshold discards the
previous cached foreground. Tests use isolated workspaces and preserve labels.
Native Windows HTTP checks additionally decoded six preview frames from the
existing 693 × 1117 × 1117 project across XY/XZ/YZ, including an unprocessed Z
slice. Every binary voxel matched the saved-score threshold calculation exactly;
full project metadata and its revision were unchanged.

## Codex integration · 17 December 2026

[Practice guide](codex.md) · [Synthetic test results and navigation timings](evidence/assistant-synthetic.json) · [Linked-view screenshot](screenshots/assistant-quad.png)

### What ran

- A local Codex app-server session in the trusted Pickasso folder discovered all eleven tools. Its WSL host launched the Windows stdio adapter. Explicit RPC calls paired a Windows Edge tab, moved it to displayed slice 10 and returned a text block plus an image. This exercised the actual Codex host without a model turn.
- An MCP SDK client ran the browser workflow in both native Windows Edge and WSL Chromium. It checked a stale move, XY inspection, a wider proposal, draft rollback, full propagation, the 3D mesh and linked panes, an orthogonal three-plane request, bounded correction, review, preview-only rejection, add, duplicate rejection, receipt lookup, undo, pause and disconnect. Six successful navigation calls had a median local round trip of 0.316 s on Windows and 0.053 s in WSL. These small headless runs are not end-to-end voice benchmarks.
- Eight assistant tests covered isolation, edit guards, protected materials, insufficient space, frozen snapshots, correction boundaries, export readback, cancellation, timeouts, duplicate requests and pairing. Focused core regressions passed 149 tests with 8 opt-in skips. The browser regression run passed 16 tests and the separate opt-in GPU browser test also passed. A further WSL run checked the position of a native mouse pin, a manual exclusion stroke and draft rollback. The separate GPU pilot below ran in both systems.
- A later Windows Edge test checked the twelfth tool, `observe_view`. It read the correct XY pointer, waited through a rapid two-slice change, returned the final plane and timed out on an unchanged view. A synthetic video track exercised the screen path, including a changed frame, track ending, pause and disconnect. No real desktop capture was requested. The WSL Chromium test also completed the full review and undo workflow.
- On this laptop the new launcher paired a Codex terminal to an existing tomogram. A typed request returned the correct displayed slice, pin and follow setting. A separate 25-second Codex Voice test reached listening and speaking. The full spoken command, real screen picker, sustained commentary and headset audio remain unverified. No real tomogram labels were changed. The propagation metrics below use synthetic data only.

### Synthetic propagation pilot

The asymmetric phantom contains two rings and an unrelated locked marker. The intended left wall weakens on displayed slice 15 and ends before the stack boundaries. The first mask comes from a fixed box and local dark-component extraction on slice 8. It matches the reference there. Numbers below use Windows inference and exclude supplied anchor planes. Dice pools voxels across evaluated planes. Boundary precision and recall use a one-nanometre in-plane tolerance.

| Method | Dice | Boundary precision | Boundary recall | Observed failure |
| --- | ---: | ---: | ---: | --- |
| Repeat slice 8 | 0.430 | 0.491 | 0.641 | 2,172 foreground voxels in empty planes |
| Local tracker | 0.820 | 1.000 | 0.697 | Lost the ring at 15 and missed 15–19 |
| ETSAM | 0.766 | 0.945 | 0.971 | 306 foreground voxels in empty planes and 6 on the neighbouring ring |
| Local tracker with slice 16 correction | 0.965 | 1.000 | 0.932 | Missed slice 15 |

The correction used one additional mask on slice 16 and reran 15–21. Slices 1–14 were identical. The corrected row excludes both anchors, so it measures a different intervention and evaluation set. Every anchor passed exact pixel checks. The local worker took about 0.04 s and the Windows ETSAM worker about 22 s on this small stack. The WSL GPU run took about 16 s with Dice 0.769. Both runs reported about 1.34 GiB peak allocated CUDA tensor memory. Elapsed worker times exclude queuing and some startup. Full-size tomograms can require much more memory, disk and time. No claim about tissue, organelle or particle segmentation follows from this phantom.

### Reproduce in isolated workspaces

Run from the project folder with the application and development requirements installed. For integration tests include the optional MCP extra and install a Playwright browser. On Windows, the Windows browser script uses the separate adapter environment with Playwright installed and the normal application environment for the server.

```bash
python -m pytest -q tests/test_assistant.py
python -m scripts.verify_assistant
python -m scripts.verify_propagation --gpu
```

```powershell
.venv-pickasso-mcp\Scripts\python.exe -m scripts.verify_assistant --windows
.venv-windows\Scripts\python.exe -m scripts.verify_propagation --gpu
```

Omit `--gpu` to exercise CPU tracking and correction alone. The GPU pilot requires an already configured local worker. No model downloads occur.
