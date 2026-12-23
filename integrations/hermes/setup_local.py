"""Prepare private runtime config and, optionally, this project's macOS login service."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-source", required=True)
    parser.add_argument("--hermes-python", required=True)
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--session-key", required=True)
    parser.add_argument("--install-service", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    runtime = root / "runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    speech_python = root / "speech/.venv/bin/python"
    gateway_python = root / "gateway/.venv/bin/python"
    for python in (speech_python, gateway_python, Path(args.hermes_python)):
        if not python.is_file():
            raise SystemExit(f"Missing interpreter: {python}")
    models = runtime / "models"
    for name in ("qwen3-asr-1.7b-bf16", "qwen3-tts-1.7b-customvoice", "silero_vad.onnx"):
        if not (models / name).exists():
            raise SystemExit(f"Missing local model: {name}")
    bootstrap = ("import sys,runpy; source=sys.argv.pop(1); target=sys.argv.pop(1); "
                 "sys.path.insert(0,source); import hermes_bootstrap; runpy.run_path(target,run_name='__main__')")
    config = {
        "device_id": args.device_id,
        "hermes_command": [args.hermes_python, "-I", "-c", bootstrap, args.hermes_source,
                           str(root / "integrations/hermes/native_worker.py"), "--session-key", args.session_key],
        "speech_command": [str(speech_python), str(root / "gateway/stackchan_mcp/assistant/speech_worker.py"),
                           "--asr-model", str(models / "qwen3-asr-1.7b-bf16"),
                           "--tts-model", str(models / "qwen3-tts-1.7b-customvoice")],
        "vad_model": str(models / "silero_vad.onnx"), "state_path": str(runtime / "assistant-state.json"),
        "speaker": "Serena", "mode": "简洁",
        "tool_command": [str(gateway_python), "-m", "stackchan_mcp.assistant.control",
                         "--env-file", str(root / "gateway/.env")],
        "voices": {"Serena": "Serena", "瑟琳娜": "Serena", "Vivian": "Vivian", "薇薇安": "Vivian", "福叔": "Uncle_Fu"},
    }
    path = runtime / "assistant.json"
    if path.exists():
        raise SystemExit("Runtime config already exists; edit it explicitly instead of overwriting it")
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2))
    path.chmod(0o600)
    print("Prepared private runtime config")
    if args.install_service:
        label = "ai.stackbridge.assistant"
        plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        if plist.exists():
            raise SystemExit("Service definition already exists; preserve and inspect it before replacing")
        plist.parent.mkdir(parents=True, exist_ok=True)
        definition = {"Label": label,
            "ProgramArguments": [str(gateway_python), "-m", "stackchan_mcp.assistant.service",
                                 "--config", str(path), "--env-file", str(root / "gateway/.env")],
            "WorkingDirectory": str(root / "gateway"), "RunAtLoad": True, "KeepAlive": True,
            "ThrottleInterval": 15, "StandardOutPath": str(runtime / "service.log"),
            "StandardErrorPath": str(runtime / "service.log"),
            "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                     "PYTHONUNBUFFERED": "1", "HF_HUB_OFFLINE": "1"}}
        with plist.open("wb") as handle:
            plistlib.dump(definition, handle)
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], check=True)
        print("Installed ai.stackbridge.assistant login service")


if __name__ == "__main__":
    main()
