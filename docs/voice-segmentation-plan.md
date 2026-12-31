# Pickasso voice control and assisted segmentation

Implementation handoff for persistent mode • 17 December 2026 • Windows 10 and WSL2 • [Pickasso](../README.md) baseline `d05258b`

**Implementation update, 17 December** · The [setup and practice guide](codex.md) and [test report](verification.md#codex-integration--17-december-2026) describe the delivered version. The current build adds visible pointer tracking, optional change detection and browser-selected screen images. Voice connected in a short test. A full spoken segmentation session and independent scientific validation remain pending. The sections below preserve the original plan.

## What should feel different

Keep one hand on the mouse and your eyes on the tomogram. Point at a feature, discuss it in the Codex desktop conversation, see proposed masks in Pickasso, and keep the final scientific decision in your hands. The same actions should work from a typed Codex task. A normal Pickasso session must continue to work with no Codex installation, network or GPU.

Build both experiences in order.

1. **Guided review.** “Show this point in all three planes. Scroll forward five slices. Show the last preview again.” The visible workbench follows the conversation and reports what actually rendered.
2. **Assisted segmentation.** “Try to isolate the feature I marked. Give me a tighter option and show what disappears.” Codex chooses among bounded local operations, examines the information the user permits, identifies problems and proposes a mask. Each proposed voxel can be traced to a recorded operation or manual edit.

## Decisions and scope

| Decision | Plan |
| --- | --- |
| Voice and cost | Use the existing Codex desktop subscription. No separate paid voice or vision API, Jarvis Arc installation, account-token extraction or desktop takeover. Normal Codex usage limits and permissions apply. |
| Scientific workflow | Start with a description of a target on one XY slice, refine the mask together, approve that slice, then propagate in both directions across Z. Reviewing existing ETSAM results is a supporting feature. |
| Image access | The user permits sharing the data. Automatically request relevant overview images, crops and neighbouring planes from the connected project. Keep volume processing local to preserve full resolution and avoid transferring a whole stack for each turn. |
| Editing | Allow explicit spoken commands to make undoable label edits. No assistant command for deleting projects, deleting files, overwriting files, bulk label replacement or unprompted commits. |
| Scope | Build for Pickasso on this laptop first. Keep normal mouse and keyboard editing available at every stage. Other desktop apps, continuous screen capture, model training, cluster jobs and automatic external publication are outside this implementation. |

**Working defaults for the pilot.** Support either one marked instance or all matching structures, depending on the description. An explicit request for the whole stack runs both ways and produces a reviewable draft. Offer a short test interval and flag suspect sections. Start with installed tools and validate model suitability before adding a new dependency. No particular biological target, tomogram file or measured accuracy is assumed.

**Read first** · [Example session](#the-session-to-build) · [Integration test](#test-the-integration-before-building-the-full-experience) · [Mask generation](#turning-a-description-into-a-mask) · [Delivery and tests](#delivery-sequence-and-acceptance-checks)

## The session to build

| You say or do | Pickasso should do |
| --- | --- |
| Open a tomogram and connect Codex. “Go to Z slice 320.” | Move the active tab, wait for the requested source plane and confirm its displayed number. |
| “Outline just the rim of the round feature left of centre. Leave the inside empty.” | Return the active image with spatial context. Resolve the description to a marked region, show the proposed target and generate the first mask. If two targets fit, show A and B or request a click. |
| “You grabbed the neighbour on the right. Keep the top edge from the previous version.” | Display the change against the prior proposal, preserve protected areas, and keep both versions available. A click, exclusion stroke or brush edit supplies exact feedback when words are ambiguous. |
| “That slice is right. Propagate it through the tomogram.” | Freeze the approved binary mask as an anchor on that exact Z slice. Launch the requested propagation as a separate job. Keep manual navigation responsive. |
| “Show me where it might have gone wrong.” | Visit a ranked list of questionable transitions with adjacent planes, raw data and the proposed overlay. Include samples far from the anchor even if nothing was flagged. |
| “Fix this slice and redo just this section.” | Use the corrected slice as another anchor, preview a bounded rerun and show the difference. No change to approved slices or unrelated regions. |
| “Apply this result to a new material.” | Commit exactly the reviewed candidate with one undo step and report the material, scope and counts. “Undo that application” restores the prior labels. |

### Interaction details

- Keep a compact connection indicator with **Pause**, **Disconnect**, active target, proposal version and task status. Use the existing inspector and Activity tray. Do not cover the image with a chat panel. Pickasso shows connection and sharing state, not a fabricated microphone indicator.
- Any Z slice may be the starting slice. XY is the editable plane for stack propagation in the first release. XZ, YZ and 3D support inspection. If the user starts in an orthogonal pane, show the corresponding XY position and confirm the intended plane when ambiguous. A one-slice volume supports refinement alone.
- Spoken slice numbers follow the UI, starting at 1. Convert once to zero-based API indices. Arrays are ZYX, voxel positions XYZ, physical dimensions nm. Reject invalid ranges. Use the actual viewer transform for the upward XY Y axis, pan, zoom, device scaling, crops and aspect ratio. Test corners with an asymmetric phantom. Explicit voxel coordinates remain zero-based.
- “Here” refers to a pinned point or box on a known frame, never a stale hover. Reuse the crosshair and add labelled include/exclude marks that do not write picks or materials. Pin the target before a network round trip. For an unambiguous verbal description, try a first proposal without requiring a click.
- Show source, proposal, and additions/removals with toggleable outlines and opacity. Display target interpretation, plane, coverage, exclusions and the selected version. Support comparing up to three options, going back one proposal, correcting with a brush, and restoring the original view. Keep proposal history, temporary selection history and label undo distinct.
- Keep speech brief. Acknowledge meaningful changes, ask only when ambiguity affects the result, and report failures plainly. No spoken progress loop for each slice. “Looks good” selects a draft. “Propagate” starts a job. “Apply” changes working labels. Resolve ambiguous “undo” against the last visible action or ask which history.

## Test the integration before building the full experience

OpenAI documents [Voice in Codex tasks](https://learn.chatgpt.com/docs/features/voice), [local MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=app) and [Windows host options](https://learn.chatgpt.com/docs/windows/windows-app). These establish the available building blocks. A spoken call, image return, approval behavior and latency must be measured on the installed client. Do not rely on Windows screen context, a continuous microphone feed into Pickasso, tool calls from every utterance, or access to voice transcripts.

**First end-to-end test.** Start an isolated synthetic project. Make only state readback, slice navigation and one small image response work. Verify each layer in order.

1. Test the adapter with an MCP test client, including tool discovery and cancellation.
2. In a local typed Codex task, ask for a move to a known numbered slice. Check the visible browser and ask Codex to report a marker that appears only in the returned image.
3. Repeat by voice in the same supported task, then manually move the crosshair and ask what changed. Check for unwanted new tasks, repeated approvals, lost context and whether pixels reached the reasoning task. Record the local call time, render time and perceived end-to-end delay separately.
4. If desktop Voice cannot dispatch these tools, keep typed MCP and dictation working. Test a new voice-enabled task where supported. If tool images are unavailable, use numeric summaries and the local preview, with an explicit manual image attachment option. Mark any missing live evidence pending. Continue independent work and never claim a voice pass from simulated commands.

**Early scientific test.** As soon as a seed can be supplied, run a small representative stack through a candidate engine before investing in UI polish. Can a single chosen feature be followed for several planes without immediately absorbing its neighbours? Compare with a simple adjacent-slice baseline. Record an example of success and the first failure. If every engine fails, prioritise quick correction and extra anchors and describe the observed limitation. Voice control alone cannot establish model quality.

## Connection and ownership

```text
Codex desktop task (voice or text)
  ↕  local MCP over stdio
Optional Python adapter on the Pickasso host
  ↕  narrow loopback command API
Running Pickasso server  ↔  paired browser tab
  ↕                         viewer, anchor, status, preview
Workspace, saved scores, selection, tasks and model worker
```

- **Windows first.** Run the adapter beside the server with the same OS and paths. For a native Windows Codex host use Windows Python. For a WSL Codex host and native Pickasso, test launching the Windows adapter over WSL interop with clean stdio. Alternatively run both services in WSL and view from Windows. Detect the actual host first. Never expose the server on the LAN or open a public tunnel to solve a host mismatch.
- **Small optional dependency.** Use a compatible maintained Python MCP SDK in an optional extra or isolated environment. Keep normal installation and existing launchers independent. Supply a project-scoped example, setup check and removal instructions. Preserve unrelated Codex configuration and client approval settings. No secrets in the repo or prompts.
- **Single owner.** The adapter talks to the running instance. It never opens another writable Workspace. The server owns data, validation, calculations and commits. The browser owns the active view, cursor, panes, rendering and live interaction. A successful API request alone cannot prove which slice is on screen.
- **Connect deliberately.** In Pickasso, choose “Connect to Codex” on one tab and accept the pending local adapter. Use short-lived session credentials separate from the normal browser token. Keep localhost Host/Origin and mutation checks. No generic HTTP, filesystem, desktop, shell or JavaScript tool. Treat dataset text as data. Limits here apply to the Pickasso adapter. They do not revoke independent permissions granted to Codex by the user.
- **Two-way synchronization.** Add a small in-memory broker with bounded long polling, a tab heartbeat and ready/error acknowledgments. No polling when disabled. The browser publishes compact state on changes and coalesces scrolling. Use actor/session, request ID, expiry, project identity, project and selection revisions, view generation, frame identity, job and proposal IDs where relevant. Never hold the workspace lock while waiting on the browser or model.
- **Manual actions win.** A single active tab may claim a session. Reject or supersede old requests on manual movement, active drawing, modal dialogs, dataset switch, reload, pause or disconnect. Do not interrupt a stroke or steal focus. Expire proposals when their inputs change. Reconnect by reading state, never by replaying commands. Browser disconnect stops new work. Display the actual state of already submitted jobs and transactions.
- **Precise feedback.** Distinguish queued, rendering, ready, superseded, blocked and failed. Acknowledge the current loaded plane and matching overlay. Report a slower mesh separately. An uncertain write outcome triggers a receipt lookup and state refresh, never an automatic retry.

## Tool contract

These are proposed tool names. Keep the set small and typed. Codex interprets the language. Pickasso validates concrete arguments and computes masks. Use MCP instructions and a short task guide with examples for common corrections. Avoid a second speech recognizer or a second language model service.

| Tool | Inputs and observable outcome |
| --- | --- |
| `get_context` | Current tab, dimensions, spacing, display slice, coordinates, active material, locks, view ID, draft and job status. Describe a snapshot as read-only. |
| `set_view` | Change absolute or relative slice, crosshair, layout, zoom, contrast, averaging, layer visibility or opacity. Return actual state and render status. |
| `inspect_region` | A known frame and optional point, box, zoom or nearby planes. Return labelled image tiles, crop transform, intensity summary and coverage. |
| `propose_mask` | Target, region, positive/negative constraints, method and optional parent draft. Return versioned candidates, an overlay, geometry and differences. |
| `refine_mask` | Select a candidate, constrain a region, include/exclude marks, keep or restore a prior part, adjust parameters, or revert a draft. Never touch saved labels. |
| `propagate_mask` | Exact approved draft, explicit depth range or whole stack, method and optional correction anchors. Return an immutable input receipt and job ID immediately. |
| `job_status` / `cancel_job` | Progress, coverage, warnings and terminal status. Cancel only the specified job owned by this session. Never infer completion from elapsed time. |
| `review_result` | Inspect a slice, next warning, orthogonal context, threshold alternative, difference map or commit summary. Return a reference for the exact candidate currently shown. |
| `apply_reviewed` | Only a current reviewed reference, explicit target, scope, operation and request ID. Return a commit receipt or block with a reason. |
| `undo_application` | Reverse the named latest eligible assistant commit if the top history record and revision still match. Otherwise show history without acting. |

Every successful result identifies the state it refers to. Errors distinguish missing connection, stale view, unsupported plane, empty seed, unavailable model, conflict, insufficient resources and failed rendering. Keep result payloads bounded. Avoid exporting raw logs, command lines, file paths or browser chrome.

### How the assistant sees the data

Give Codex an automatically generated overview plus native-detail tiles on demand. It may inspect any relevant slice in the connected tomogram without asking for each crop. Include the raw image without overlay alongside the proposal, plus adjacent slices when useful. Include frame identity, crop origin and scale, axis, display limits, averaging, orientation, physical calibration and legend outside the pixel data. Describe when geometry is assumed. Use cached frames only when they match the requested generation.

Return images through MCP image results to the reasoning task. Never rely on the mouse position in a screenshot. Convert proposed marks from tile coordinates back to the native plane, show them and compute with real source values. Quantized previews, slab averages and simplified meshes are display aids. Model outputs and quantitative measurements use native-grid data with documented preprocessing. Report exactly which views were inspected. Make sharing visible and stop new image responses on disconnect. Images and tool results sent to Codex are processed outside Pickasso. The local app need not record audio or store chat transcripts.

## Turning a description into a mask

### A. Get one slice right

1. Interpret the description as a short editable target specification. Capture single instance versus all matching objects, edge versus filled region, inclusions, exclusions and where to look. Use the image to mark one or more tentative regions. If the feature is invisible or multiple interpretations survive, surface the ambiguity. An approximate locator is useful. It must never masquerade as a finished contour.
2. Compute a small set of native-resolution proposals locally. Start with existing compatible saved scores when relevant, seeded connected components, local intensity/edge methods and constrained region growing. Adapt the method to the requested shape. Separate a thin boundary from its filled interior. Never fill holes or keep only the largest component by default. Reuse numerical code from `processing.py` and `selection.py` without changing the user's existing selection.
3. Give each proposal a stable ID, method, parameters, masks, inclusion/exclusion constraints and parent. Compare counts, boundary position and changes against the current draft. Return one recommended option and alternatives only if materially different. If the model cannot resolve fine detail, ask for one precise point or short stroke, or let the user paint the difference.
4. Local refinements must change only the requested region. Outside the edit region, preserve the parent mask exactly. Preserve explicit positive and negative corrections, allow undo of a specific refinement, and show a difference overlay. If the user says “less” or “tighter”, provide a reversible preview and describe which parts changed.
5. Approval freezes a full native XY mask, source identity and Z index, target description, optional object IDs, review version, checksum and provenance. Reject empty initial masks. Preserve approved negative areas as well as positives. The user does not need to alter their working labels to start a job.

### B. Propagate the approved mask

- The current `Jobs.submit` takes a class from a working label plane. Extend it to accept a validated immutable draft reference, mutually exclusive with the old seed class. The server creates the worker input. Never accept a caller-supplied path. Keep the legacy route working and use the same frozen seed when retrying an assistant run.
- Run independent passes toward higher and lower Z indices from the chosen slice, including off-centre and endpoint starts. Process both ends of the requested interval exactly once in the assembled output. Track processed coverage separately from background. Allow the target to end naturally. Do not fabricate a nonempty mask in every plane or jump to a similar neighbour after disappearance.
- Existing `etsam_worker.py` decodes the first mask and can change it. Make the original approved binary anchor authoritative for seeding and the final output. If an engine internally refines a prompt, use the frozen anchor for its initial handoff where supported and verify the actual behavior. Preserve anchor bits after every score threshold, preview, mesh, rerun, commit and export readback. Disable border cropping when it would remove approved content. Test with anchors near all four edges.
- Keep one GPU job at a time. Use bounded blocks, memory maps, responsive progress, cancellation, clear failure states and unique result folders. Preflight available disk including full-grid scores, snapshots and scratch. Measure peak VRAM on the 6 GB RTX 4050. Reduce block size after a memory failure with a bounded retry. If a model cannot fit, retain the approved seed and give an actionable alternative. Never publish incomplete output as a finished volume.
- Reuse saved scores for threshold previews. Use the same full-resolution mask builder for every display and apply path. For current ETSAM scores require a finite value other than the unprocessed sentinel `-1e6`, strictly above the chosen threshold, with anchors overriding thresholds. Never interpret a score as a calibrated probability.
- Flag abrupt area, centroid, component-count and overlap changes, boundary contacts, gaps, unexpected reappearance and block seams. Distinguish natural endings from suspected loss. Calibrate thresholds against local variability, show the reason per flag, and include regular samples of apparently good regions. These are review priorities, never proof of accuracy.
- Make corrections into additional frozen anchors. Split at neighbouring anchors and rerun only affected intervals. For a bounded interval compare forward and backward candidates, flag disagreement and avoid blindly merging them. Keep an earlier result available for comparison. Preserve all unaffected slices and anchors bit for bit. An explicit end-of-object mark may constrain an interval to background.

### Choosing the engine

The assistant can interpret language, locate an approximate target and evaluate rendered proposals. A local algorithm must resolve native pixels and track the target. Do not send the text description straight to a model that only accepts image or mask prompts.

- For membranes, evaluate the existing seeded [ETSAM](https://jianlin-cheng.github.io/ETSAM/) path first. Its published task is cell membrane segmentation. A rim, a filled compartment and one specific membrane among many require different tests. Evaluate whether it spreads beyond the intended instance.
- For other objects, build a transparent local baseline using constrained region growing, previous-mask overlap, local image evidence and explicit exclusions. Use the same draft and review interface. Treat this as a baseline with measurable failure modes, particularly in weak contrast, branching structures and ambiguous contacts.
- If that baseline fails and an additional local model is desired, compare a small [SAM 2.1](https://github.com/facebookresearch/sam2) predictor on identical cases. It accepts point, box and mask guidance. Cryo-ET performance and memory fit are unverified. Isolate additional weights and dependencies from ETSAM, record license and version, and keep it optional. Prefer the simplest method that reduces corrections while preserving quality. Report a failure if no method does so.
- Following one instance and discovering all instances of a class are different tasks. A seed cannot specify examples that never intersect its plane. For an “all” request, show which regions have support, check additional slices for new objects and collect additional examples as needed. Never claim exhaustive coverage because every Z slice was processed.

## Applying a result and protecting existing work

Use a dedicated assistant draft store, separate from both `mask.npy` and the existing yellow selection. Job inputs and results use unique IDs and immutable versions. Keep recent drafts bounded, protect all approved anchors and preserve recoverable job metadata across restarts. Store compact diffs or per-plane masks where feasible. New job files live inside the managed workspace. The feature must never delete projects, remove snapshots, overwrite source or exported files, unlock classes or write arbitrary paths. Normal undoable changes to the app's managed working state are the intended exception for label edits.

1. Enable spoken application for the paired session. The assistant must receive an explicit user instruction to apply the current result or undo a specified action. A proposal, prediction, praise or approval to propagate is insufficient. Typed instructions in that same task have equivalent authority. MCP alone cannot authenticate who spoke or prove an utterance was spoken. Keep a preview-only switch and visible pause control. Respect any client-level approvals.
2. Show a commit summary with destination, exact scope, processed and unprocessed coverage, added/removed counts, collisions, protected labels and anchor agreement. Default to a newly named material assigned only to background. A conflicting mask must be revised or explicitly accepted as a displayed conflict-free version. Never silently clip the approved slice. If exact preservation is impossible, block and highlight the conflict. Existing material updates require explicit scope and a matching preview. Leave other classes untouched.
3. Bind a short-lived review reference to the session, project revision, candidate checksum, target, coverage, threshold and mode. Check again inside the same server-side critical section as the write. Reject stale results, active conflicting edits, snapshot mode, locked targets and wrong projects. A changed threshold or new correction invalidates prior review. Make retries idempotent with request IDs and durable commit records. Reject duplicate application after restart.
4. Reuse transactional workspace commit and undo facilities, creating a material and its assignments together. Preflight disk and actual undo capacity before committing a large volume. If rollback cannot be guaranteed, keep the draft and report what would be needed. Avoid the existing blanket job replacement route, which can clear the target across the volume and overwrite other unlocked labels. Preserve the source file and areas outside the requested coverage.
5. Record operation, model and weights version when applicable, parent results, anchor identities, transforms, parameters, revisions, timing, review decisions and counts. No raw voice logging. After a write, refresh the paired viewer, verify the actual stored result against the accepted mask, and return the revision. Block an undo that would reverse an intervening manual edit.

## Delivery sequence and acceptance checks

Work from the existing Pickasso repository. Preserve uncommitted changes and open workspaces. Use an isolated test workspace, the existing Python environments where suitable, and the existing pytest and browser test patterns. Use [the architecture notes](architecture.md), [user guide](user-guide.md) and [prior verification](verification.md) as references, checking behavior against the current code. Paths beginning with `static/` below are relative to `pickasso/`. Keep each milestone usable and update a short progress log with passing commands, evidence and unresolved items.

| Order | Work and likely files | Exit check |
| --- | --- | --- |
| 0 | Confirm Windows/WSL host, local launchers, model availability and a disposable demo. Add the minimal MCP adapter, server broker and browser listener. | Complete the typed, image and voice checks above. Mark unavailable live checks separately. |
| 1 | Extract viewer commands from `static/app.js` into testable functions. Add a small session panel, view generations, image tiles and target marks. | A command affects exactly the paired tab. The same known point aligns at multiple zooms, in all panes and after manual movement. |
| 2 | Build draft storage, candidate generation and comparison. Integrate `static/selection.js` and `static/results.js`. | From a verbal target, produce a visible mask, exclude a neighbour, restore an edge and approve without changing working data. |
| 3 | Add immutable seed support in `jobs.py`, propagation in the appropriate worker and shared preview composition. | Full synthetic stack covered in both directions from an arbitrary plane. No differences on approved anchors at any threshold. Test one small real GPU run if available. |
| 4 | Add warning navigation, additional anchors, partial reruns, orthogonal and 3D previews. | Correct a known drift. An unaffected interval remains identical. A cancelled or failed run leaves the previous result usable. |
| 5 | Add reviewed apply and undo via `server.py` and `workspace.py`, with an exact change summary. | Repeated, stale or ambiguous calls cannot cause a second write. Applying and undoing restores the original voxel assignments and material definitions, including locked classes. |
| 6 | Complete a representative end-to-end pilot, document setup and recovery, and package the optional adapter. | Windows launch works with and without the adapter. Report what passed on real hardware, what used fixtures, and what still needs live voice or scientific review. |

### Focused tests and measurement

- **Deterministic fixture.** Create an asymmetric volume with a hollow object, a close neighbour, weak edges, a disappearing section, distractors, anisotropic spacing, a locked material and known masks. Include an off-centre seed and a partial processing range. Exercise empty and single-slice cases. Check native-grid coordinates and pixel identity independently of the displayed image.
- **Integration.** Follow the temporary-server setup in `tests/test_workbench_browser.py` and race tests. Cover an actively drawn stroke, rapid navigation, two tabs, stale replies, cancelled jobs, lost acknowledgments, session expiry, restart, missing model, changed label revision, read-only snapshots, insufficient disk and a duplicate apply. Confirm no assistant edits to the original user selection, raw data or unrelated materials. Check normal viewing with the feature disabled.
- **Model evaluation.** Use the same approved seed for competing engines. On a suitable copy of a tomogram, choose independent reference slices near, midway and far from the anchor in both directions, including difficult boundaries and plausible absence. Hold those references out of refinement. Report the initial and corrected results separately. Exclude approved slices from propagation accuracy. Never score the model against its own proposal as ground truth.
- **Metrics.** Measure Dice or IoU for filled targets, boundary precision/recall at a stated physical tolerance for thin structures, misses, false positives on empty slices, neighbour switches and time spent correcting. Record how performance varies with distance from the seed. Compare matched regions against manual work with the same acceptance criteria. If references are missing, report qualitative review and time only. Treat a single tomogram as a pilot.
- **Responsiveness.** Time speech-to-visible-action separately from local work. Record median and slow cases for navigation, crop return, preview and propagation, and peak RAM, GPU memory and temporary disk. Compare with existing scrolling performance on the same fixture. Aim for immediate local visual feedback, preserve normal manual scrolling, and show progress for slower operations. Do not promise a fixed voice latency.
- **Release evidence.** Run focused tests per milestone. At integration run the affected workspace, server, model, preview and browser regressions. Save a short results table and a synthetic demonstration with no personal files in the repo. Document the connection, limitations, supported phrases, undo, troubleshooting, disable/uninstall procedure and known scientific failure modes in the user guide. Update the architecture and verification records.

### Five-minute practice session

Use a prepared small volume with a clearly visible hollow ring on displayed slice 8, a second nearby object, and a fixed test result with a deliberately faulty section. Keep the deterministic result clearly labelled as a fixture. Repeat with live inference separately.

1. “Show me slice eight. What do you see near the left side?” Verify the slice changed and an image reached the task.
2. “Outline the wall of the ring on the left. Exclude its centre and the other ring.” Verify the three regions independently.
3. “Show me a slightly wider wall. Compare that with the first one. Go back.” Verify the original draft is restored exactly.
4. “Propagate this version through the whole stack.” Check the first and last planes, the approved plane and the number of unprocessed slices.
5. “Show the most suspicious transition.” Correct it, rerun the affected interval and compare with the saved version.
6. “Apply this version as a new material called Practice. Undo that application.” Check the before and after states. Disconnect, issue another harmless navigation request and verify the tab stays put.

### Persistent-mode handoff

Start at milestone 0 and proceed in order. Build the entire workflow from an approved slice to a reviewed volume. If live speech requires the user, leave a reproducible brief check and continue through the typed and simulated interfaces. Keep the desktop voice claim unverified until someone actually speaks and sees the corresponding result. If no representative data has been identified, complete the synthetic test and report the missing real-data evidence. Never substitute a silently modified production project for a test copy.

Deliver a working local integration, documented launch path, a practice volume, focused verification results and a short list of remaining limitations. The success criterion is that the user can describe a target, refine it naturally, preserve that slice, inspect the full result, correct drift and apply or undo it without writing code or managing intermediate files.
