# Segment a tomogram with Codex

Keep Pickasso open in your browser and use one local Codex task for the conversation. The assistant can inspect the current slice, move the viewer, build a proposed mask, and track it through Z. Nothing changes your working labels until you explicitly apply a review. Ordinary Pickasso use is unchanged when disconnected.

## First session on this laptop

1. Launch **Start Pickasso.cmd** in the Pickasso folder. If an older server is still running, finish pending jobs and restart that server to load the new version.
2. Choose **Codex** in the header, then **Practice volume**. This creates a small synthetic project. For your own data, open a volume instead. Select **Connect**.
3. Double-click **Talk to Pickasso.cmd** in the same folder. This starts a local Codex task in Ubuntu on WSL and asks for a pairing code. Keep this terminal open. If you already have a new local task in the project, ask it to call `get_context` once instead.
4. Match the eight characters and click **Accept** in Pickasso. In the paired terminal press **F8** or enter `/voice`. Wait for **listening**. Use **F9** to mute and **F8** again to stop. You can type in the same task. The Codex desktop app also has [Start voice chat](https://learn.chatgpt.com/docs/features/voice) on supported hosts. Use only one task for a connection.
5. Say “Use Pickasso to look at this slice and tell me what you see.” On the practice volume check for two rings and a bright square above the right ring. Ask “Go to slice 10”, verify the number and return to slice 8. If Codex cannot identify the actual image, stop before relying on any visual judgment.

## Pointing and following changes

- **Follow my pointer on XY** shows a blue ring after you hold the mouse still over a loaded XY plane for about half a second. Keep the ring on the feature as you say “Draft a mask for this wall, keeping the centre empty.” Check the coordinates in the panel. **Pin point** sets a persistent gold marker that takes priority on its slice. Use **Clear pin** to return to pointing.
- **Follow changes during review** lets you say “Use Pickasso to watch while I scroll. Tell me when this wall breaks up.” Use **Shift + mouse wheel** or the slice slider. Pause briefly on each plane you want reviewed. Codex can call `observe_view` repeatedly to receive the next settled view. A wait ends after 12 seconds by default, with a 20-second maximum per call. If the task stops following, ask it to resume. Uncheck the box to stop a wait.
- **Share screen…** opens your browser’s picker for a tab, window or monitor. Only use it if you want Codex to inspect something beyond the Pickasso image. Say “Look at my shared window and explain the highlighted control.” The selected view is read-only through this tool. No desktop audio is requested. The browser retains a live preview source and sends individual requested frames to Codex. **Stop sharing**, the browser’s stop button, **Pause** and **Disconnect** end that capture. Stopping voice alone leaves the paired task open.
- This setup uses Codex Voice and image requests. It can miss changes between requests and cannot act mid-word like [Skydive](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac). A displayed image includes the viewer’s zoom, contrast and overlays. Ask for `inspect_region` for raw plane detail.

Codex handles the microphone and conversation under your normal account permissions. No additional API key is needed. **Requested images and tool results leave the local app.** This includes selected screen content, crops, material names, measurements and proposal details. Computation, raw volume storage and mask editing stay in Pickasso. Disconnecting stops new requests but does not retract previous results or revoke other tools available to the task.

![Linked views of the synthetic ring and the initial volume proposal](screenshots/assistant-quad.png)

## Practice from one slice to a volume

Start in the XY plane. Try each sentence as a separate turn and inspect the result.

| Say | Expect |
| --- | --- |
| “Outline only the dark wall of the left ring. Leave its centre empty and ignore the other ring.” | A teal proposal. If the target is ambiguous, select **Pin point** and click on the wall. |
| “Make the wall one pixel wider. Show what changed.” | Lime additions and pink removals. Toggle **Changes**, use **Outline**, or switch between the current version and two recent alternatives by ID. |
| “Go back to the first draft.” | The previous mask returns. **Back** affects drafts alone. |
| “Use the local tracker to propagate this mask across the whole stack.” | A job in **Activity**. The accepted slice becomes a fixed anchor. |
| “Review that result in Four views. Show me the suspicious transitions.” | XY, XZ, YZ and a reduced 3D surface. The weak wall on slice 15 is a deliberate stress test. Click a flagged Z number to visit it. |
| “On slice 16, correct this result by outlining the left ring again. Rerun only slices 15 through 21.” | A new job keeps the frozen mask on slice 8, adds the approved slice 16, and preserves the earlier interval. Slice 15 can still need manual correction. |
| “Prepare the current volume for a new material called Accepted.” | Review the destination, extent, conflicts, protected voxels and anchor list. |
| “Apply the reviewed result to Accepted.” | Enable **Allow undoable label edits** for the session first. One undoable add creates the material and writes the approved voxels. |
| “Undo that application.” | Reverts that edit only if it is still the latest. Use **History** for other edits. |

The starting slice and additional approved slices are stored exactly. Threshold changes cannot move their boundaries. If you specifically correct an existing anchor, the new version supersedes that anchor in the new job. Older jobs remain separate. Full-volume processing can legitimately produce empty slices.

## Refining a real target

- Describe **one instance** or **all matching features**, whether the interior is part of the target, and which neighbours to exclude. For a weak or crowded boundary, pin a point on the feature and ask for a tighter crop. Use **Paint +** or **Paint −** for one correction stroke at the current brush size. Use **Correct slice** to start from a propagated plane. Ask explicitly to correct the existing result when replacing a plane.
- Try “Use my current selection as the draft on this slice” for difficult outlines. Existing selections, label masks and completed ETSAM scores can supply the initial plane. The assistant works on a separate copy. Say whether to keep disconnected components.
- Slice numbers start at 1, just like the displayed controls. Voxel coordinates start at 0. Images sent to Codex use single planes, independent contrast and native orientation. They can look different from the averaged or gamma-adjusted viewer. A small crop preserves more detail than a whole-plane thumbnail.
- **Local tracker** follows nearby components with similar intensity. It is useful for well-separated features but can lose the target at poor contrast. It stops tracking in a direction after loss. **ETSAM** uses the installed CUDA worker and is intended for membranes. It may continue onto other structures or past the natural end. Check a short range before a long run. Scores are not probabilities.
- Inspect both ends, weak regions and some unflagged slices. A warning suggests where to look. It does not establish an error. The warning list describes the original score threshold. For a new object that never crosses the starting slice, add examples separately. No engine can guarantee exhaustive discovery from a single mask.
- **Review draft** in Activity reopens a completed assistant job for the paired project. A working label revision change invalidates earlier write approvals. Drafts in memory end at disconnect. Saved jobs, applied labels and undo history are separate. The adapter can add to background or an existing unlocked target. Any collision with other materials blocks application. Resolve overlaps in a new proposal. File deletion, export, class clearing and blanket replacement are unavailable through these tools.

## Stopping and recovery

**Pause** stops new tool actions. **Disconnect** releases the tab. Closing a tab, switching datasets or losing the connection can require reconnecting. Jobs that already started continue. Cancel one from **Activity** if needed. Reopening a browser tab does not replay commands. If a write times out, ask Codex to check its receipt and look at History before doing anything else. A pending receipt requires checking the actual labels.

If the pairing code never appears, verify the task folder, host, port and server version. Use one tab and one Codex task. A pending code lasts 90 seconds. Reconnect if the adapter restarted. A session ends after four hours or a prolonged loss of contact. Leave the tab awake and finish any drawing or dialog before asking it to move. If voice doesn't dispatch tools, try a typed request to isolate the voice connection.

## Setup on another installation

The optional adapter uses an isolated Python environment and [project-level MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=app). Run commands from the repository root. First set up Pickasso using the normal launcher. Pick **one** setup matching the host that runs Codex.

| Codex host and Pickasso server | Command |
| --- | --- |
| WSL Codex and Windows Pickasso, as configured here | `python3 scripts/connect_codex.py --windows-server` |
| Windows Codex and Windows Pickasso | `.venv-windows\Scripts\python.exe scripts\connect_codex.py` |
| Linux or WSL for both | `python3 scripts/connect_codex.py` |

Use Python 3.11 or newer. Add `--port 8790` for a Pickasso instance on that port. Only one host configuration is active in the project file at a time. Reopen the trusted local project in Codex. The generated paths are machine-specific and ignored by Git. To remove the managed entry, run the same setup script with `--remove`. This preserves the workspace and unrelated configuration. Normal Pickasso launching does not depend on the adapter.

See [verification results](verification.md#codex-integration--17-december-2026) for current evidence and limitations.
