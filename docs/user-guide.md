# Pickasso user guide

Pickasso combines linked image views, material assignment, point coordinates, and 3D inspection in one local workspace. Start it with the platform launcher and leave the terminal running while the browser is open. The default address is `http://127.0.0.1:8787`.

## Optional Codex control

Open **Codex** in the header to create a synthetic practice volume or pair an open project. The [voice and text guide](codex.md) covers setup, image sharing, corrections, propagation and undo.

## Open a dataset

Use **Import** to select a file or enter a path accessible to the Python server. MRC/REC/MAP, grayscale TIFF, NumPy NPY, and portable `.pickasso` projects are supported. MRCS is accepted by local-path import. Two-dimensional images are treated as volumes with a single Z slice.

The file picker transfers the file to the local server, which imports it into the workspace and removes the temporary upload. It does not upload to a remote service. Local-path import avoids that temporary uploaded copy and is preferable for large inputs. WSL can translate a Windows drive path such as `C:\data\volume.mrc` to its `/mnt/c/` form.

TIFF import uses the first image series. Color images and stacks with multiple channels need an explicit grayscale/channel conversion before import; time-series and other extra dimensions are not treated as separate projects automatically. Ordinary NPY files do not carry voxel spacing, so check their geometry after import.

The sample dataset is a deterministic **synthetic microscopy phantom** with example labels and picks. Its structures and measurements are simulated data.

## Check geometry first

The application stores arrays as **Z, Y, X**. Picks and physical geometry use **X, Y, Z**. Picks have zero-based voxel coordinates, including fractional coordinates for generated centroids. Physical positions are calculated independently for each axis:

```text
physical_position_nm = origin_nm + voxel_coordinate × voxel_spacing_nm
```

MRC header spacings and origins are converted from ångströms to nanometres. Nonstandard MRC axis mappings are normalized to ZYX. An explicit MRC origin takes precedence over legacy start indices; start indices supply the origin when the explicit origin is zero.

OME-TIFF spacing is used when all three physical sizes are present and recognized. Otherwise, geometry defaults to 1 nm per voxel and is marked as assumed. Set the actual X/Y/Z spacing in dataset details before measuring physical distances or volumes. Changing spacing changes the interpretation of measurements and surface proportions; it does not resample the image or move voxel coordinates.

Slice controls identify the selected plane. Exported coordinates and API indices remain zero-based regardless of how a slice number is displayed in the interface.

XY slices display Y increasing upward, with row zero at the bottom. Z slices retain their original order. This display orientation also applies to labels, selections, picks, and measurements; stored arrays and exported coordinates retain the source geometry.

## Explore the image

The **Project**, **Segmentation**, **Picking**, and **Analysis** tabs change the controls in the left dock. Datasets, the displayed label object, and material definitions stay together above the tool properties. Drag the dock's right edge to resize it, or use **Expand viewer** to hide the dock. **Display settings** opens a separate display panel when you need contrast controls alongside another tool.

**Slice** shows one XY, XZ, or YZ plane. **Four views** places a 3D scene alongside all three linked slice views. X is red, Y green, and Z blue in the orientation aids. Each slice has its own slider and preserves its pan and zoom when switching layouts. Click its maximize button to enlarge that pane; click again to restore all four views. The 3D pane has the same maximize/restore control.

Use the wheel to zoom at the cursor, Shift+wheel to browse slices, and drag with Navigate to pan. Drag the colored crosshair lines in Four views to move the linked planes. Shift+click in Navigate sets the shared position. Space+drag or Shift+drag pans while drawing; **Done editing** or Escape returns to Navigate. **Fit to view** resets the image and 3D framing. Moving the cursor over an image reports the source intensity, material name, and physical coordinates in the status bar. Editing cursors use a white outline with a black border; brush and eraser footprints stay visible in the surrounding margin as well. The center marker is a plus for the brush and a minus for the eraser.

The default contrast is the 2nd–98th percentile of each displayed slice. Drag the black and white histogram handles, use the paired sliders, or type raw intensity values to set manual contrast. The histogram represents sampled source intensities, including the selected slice averaging, before display contrast is applied. Numeric fields display compact values; leaving a field unchanged preserves its original precision. Gamma values above 1 brighten intermediate tones. Inversion reverses the grayscale display. Slice averaging accepts integer counts, including even counts, and displays the mean of neighboring planes. Even windows contain one extra slice toward increasing indices; edges use available slices. Labels and edits remain on the selected center slice; picks from the averaged slice range remain visible.

The overlay toggle controls the combined label display. Each material also has independent **2D** and **3D** visibility controls. Its action menu provides a separate 3D opacity, multiplied by the overall surface opacity. Source volume and pick visibility have their own switches. Hiding data does not delete it or protect it from editing; use a material's lock to protect voxel assignments.

The 3D scene supports **Label surfaces**, **Slice planes**, **Volume rendering**, and **Maximum intensity (MIP)**. All three image planes follow the shared XYZ position and have independent visibility and opacity. Switch between orthographic and perspective projection, or use Isometric, XY, XZ, and YZ view presets. Drag to pan, Shift+drag or middle-drag to rotate, and scroll to zoom. Clipping can keep either side of an axis-aligned plane or a slab of a chosen physical thickness; it follows the shared slice position.

Volume and MIP use a sampled, 8-bit source preview. The display black point, white point, and gamma control its appearance. Surface meshes use reduced occupied blocks for interactive viewing. Their panel reports the block size; fine boundaries can appear thicker and small gaps may merge. Scalar previews can lose subtle intensities. Stored volumes and labels keep their original resolution. The browser needs WebGL 2 for 3D; slice tools remain available without it. A viewport PNG records the displayed view.

## Select, refine, then assign a material

Select a material in the left table, then open **Segmentation**. The **yellow selection** is a temporary, separately saved voxel set. Drawing or refining it does not change the working label volume. Material colors show labels already assigned. Background is label 0; material IDs are positive integers stored in a 16-bit mask. Each voxel has one material assignment, and the workspace supports up to 1,024 material definitions.

Set the **Scope** before selecting or refining:

| Scope | Behavior |
| --- | --- |
| Slice · 2D | Operates on the active axis and current slice. |
| Range · 2D | Processes each slice in the inclusive first/last interval independently. |
| Range · 3D | Treats the chosen interval as one connected 3D region. The default interval covers the axis's full extent. |

Displayed slice numbers are one-based. Connectivity is 4 or 8 in 2D, and 6, 18, or 26 in 3D. It determines whether edge- or corner-touching voxels belong to the same connected region. Brush radii and morphology iterations are in voxels, not nanometres.

The **Combine** control chooses how a tool changes the existing selection: Replace, Add, Subtract, or Intersect. This control combines selection previews; the assignment buttons described below change material labels.

| Tool | Effect |
| --- | --- |
| Brush / Eraser | Adds to or removes from the selection along a stroke. In 3D scope the brush extends around the active slice with a spherical voxel radius. |
| Polygon / Freehand / Rectangle | Selects the outlined area. Click polygon vertices and finish with Enter or a double-click; drag to draw a freehand outline or rectangle. |
| Connected component | Selects the clicked region of an existing material using the selected scope and connectivity. |
| Region grow | Selects source intensities connected to a clicked seed within the raw-intensity tolerance, in 2D or 3D scope. Locked voxels form barriers. |
| Intensity threshold | Selects an inclusive raw-intensity range. Live slice preview lets you inspect a range before choosing Select threshold range. |
| Select material | Loads the active material's voxels into the selection within the chosen scope. |
| Copy previous / next | Copies the neighboring slice's selection into the current slice. |

**Refine preview** operates on the yellow selection. Fill enclosed holes fills cavities; Close gaps connects narrow breaks. Other operations remove small islands, keep the largest components, smooth, open, grow, or shrink the boundary. Interpolation requires selected shapes on both endpoint slices and changes only the slices between them. It accounts for physical in-plane spacing; inspect intermediate slices when shapes split, merge, or change topology.

When the preview is ready, assign it to the active material:

| Assignment | Effect on working labels |
| --- | --- |
| Add | Assigns selected voxels to the active material. Other unlocked materials can be overwritten there. |
| Subtract | Removes selected voxels only from the active material. Other classes remain assigned. |
| Replace | Replaces the active material within the displayed scope: selected voxels are assigned and that material is cleared outside the selection in the same scope. An empty selection therefore clears the active material in that scope. |

**Lock a material to protect its voxels.** Assignment preserves other locked materials and rejects a locked target. Selection refinement also excludes locked voxels. Visibility is separate from protection. Locks protect label assignments; they are not a prohibition on editing point annotations.

**Undo selection / Redo selection** controls the temporary preview; Alt+Z and Alt+Shift+Z are their shortcuts. The toolbar's **Undo / Redo** and Ctrl+Z / Ctrl+Shift+Z control committed labels, metadata, and annotations. Applying a selection creates a label undo step and leaves the selection available for further work. A new edit after undo clears the corresponding redo branch.

Range calculations run as background tasks. Progress, elapsed time, and Cancel appear in Selection and Activity. You can keep browsing while the calculation works on staged data. Other edits to that dataset wait until it finishes or is cancelled. Cancellation is checked between processing stages, so a single library calculation may need to finish before cancellation takes effect. A cancellation after an atomic assignment has committed does not undo that assignment; use label Undo. Restarting the application marks unfinished tasks as interrupted.

## Working labels and saved snapshots

The **Label object** selector distinguishes editable **Working labels** from named **label snapshots**. Use its plus button or **File → Save label snapshot** to save the current assignments, material definitions, and geometry. Each snapshot is immutable, consumes a full label volume on disk, and remains available after subsequent edits or undo.

Selecting a snapshot displays its saved colors, assignments, and calibration, with a read-only banner. Slice overlays, surfaces, probes, component analysis, and label statistics use that saved object. Current working picks and measurements remain visible; snapshot viewing does not replace or reclassify them. Choose **Working** to resume editing.

**Restore** replaces working labels and material definitions in one undoable operation. Current picks, measurements, and calibration are kept. Restore is rejected if a current pick refers to a class absent from the snapshot, or if a locked material would change. Reclassify those picks or resolve the lock before retrying. **Remove** permanently deletes the named snapshot after confirmation and does not change working labels; snapshot removal has no undo.

A material's action menu also offers **Locate**, **Select voxels**, **Edit**, **Merge materials**, and **Clear voxels**. Locate centers views on an occupied voxel near the material's centroid. Merge moves source voxels and picks into the destination class and removes the source definitions, as one undoable edit; locked classes are excluded. Clear removes only that material's voxels in a slice, an inclusive slice range, or the entire volume, keeping its definition and picks. A single voxel cannot belong to two materials; use a saved label snapshot to preserve an alternative assignment.

**Import a label volume** replaces the project mask with an existing integer-label volume. Shape must match. MRC masks with known geometry must also match spacing and origin. Valid label values run from 0 to 65,535, and missing class definitions are created on import. This bulk replacement is undoable. Imports that would change any locked class are rejected until that class is unlocked.

## Place and review picks

Open **Picking**, select a class, and place coordinates in the current slice. Generated picks use the chosen class as well. Select a marker or use the table's Select button to change its XYZ coordinates or class, or press Delete to remove it. **Analysis** permits bulk class assignment. The searchable table covers all stored picks in pages of 25; filter by class or search IDs, names, and coordinates. Locate centers all views on a point. CSV export includes every pick.

**Connected components** creates one centroid for each qualifying connected region in the chosen label. A minimum size excludes small components, and the largest qualifying components are considered first when a count limit is applied. The score is the component's mean image intensity, not a confidence probability.

**Intensity peaks** locates image maxima above the specified raw-intensity threshold, separated by the chosen minimum distance in voxels. It can be restricted to the selected label. Its score is image intensity; it is not a model confidence score. Contrast and gamma do not change the underlying values used by either method.

Automated picking produces at most 10,000 coordinates per operation and caps the resulting project at 100,000 picks. Identical class/coordinate combinations are skipped. Use smaller count limits when reviewing dense volumes interactively.

**Analysis** also provides a paginated connected-component table, separate from generated picks. Choose connectivity, minimum voxel count, and a class or text filter. Results are ordered by decreasing component size. Each row shows a voxel count, physical volume, and centroid; Locate uses an actually occupied voxel, which can differ from a hollow object's centroid. Select loads that component into the temporary selection for further editing. Selection is disabled while examining a saved snapshot.

Label statistics report voxel count, physical volume in nm³, connected components, and centroids. Working data uses current calibration; saved label objects use their frozen calibration. Component IDs describe a particular mask revision and connectivity, and should not be treated as permanent tracking IDs. These measurements describe the annotation geometry; generated points and components still require review.

## ETSAM jobs

ETSAM runs through a separate Python worker. It needs an existing ETSAM source checkout, the appropriate checkpoints, compatible dependencies, CUDA-enabled PyTorch, and an accessible NVIDIA GPU. The ordinary Pickasso application environment does not install these dependencies.

Use the inference panel's availability information to check the worker configuration. A configured path by itself does not demonstrate that a model can execute. Supply `--worker-python` and `--etsam-repo` when launching from Linux/WSL, or `-WorkerPython` and `-EtsamRepo` through the Windows PowerShell launcher. Paths must be accessible from the server's operating system.

A Linux/WSL server requires a Linux worker interpreter; it rejects a Windows `.exe` worker. To use a Windows model environment, launch the server natively on Windows.

The default repository path is `~/.cache/jev-cell/ETSAM`. If no worker path is supplied, Pickasso checks `~/.cache/jev-cell/etsam-env/bin/python`, then on Windows a sibling `JEV_cell_segmentation/.venv-windows/Scripts/python.exe`, and finally uses its current Python interpreter. It does not create these model installations or install dependencies into them. Use explicit paths for a different installation. Availability initially checks that the interpreter and repository paths exist; dependency, checkpoint, and GPU validation happens when the job starts.

Initial settings use the 2nd/98th intensity percentiles, block size 64, handoff threshold −0.75, output threshold 0, a middle start slice, and center-out direction. Start repair and border cropping are enabled. The grid setting is 16 and the requested host-RAM budget is 8 GiB. The initial slice interval is the full Z range. These defaults are starting points, not a claim of optimal settings for a particular specimen.

No user seed is used by default. Advanced settings can use a label class on the start slice as a seed. That slice is snapshotted when the job is queued, so later edits cannot change a running job's seed. The model refines the seed; center-out processing is required, and start repair is skipped for seeded jobs. Retrying snapshots the current seed label again.

The worker validates the pinned checkout and both checkpoints before loading models. It estimates block memory, reduces the requested block size when needed, and monitors process memory once per second. This RAM budget is a soft limit, not an operating-system hard allocation cap. CUDA memory can still run out; lower the block size and retry if that happens. Job directories retain settings, logs, raw scores, binary results and model provenance.

Watch the Activity tray for job status and errors. Cancel a job when it is no longer needed, or retry after resolving a reported configuration or runtime failure. Review the completion details, then apply the result to a label and inspect its overlay. A failed or interrupted job should not be interpreted as a prediction result.

Jobs run one at a time, with at most 32 queued or running jobs. A completed output remains separate from the annotation mask until you apply it. Applying assigns predicted foreground to the chosen class, preserves locked classes, and leaves other voxels unchanged; it can overwrite other unlocked foreground classes. The applied edit can be undone. Jobs interrupted by an application restart are marked interrupted and can be retried instead of being silently resumed.

Activity shows the processing duration of finished jobs and elapsed time for running jobs. Queue time is identified separately. Review a completed result to adjust its saved-score threshold with a slider before applying it; this does not rerun inference. Lower thresholds include more voxels, while higher thresholds include fewer. The preview uses label opacity and temporarily replaces the displayed label overlay and 3D label surfaces in Four views or 3D. Typed thresholds update immediately, without leaving the field or clicking Done editing. A Calculating preview indicator stays visible until the latest slices and surface are ready; failures show a message and Retry. Rapid adjustments discard outdated surface responses. Previewing does not change working labels. Switch Preview result off to return to the saved labels. The 3D preview uses occupancy-preserving blocks, like working-label surfaces; it can thicken thin structures or merge small gaps. Its first calculation reads the saved scores; subsequent thresholds reuse a bounded in-memory grid of block maxima (at most 256³ values, typically up to 64 MiB for float32). This cache is separate from the source-slice RAM controls. Choose Label surfaces in the 3D rendering controls to see it. The initial Apply result merges into the selected label. Replace label explicitly replaces the entire target class with the thresholded result, preserving locked classes, and can also revise an already applied result. Both operations are undoable. Retry creates a new job and is available for failed, cancelled, or interrupted runs.

Real CUDA inference has been verified with synthetic fixtures on this workstation under both Windows and WSL. Model accuracy on a particular dataset still requires review and evaluation; GPU/runtime differences need not produce bit-identical predictions. The [verification record](verification.md) gives the exact scope of the checks.

## Export and move a project

Exports are written to the workspace's `exports/` directory and offered as browser downloads. They do not overwrite the original source file. Check the selected **Label object**: label exports use Working labels or the named snapshot currently displayed.

| Export | Contents and geometry |
| --- | --- |
| MRC | Selected `uint16` label volume, with its voxel spacing and origin written in ångströms. |
| OME-TIFF | Selected label volume with ZYX axes and physical voxel spacing in nanometres. Origin is not embedded by this exporter. |
| NPY | Selected label array in ZYX order. NPY does not retain physical geometry; pair it with metadata JSON when needed. |
| CSV | Pick ID, zero-based XYZ voxels, XYZ physical coordinates in nm, class ID/name, and score. |
| STAR | RELION-style XYZ coordinate columns, class number, and score. Choose zero-based or one-based coordinates in the export dialog. |
| JSON | Current project metadata, or metadata captured when the selected snapshot was saved. Includes geometry, labels, picks, measurements, notes, and provenance; excludes image and mask arrays. |
| `.pickasso` | A portable uncompressed ZIP containing image and mask NPY arrays, metadata, a format manifest, and all named label snapshots. |

Snapshot MRC, TIFF, and NPY exports use the frozen assignments and geometry. Snapshot JSON and portable-project exports use the metadata captured at save time, including the picks and measurements captured then. This differs from snapshot viewing, which keeps current working annotations visible. Switch to **Working labels** for CSV or STAR exports of current picks.

STAR output is a **generic coordinate table**, not a complete RELION 5 tomography optimisation set. It does not supply tomogram/optics tables, orientation parameters, or downstream project associations. Confirm whether the receiving tool expects zero- or one-based coordinates, and add the metadata required by that workflow.

Portable projects can be imported on another machine without the original image file. Named label snapshots travel with the project; temporary selection state, label/selection undo history, raw job artifacts, installed software, and model checkpoints do not. Applied jobs are referenced in operation history with their main settings; preserve the workspace's jobs directory for full logs and model provenance. Import creates a new local dataset, preserving annotations, physical geometry, and named label objects. Keep a separate backup of important source data.

## Storage, memory, and history

The default workspace is `workspace/` beside the launchers. Projects contain `volume.npy`, `mask.npy`, `project.json`, temporary selection planes, label undo history, and named label snapshots. Specify another workspace at launch if the default drive has insufficient capacity. An OS writer lock prevents a second server from opening the same workspace. Keep a shared workspace in one operating-system environment at a time.

Import always makes a project-owned image copy. The copy retains its numeric dtype. A second array stores 2-byte `uint16` labels. Source images are opened read-only and are not changed when a dataset is edited or removed from Pickasso. Removing a dataset removes its workspace image, annotations, selection, named label objects, and history; export it first if you need to keep them.

Allow additional space for these operations:

- File-picker import temporarily stores the uploaded file before making the normalized project copy. Local-path import avoids that uploaded-file copy.
- Compressed TIFF input may need a temporary decompressed memory-mapped file as well as the final image copy.
- Whole-volume edits can need both a complete undo mask and a staged replacement mask on disk. Slice edits use plane-sized snapshots and staged plane updates.
- Selection calculations, component analysis, and refinements can need temporary masks, component maps, and a disk-backed ordering index. A named label snapshot needs a full 2-byte-per-voxel mask plus metadata.
- Portable-project import temporarily extracts arrays and then creates the project-owned copies. Its space check includes twice the image-plus-working-mask size and the named snapshot payloads.
- Portable export is uncompressed and contains another full image-plus-mask copy and the named snapshots. Other exports also remain in `exports/` until you remove them.

Undo and redo each retain at most 12 operations, with a 2 GiB snapshot target per stack. The newest snapshot is always retained, even when it exceeds that target; therefore 2 GiB is not a hard maximum on history disk usage. Metadata edits and picks need much smaller snapshots than full masks. Portable export does not include these snapshots.

Temporary selection history retains up to 8 states and targets a 4 GiB budget by discarding older undo states. Unchanged selection planes are shared between states. The current selection can itself exceed that target. Named label snapshots are separate objects and are not removed when undo history is trimmed.

**Activity** shows task status, progress when measurable, running elapsed time, and completed duration. **History** lists committed edit descriptions and timestamps. Processing retains the latest 200 terminal task records, plus all active tasks; detailed in-memory task results are limited to the latest 16. Current working data remains saved independently of that task history.

**RAM** beside the view selector reports source and label slices ready in this browser. **Load all** loads raw source values and losslessly compressed label IDs into browser memory. With **Preview result** enabled, it also loads the exact binary preview at the selected score threshold. If the source was already fully loaded, preview loading starts automatically; the RAM display shows its slice count. Changing the score threshold rebuilds this preview cache. Cached source and segmentation frames are presented together, keeping their alignment throughout slider drags. Scrolling, contrast, averaging and segmentation overlays then render locally. When all Z slices are loaded, orthogonal planes are also assembled locally. Linked 3D slice planes use the same source cache. Nearby slices preload during ordinary browsing; the server separately caches source data for processing.

Browsing retains up to 64 slices per axis by default. The RAM setting defaults to 1 GiB **per process**, shared across datasets in each process; the browser and server maintain separate copies, so loading both can use twice the source size. The RAM dialog shows both totals. Pause retains loaded slices and Resume continues; Clear releases the selected volume's caches. Label edits and display changes preserve source values. Preferences persist, but refreshing the browser rebuilds its cache. Progress and a measured time estimate describe browser loading; **In RAM** means source, labels, and any active result preview are ready. Full loads require enough budget for the requested volumes. Compressed labels have a separate 128 MiB browser budget; their actual size depends on the segmentation. Edits rebuild the label cache, while color and visibility changes apply locally. Saved label objects have separate cache identities. The active result threshold has a separate compressed cache with the same configured limit as labels (128 MiB by default). Pause, Resume, and Clear also control this preview cache; color changes reuse its binary values. Other preview images and decoded display bitmaps share another 128 MiB browser cache. Processing arrays and inference memory are additional.

Images and labels are memory-mapped, and import copies one Z plane at a time. This reduces the need to hold a full volume in RAM, but large planes and format decoding still need working memory. Memory mapping also uses the operating system's page cache.

Full-volume operations have no fixed voxel-count cutoff. Processing stages intermediate masks on disk where possible, but library operations still have algorithm-dependent working memory. Actual RAM and disk availability determine whether an operation can complete. Calculated masks and selections are published only after consistency and cancellation checks. Connected-component analysis captures a private label copy, then releases the workspace lock during its labeling and table calculations.

Rendered slice PNGs are bounded to 1,536 pixels on their longest side by default. The image API permits a bound up to 4,096. This affects the display preview, not the stored source or annotation coordinates. **Surface detail** offers Standard (128 blocks per axis) and High (256, the default). The surface includes a block whenever it contains that material, preserving thin labels that point sampling would skip. It may use larger blocks to stay below 400,000 triangles; the panel reports the actual block size. Thin walls can appear thicker and gaps smaller than a block may merge. At most 64 present, visible labels can be surfaced together. Clicking a surface with the component tool finds a nearby occupied voxel in the full-resolution labels.

The scalar volume/MIP preview uses nearest-center samples, quantized to 8 bits, at up to 128 samples per axis in the interface. Its API permits a bound of 8–192. The reported spacing and origin preserve the source's physical cell extent after sampling. Surface and scalar preview limits do not change exported label resolution.

## Troubleshooting

**The page does not open.** Keep the launcher terminal visible and check its error. Visit the printed local address manually. If port 8787 is already occupied, stop the earlier instance or select another port.

**The 3D view reports WebGL unavailable.** Enable browser hardware acceleration and restart the browser, or use a browser with WebGL 2 support. The 2D tools do not require WebGL.

**A cache or processing operation runs out of memory.** Check the source cache budget and available system RAM. Clear unneeded caches to make room for processing. Full-volume operations also need disk space for staged masks and undo snapshots.

**A physical measurement looks wrong.** Check voxel spacing, origin, axis mapping, and coordinate base. Missing geometry is represented as an explicit assumption, not inferred from visual appearance.

**A mask import is rejected.** Check array shape, integer label range, and MRC spacing/origin. A mask from a cropped, resampled, or differently oriented volume needs to be transformed to match before import.

**ETSAM is unavailable or fails.** Check the separate worker interpreter, repository, checkpoints, PyTorch/CUDA compatibility, and GPU availability. View the job error before retrying. Reinstalling Pickasso's ordinary requirements does not install the model environment.
