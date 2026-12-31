# Pickasso implementation contract

Pickasso is a local volume workbench. Python serves bundled assets on localhost. Source images remain read-only; ordinary viewing and editing need no cloud service or GPU. Arrays use **ZYX**, voxel coordinates use zero-based **XYZ**, and physical geometry uses **nanometres**. MRC ångströms are converted at import/export boundaries.

## Data ownership and transactions

`Workspace(root)` owns an `RLock`, metadata, read-only source mappings, writable working-label mappings, and a shared source cache. A project directory contains:

```text
projects/{project_id}/
  volume.npy                     immutable source copy
  mask.npy                       working uint16 material assignments
  project.json                   definitions, geometry, annotations, revision
  snapshots/                     bounded label/metadata undo records
  selection/                     selection manifest and immutable uint8 planes
  label-snapshots/{snapshot_id}/  immutable named label object
    mask.npy
    snapshot.json
    metadata.json
```

Label and metadata mutations use staged files and a recoverable transaction. Publishing metadata is the commit point; startup repairs incomplete committed transactions. A committed edit advances the project revision, creates undo data, and clears redo. Label history retains at most 12 operations per stack with a 2 GiB target; the most recent operation survives even above that target.

`volume(id)` and `mask(id)` return mappings owned by Workspace; callers must not close them. `snapshot_mask(id,snapshot_id)` and `display_mask(id,snapshot_id=None)` return **new read-only mappings owned by the caller**, which must close their `_mmap` handles. `display_view()` handles snapshot-rendering lifetime and serializes removal with use, closing mappings on success or error.

Shutdown calls `workspace.tasks.close()` before acquiring the workspace lock, so cancelled callbacks can finish without deadlock. Cache workers stop before source mappings close. A process-level writer lock prevents two application servers from writing one workspace.

## Workspace and materials

`state()` returns `{projects:[...],version}`. `project(id)` returns metadata including `id,name,shape,voxel_size,origin,geometry_assumed,source,labels,picks,measurements,notes,history,revision,can_undo,can_redo,stats,created,updated`. Shapes are ZYX; spacing and origin are XYZ.

A material definition is:

```json
{"id":1,"name":"Material","color":"#61a5fa","visible":true,"visible2d":true,"visible3d":true,"opacity3d":1.0,"locked":false}
```

`visible` is the compatibility alias for `visible2d`. Legacy definitions use `visible` for both views; new clients should send explicit per-view flags. `opacity3d` is finite within 0–1. Background is 0; positive IDs fit uint16. There are at most 1,024 material definitions, and each voxel has at most one assigned material.

| Method | Behavior |
| --- | --- |
| `import_volume(path,name=None,voxel_size=None)` | Copies supported grayscale data into a new project; promotes 2D to depth 1 and preserves geometry. |
| `update(id,data)` | Atomically changes validated names, notes, spacing, materials, picks, or measurements. |
| `commit_mask(id,array,description)` / `commit_patch(id,axis,index,array,description)` | Publishes a prepared mask or plane with undo; processing callers preserve locks. |
| `commit_materials(id,array,labels,description,new_picks=None)` | Publishes definitions and assignments together; validates IDs, pick references, and existing locked material definitions/assignments. |
| `merge_materials(id,source_ids,target_id)` | Remaps source voxels and picks into the target and removes source definitions in one undoable edit. Locked sources/target are rejected. |
| `clear_material(id,label_id,scope,axis,index,first,last)` | Clears one material in a `slice`, inclusive `range`, or `volume`; definition and picks remain. |
| `locate_material(id,label_id)` | Returns count, XYZ exclusive bounds, centroid, and an occupied locate position. |
| `undo(id)` / `redo(id)` | Restores committed label/metadata states. |
| `import_mask(id,path)` | Validates shape, IDs, and known MRC geometry; bulk replacement respects locks and creates undo. |
| `export(id,format,options=None)` | Writes generated files under `exports/` and returns a path. |
| `remove(id)` | Removes the project copy and its annotations/history; never alters the original imported file. |

## Named label objects

`save_label_snapshot(id,name)` returns `{id,name,created,source_revision,labels,shape,voxel_size,origin,geometry_assumed}`. `label_snapshots(id)` lists descriptors; `label_snapshot(id,snapshot_id)` retrieves one. Masks and metadata are staged before atomic publication. These objects are independent of undo retention and never change with working edits.

`restore_label_snapshot()` restores only working labels and definitions in one undoable transaction. Current picks, measurements, and calibration remain. It rejects conflicting locks and current picks referring to absent classes. `remove_label_snapshot()` explicitly deletes the object without undo.

`export(...,options={snapshot_id})` uses saved assignments/geometry for MRC/TIFF/NPY and the full captured metadata for JSON/portable exports. CSV/STAR require Working data. Portable archives preserve every named snapshot through an optional `label_snapshots` manifest field; old archives without it remain supported. Temporary selection state, undo records, and raw job artifacts are excluded.

`display.SnapshotView` combines current project context and annotations with frozen materials and geometry for overlay, mesh, scalar preview, statistics, and probe reads. The browser keeps `state.project` as working data and `state.snapshot` as a separate descriptor. Snapshot mode disables editing. Display-cache keys include snapshot identity so saved and working overlays cannot collide.

## Temporary selection and assignment

`SelectionStore(workspace)` maintains a binary voxel selection separately from the working mask. Immutable Z-plane files are shared across states; an atomic manifest publishes a complete result. Selection history keeps up to 8 states and targets 4 GiB by trimming older undo states; the current state itself can exceed the target.

- `status(id,axis="z",index=None)` returns selection/project revisions, total and in-plane counts, XYZ inclusive bounds, scope/range, and undo/redo availability.
- `overlay(id,params)` returns a bounded yellow RGBA PNG.
- `edit(id,data,task=None)` supports brush, erase, polygon, lasso, rectangle, component, grow, threshold, label, all, clear, invert, copy-neighbor, undo, and redo.
- `refine(id,data,task=None)` supports fill, close, open, dilate, erode, smooth, remove_small, keep_largest, and endpoint interpolation.
- `apply(id,data,task=None)` explicitly changes material assignments and returns project metadata.

Common parameters are `axis,index,scope,first,last,connectivity`; selection combination is `replace|add|subtract|intersect`. Scope is `slice` (2D current plane), `slices` (independent 2D planes in an inclusive range), or `volume` (one connected 3D range). Connectivity is 4/8 in 2D and 6/18/26 in 3D. Radius/iterations use voxels. Raw intensity comparisons retain precision independently of display formatting.

Assignment requires `label_id,scope,expected_revision,selection_revision` and `mode:add|subtract|replace`. Add can overwrite other unlocked assignments at selected voxels. Subtract removes only the active material. Replace also clears that material outside the selection within the chosen scope. Locked targets are rejected and other locked assignments are preserved.

Calculations capture metadata and a label copy under the workspace lock, work on private mappings after releasing it, and validate both live revisions before publication. Cancellation or stale revisions abort staged results. Operation-owned source mappings are read-only and closed on every exit path.

## Processing tasks and inference jobs

`Tasks(workspace)` is a single-worker cooperative CPU queue, separate from subprocess inference. `submit(project,operation,callback)` allows one queued/running task per project. Callbacks receive `TaskContext.check_cancel()` and `.progress(fraction,message)`. The UI queues range selection/refinement/assignment; simple slice operations can execute directly.

Task records include `id,project_id,project_name,kind,status,progress,message,created,started,finished,elapsed_seconds,cancel_requested,error`. Status is queued, running, completed, cancelled, failed, or interrupted. Lists omit result payloads. `status(id,include_result=True)` adds `result_available` and, when retained, `result`. The latest 16 results remain in memory; the latest 200 terminal records remain on disk, plus every active record. Clients refresh current project/selection data when a result is unavailable. Startup marks unfinished records interrupted and ignores malformed records.

Cancellation is checked between processing stages and cannot undo an operation that committed. Terminal status and finish time publish together. A final persistence error after successful computation keeps truthful in-memory completion with `persistence_error`.

`Jobs` separately manages ETSAM subprocesses, durable settings/progress, logs, cancellation, retry, scores, and result files. Worker discovery is distinct from runtime/GPU validation. Outputs remain separate until explicit apply. Saved-score preview and threshold changes do not rerun inference; applying preserves locked labels. The application environment has no PyTorch dependency.

## Source cache and rendering

`source_plane(id,axis,index,stride=1)` returns immutable source samples. The server cache defaults to 64 ordinary Z frames per project and a **global 1 GiB budget**. Full loading reserves bytes across projects before starting. Pause keeps loaded frames and reservations; Resume continues; Clear releases both. Ordinary unreserved LRU frames may be evicted. Cache identity is independent of edit revisions.

For uncached display reads, stride is applied before conversion/copy. Fully loaded X/Y planes can be assembled from cached Z frames; other reads use the stable mapping. Server source cache, browser source cache, display cache, processing scratch, and inference memory are separate. The configured source budget applies independently to the server and browser, not to their combined process memory.

`processing.source_frame()` / `GET /projects/{id}/frame?axis=z&index=...` returns native little-endian source bytes and an `X-Pickasso-Frame` JSON header (`dtype`, `shape`, `axis`, `index`, `stride`, `p2`, `p98`, `samples`). Source data is copied while the workspace lock is held; percentiles and transfer run after release. `source-cache.js` retains immutable typed arrays in the browser, with deduplicated reads, independent consumer cancellation, bounded adjacent prefetch, and resumable full loading. Float64 and 64-bit integer storage retain their original precision. Contrast and averaging affect display buffers only. This follows the original prototype's browser-side raw caching instead of treating server RAM as a completed display cache.

`label_frames.label_frame()` / `GET /projects/{id}/label-frame` copies an exact uint16 label plane under the workspace lock, then encodes it as run ends plus values (`rle16`), or raw uint16 if smaller. `X-Pickasso-Labels` identifies dimensions, encoding, revision and snapshot. `label-cache.js` retains the compressed IDs within a separate 128 MiB shared budget, applies palettes locally, and reconstructs orthogonal planes from fully cached Z slices. Full loading pins Z frames; revision and snapshot changes invalidate labels and resume a requested full load. Source values remain reusable. Oversized native planes fall back to bounded overlay PNGs.

The slice scheduler uses `requestAnimationFrame`. Each view's source, label, selection, threshold, and result layer owns its request and bitmap. Resident source and label frames publish together; cold overlays can finish independently without holding up uncached source images. Slice/revision checks suppress obsolete overlays, and unchanged linked panes retain their bitmaps. Histogram, probe, and selection status refresh after navigation pauses. `memory.js` separately bounds compressed and decoded preview images and coordinates source/label loading. The 3D viewer uses the browser source cache, keeps its previous texture at the corresponding physical position until replacement, and then updates texture and position together. Request ownership prevents superseded or disposed frames from replacing current textures.

`processing.image()` returns source or material PNGs, default maximum dimension 1536 (API maximum 4096). `histogram()` reports sampled raw slice/slab intensities before contrast. `plane()` maps z→YX, y→ZX, x→ZY. Legacy direct `processing.edit()` remains available; the primary UI uses SelectionStore and explicit assignment.

`processing.mesh()` produces marching-cubes meshes in physical XYZ, respecting `visible3d`. Each material is reduced separately by occupied-block pooling, so thin labels between sampling points contribute to the preview. The default target is 256 blocks per axis (API 8–512); the UI also offers Standard at 128. A grid-edge crossing preflight prevents unbounded dense triangulation, and step size increases as needed to stay below 400,000 triangles. Metadata reports the actual step and preview shape. Partial edge blocks preserve physical extent; at most 64 present visible materials are surfaced. Pooling can thicken walls or merge sub-block gaps. `visible2d` controls the slice palette; the 3D client applies material opacity. Component selection resolves a surface click to a nearby occupied full-resolution voxel through the label cache, with project/revision guards before editing.

`visualization.volume()` returns base64 uint8 ZYX samples with `shapeZYX,spacingXYZ,origin,sourceOrigin,sourceShape,range,sampled,method,bytes`. Nearest-center sampling precedes allocation. The default bound is 128 per axis; accepted bounds are 8–192. Preview geometry preserves the source's physical cell extent. Quantization affects visualization only.

`display.probe()` returns intensity, material ID/name, voxel and physical coordinates. `statistics()` reports label geometry. `components()` offers paging, class/text/size filters, connectivity, deterministic IDs for a captured revision, exclusive bounds, centroids, and occupied locate positions. It copies labels and metadata, closes original snapshot mappings, then releases workspace/display locks before labeling and SQLite indexing. Pages identify the captured revision and optional snapshot ID. Scratch mappings and the SQLite connection close before temporary directories are removed, including on Windows.

## HTTP contract

All paths below begin with `/api`. API indices are zero-based. GET reads need no mutation token; Browser POST requests require `X-Pickasso-Token` from the initial HTML. The optional adapter has a separate command route described below. Both enforce localhost Host/Origin. Errors use `{error:message}`. Unknown extra segments never alias a known operation.

| Method/path | Payload or result |
| --- | --- |
| GET `/state`, `/projects/{id}` | Metadata. |
| GET `/projects/{id}/image`, `/overlay`, `/selection-overlay` | PNG; axis/index/max_size and display parameters. Overlay accepts snapshot_id. |
| GET `/projects/{id}/frame` | Native source bytes and `X-Pickasso-Frame`; axis/index/stride. |
| GET `/projects/{id}/label-frame` | Lossless label bytes and `X-Pickasso-Labels`; axis/index/revision/snapshot_id. |
| GET `/projects/{id}/histogram` | Raw histogram; axis/index/average/bins. |
| GET `/projects/{id}/mesh`, `/volume`, `/statistics`, `/probe`, `/components` | Read-only inspection; accept snapshot_id. Probe needs x/y/z; components accepts offset/limit/query/label_id/min_size/connectivity. |
| GET `/projects/{id}/selection` | Selection status; optional axis/index. |
| POST `/projects/{id}/selection`, `/selection/edit`, `/selection/refine`, `/selection/apply` | Direct selection operation. |
| POST `/projects/{id}/selection/tasks` | `{action:"edit"|"refine"|"apply",data:{...}}` → task record, HTTP 202. |
| GET `/tasks`, `/tasks/{id}?result=1`; POST `/tasks/{id}/cancel` | CPU task status/result/cancel. |
| GET/POST `/projects/{id}/snapshots` | List / save `{name}`. |
| POST `/projects/{id}/snapshots/restore`, `/snapshots/remove` | `{snapshot_id}`. |
| POST `/projects/{id}/materials/merge`, `/materials/clear` | Material operations; GET `/locate?label_id=…` locates a working material. |
| GET/POST `/projects/{id}/cache` | Status / `{action:"configure"|"load"|"pause"|"clear",frames?,budget_mib?}`. |
| POST `/import`, `/demo`, `/upload?name=…` | Path import, synthetic sample, raw upload. Upload mask_for targets an existing project's labels. |
| POST `/projects/{id}/update`, `/edit`, `/pick`, `/undo`, `/redo`, `/import-mask`, `/remove` | Working-data operations. |
| POST `/projects/{id}/export`; GET `/download/{name}` | `{format,options?}` → `{url,name}`, then generated download. |
| GET `/jobs`, `/capabilities`; POST `/jobs` | Inference status/configuration / `{project_id,settings}`. |
| GET `/jobs/{id}/preview`; POST `/jobs/{id}/cancel`, `/retry`, `/apply` | Preview accepts axis/index/threshold/label_id; apply accepts label_id/threshold/replace. |

An active CPU task rejects project edits, mask imports including uploads, and result application for that dataset. Browsing, cache controls, and exports stay available. Revision validation remains the final consistency boundary before committing calculated labels.

## Browser workbench

`app.js` coordinates a compact blue interface: one resizable left dock for data/materials/tools, a central viewer, and optional display properties. Project, Segmentation, Picking, and Analysis tabs change workspaces. Four views contains real 3D plus linked XY/XZ/YZ panes, colored crosshairs, pane sliders, independent pan/zoom, and maximize/restore.

- `materials.js`: material visibility/locks/opacity, merge/clear/locate, and named snapshots.
- `selection.js`: preview tools, separate history, explicit assignment, task progress/cancel, yellow overlays.
- `objects-table.js`: all picks in client-side pages; server-paged components and locate/select actions.
- `viewer3d.js` / `scene-controls.js`: source planes, surfaces, volume/MIP, cameras, clipping, renderer cleanup.
- `memory.js`: browser/server RAM controls and bounded compressed/decoded display cache with snapshot-aware overlay identity.
- `source-cache.js`: native browser source cache, local contrast and averaging, adjacent prefetch and full-volume loading.
- `label-cache.js` / `label_frames.py`: lossless label-plane transfer and browser caching, local palettes and orthogonal extraction, nearby occupied-voxel lookup for surface selection.
- `results.js`: saved-score review and explicit application.

Compact numeric formatting preserves exact backing values until edited. Activity shows running elapsed time and completed duration; History lists committed edits. All runtime assets, including Three.js and fonts, are local.

## Optional Codex adapter

`assistant_mcp.py` runs in its own interpreter over stdio. Its eleven typed tools call only `POST /api/assistant/command` on 127.0.0.1. This route rejects browser origins and uses a random per-process adapter key. It only requests pairing until the user accepts the matching code in a tab which opted in. Normal browser requests under `/api/assistant/` require the existing mutation token. The server retains one active tab ID, a hash of the paired key, one in-flight request and an in-memory draft collection. The tab polls only during a session. Pausing, expiry, cancellation and disconnect revoke pending calls. No workspace is opened by the MCP process.

`assistant_bridge.py` mediates command delivery. The tab supplies live state when executing a call, applies view changes with existing viewer functions and acknowledges the matching source and overlay. The RPC response includes rendered state, with a separate 3D readiness field. The adapter keeps its key out of tool payloads. Browser approval authorizes this bridge only. Like the existing local server, it assumes other programs running as the same local user are trusted.

`assistant.py`, `assistant_masks.py` and `assistant_draft.py` manage per-session versions, labels, constraint strokes, image coordinates and reviews. Drafts are independent of the yellow selection and working mask. The lower-left origin of XY is converted for top-down image tiles. Full-resolution masks are retained in native array order. Active drafts and the reference for a comparison are protected during history trimming. The client uses the viewer's own transform for pins, overlays and strokes.

`jobs.py` submits frozen XY masks to the same sequential queue as legacy ETSAM. Assistant jobs run `assistant_worker.py` in the application environment for CPU tracking or the ETSAM environment for GPU inference. Cropping and automatic starting-slice repair are off. Frozen planes use finite foreground/background score values of ±100,000 outside the supported threshold range of ±100. The untouched score sentinel is −1,000,000. For partial reruns the previous binary mask outside the rerun interval is fixed at its selected threshold. This preserves those planes under later threshold changes. Opposing local tracks flag disagreement at bounded corrections. The new run does not merge in the opposite prediction. Warnings and voxel counts describe the initial threshold of zero.

Application is deliberately separate from generic job application. The panel must display the reviewed version. A five-minute reference binds the candidate, threshold, scope, destination and checksum. Under the workspace lock the server rechecks revision, current materials, collisions and disk capacity. It stages an add-only working copy and commits definitions and assignments together. A per-project receipt under `assistant-receipts/` is written before publication and updated after readback. A pending receipt is never retried automatically. Only the exact latest history item may be reversed through the tool. Project exports and ordinary file operations remain in the workbench.
