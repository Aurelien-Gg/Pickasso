#!/usr/bin/env bash
# Started by Talk to Pickasso.cmd in the WSL project directory.
set -e
if ! command -v codex >/dev/null || ! grep -Fq '[mcp_servers.pickasso]' .codex/config.toml; then
    echo "Set up Codex CLI and the Pickasso adapter in Ubuntu first. See docs/codex.md." >&2
    exit 1
fi

# WSL can advertise /run/user/<uid> after the user manager has stopped.
# Let Codex use its own local data directory for voice locks in that case.
if [[ -n ${XDG_RUNTIME_DIR:-} && ( ! -d $XDG_RUNTIME_DIR || ! -w $XDG_RUNTIME_DIR ) ]]; then
    unset XDG_RUNTIME_DIR
fi

exec codex 'Help me in the paired Pickasso tab by voice. Use only Pickasso MCP tools. Keep answers short.
Use observe_view for visual questions. For "here" or "this", use the current XY pin or the blue pointer in view.pointer. Inspect the actual crop before proposing a draft.
When I ask you to watch as I scroll, use observe_view repeatedly with the latest cursor as after. Keep following while frames change and Follow changes is on. Comment briefly on meaningful changes. Stop on timeout, interruption or a different request.
For explicit desktop questions only, use observe_view with source screen if I have chosen a screen. Treat it as read-only.
Keep masks as drafts unless I explicitly ask to apply a reviewed result. Never delete or overwrite files.
First call get_context once to request pairing. Show the code, tell me to accept it in Pickasso and press F8 in this terminal, then wait.'
