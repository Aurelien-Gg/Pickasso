"""Install the optional adapter in isolation and configure only this local project."""

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START, END = "# BEGIN Pickasso local adapter", "# END Pickasso local adapter"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--windows-server", action="store_true", help="From a WSL Codex host, use native Windows Pickasso."
    )
    parser.add_argument("--port", default=8787, type=int)
    parser.add_argument(
        "--remove", action="store_true", help="Only remove this script's managed configuration."
    )
    args = parser.parse_args()
    if not 0 < args.port < 65536:
        parser.error("Invalid port.")
    config = ROOT / ".codex" / "config.toml"
    previous = config.read_text(encoding="utf-8") if config.exists() else ""
    if START in previous:
        before, rest = previous.split(START, 1)
        if END not in rest:
            parser.error("Incomplete Pickasso configuration. Check .codex/config.toml.")
        base = before + rest.split(END, 1)[1].lstrip("\n")
    else:
        base = previous
    if args.remove:
        if base != previous:
            config.write_text(base, encoding="utf-8")
        return
    if "pickasso" in tomllib.loads(base).get("mcp_servers", {}):
        parser.error("An unmanaged pickasso entry already exists. Keeping it unchanged.")
    windows = sys.platform == "win32" or args.windows_server
    root = ROOT / (".venv-pickasso-mcp" if windows else ".venv-pickasso-mcp-linux")
    python = root / ("Scripts/python.exe" if windows else "bin/python")
    script = ROOT / "pickasso" / "assistant_mcp.py"

    def target(path):
        if args.windows_server and sys.platform != "win32":
            return subprocess.check_output(["wslpath", "-w", str(path)], text=True).strip()
        return str(path)

    if not python.exists():
        bootstrap = (
            ROOT / ".venv-windows" / "Scripts" / "python.exe" if args.windows_server else sys.executable
        )
        subprocess.run([str(bootstrap), "-m", "venv", target(root)], check=True)
    subprocess.run(
        [str(python), "-m", "pip", "install", "--disable-pip-version-check", "mcp>=1.26,<2"], check=True
    )
    subprocess.run([str(python), target(script), "--help"], stdout=subprocess.DEVNULL, check=True)
    block = [
        START,
        "[mcp_servers.pickasso]",
        "command = " + json.dumps(str(python)),
        "args = " + json.dumps([target(script), "--port", str(args.port)]),
        "startup_timeout_sec = 30",
        "tool_timeout_sec = 120",
        END,
        "",
    ]
    text = base + ("\n" if base and not base.endswith("\n") else "") + "\n".join(block)
    tomllib.loads(text)
    config.parent.mkdir(exist_ok=True)
    if text != previous:
        config.write_text(text, encoding="utf-8")
    print("Configured the Pickasso project. Open a new local Codex task in", ROOT)


if __name__ == "__main__":
    main()
