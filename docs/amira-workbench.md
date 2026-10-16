# AMIRA-inspired workbench requirements

This is the implementation and acceptance record for the user's supplied AMIRA screenshots and request for a professional volume workbench. Existing projects, geometry, inference jobs, exports, and RAM caching remain supported.

## Research and design basis

The supplied segmentation screenshot places source inputs, materials, selection assignment, and contextual tools in one left dock; three orthogonal slices and a 3D locator occupy the remaining area. The project screenshot separates data objects from their properties and rendering settings. We use those interaction patterns without copying Amira branding or presenting inactive controls.

Thermo Fisher's [segmentation guide, section 3.5](https://assets.thermofisher.com/TFS-Assets/MSD/Product-Guides/users-guide-amira-software-2019.pdf#page=116) documents selections separate from material assignment, linked viewing, locked materials, interpolation, and selection combination. Its [segmentation workroom documentation](https://www.thermofisher.com/us/en/home/electron-microscopy/products/software-em-3d-vis/3d-visualization-analysis-software/segmentation-workroom.html) supports contextual brush, lasso, region, threshold, and refinement tools. The [visualization tutorial](https://www.thermofisher.com/software-em-3d-vis/xtra-library/xtras/tutorial-3d-visualization) distinguishes orthogonal slices, surfaces, and direct volume rendering. These are distinct modes in Pickasso as well.

The user requested continued refinement to business-grade quality, retaining the blue theme, compact numbers, clear technical language, large viewport, and working RAM/job controls.

## Required acceptance

| Area | Required behavior | Verified evidence |
| --- | --- | --- |
| Workbench shell | Compact menus and workrooms, resizable/collapsible contextual dock, project objects, materials table, optional display settings; no duplicate tool palettes or decorative slogans | Rendered desktop, 1000 px and 390 px browser checks; current screenshots and native Edge review. Menus call the same tested import/edit/view/export workflows. |
| Selection model | Temporary selection persists independently of working labels; brush, erase, polygon, freehand lasso, rectangle, threshold, region grow, connected segment and whole material selection | `test_selection.py` covers independence, tool geometry, persistence, scopes, history and locks; real browser assignment journey. |
| Assignment | Add, Subtract and Replace are explicit; selection combination is separate; slice, independent-slices and 3D scopes are distinct; locked materials protected | Exact XYZ/scope/lock comparisons, both stale revision guards, assignment undo; race test verifies whole-component assignment resets a stale slice range. |
| Refinement | Fill enclosed holes, close small gaps, remove specks, keep largest component, smoothing, dilation/erosion/opening, interpolation; inspect selection before applying | Selection refinement geometry/cancellation fixtures; existing slab morphology equivalence tests; staging cancellation preserves working labels. |
| Material management | Independent 2D/3D visibility, color/name/lock, locate, select, merge, clear; selected component can move to another class | Material and HTTP suites cover merge with pick reassignment, scoped clear, locate, per-view visibility and atomic undo; renderer framebuffer opacity assertions. |
| Label objects | Working labels plus named immutable snapshots; inspect, restore and export the chosen snapshot | Material, HTTP and browser tests verify frozen arrays/geometry, cache isolation, restore constraints, restart, export and portable round trips. |
| Linked navigation | True XY/XZ/YZ/3D quad; matching axis colors, draggable crosshairs, per-pane slice controls and maximize/restore; physical aspect retained | Real Chromium quad test covers all planes, calibrated positions, crosshair dragging, per-pane slider, maximize and camera reuse. |
| 3D visualization | Three source planes, surfaces, genuine scalar volume and MIP; orthographic/perspective, standard view presets, plane opacity, bounds/grid/orientation, clipping, material selection | 15 visualization tests include actual volume/MIP pixels, both projections, clipping/picking, transparency, calibrated sampling and stable resource disposal; integrated renderer controls pass. |
| Inspection/review | Raw intensity/label/physical pointer probe; complete searchable/paged picks; component analysis and locate/select actions | Component API geometry/paging tests, actual source probes, complete pick paging (301 fixture), frozen read-only analysis, and exact coordinate callbacks. |
| Long tasks | Measured progress, elapsed duration, cancel, visible errors, no partial selection commits; viewing remains available while calculating | Task lifecycle/restart/failure/cancellation tests; concurrent HTTP image reads during component analysis; six delayed-response browser regressions. |
| Regression | Existing import, source cache, ETSAM, saved-score review, calibration, measurements, exports, undo and native Windows launch retained | 285 tests and 8 subtests pass (one optional live-GPU test skipped); nine native Windows smoke groups; live six-array hash preservation; isolated wheel HTTP smoke. |

## Scope boundaries

No AMIRA training product, registration suite, time-series pipeline, finite-element mesher, filament-tracing package, or commercial-license parity is implied. This work concerns the requested general volume visualization, navigation, segmentation, selection, labeling, and review workflows. Sampled 3D rendering must be identified as a preview; label export retains full resolution.

## Current status

Implemented and verified on 6 October 2026. The current native Windows app runs at `http://127.0.0.1:8787`. Restart preserved all three existing projects, their revisions, picks and measurements; all six source/label array SHA-256 hashes matched.

Evidence: [full test output](evidence/workbench-tests.txt), [native Windows smoke](evidence/workbench-windows.json), [live-data preservation](evidence/workbench-live-preservation.json), [package verification](evidence/workbench-package.json), and [current user guide](user-guide.md).

The first-run prototype checklist informed cursor-centered zoom, Shift-wheel navigation, explicit editing completion, separate result review, RAM loading, slice averaging and measured durations. No prototype files were changed.

Practical boundaries: scalar previews are sampled and quantized to 8 bits; surface previews are reduced. CPU selection cancellation checks between stages and waits for an active opaque SciPy call. Consistent label capture briefly holds the workspace lock and uses additional disk space; component computation then permits browsing. RAM-cache budgets do not cap every processing allocation. The optional live-GPU journey was not rerun in this pass; its earlier Windows/WSL evidence remains in the verification record. These checks establish behavior on the tested platforms, not a certification of every hardware, data size or scientific use.
