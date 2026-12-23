"""Opt-in, feedback-checked head motion acceptance on the connected robot.

Run with gateway/.venv/bin/python. Stops on missing feedback, stalled motion,
or a disconnected device; writes recovery evidence under ignored runtime/.
"""
import argparse
import asyncio
import json
from pathlib import Path
import time

import httpx
from dotenv import dotenv_values
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True)
    parser.add_argument("--cycles", type=int, default=10, choices=range(1, 51))
    args = parser.parse_args()
    config = json.loads((root / "runtime/assistant.json").read_text())
    env = dotenv_values(root / "gateway/.env")
    token = env.get("STACKCHAN_TOKEN") or env["BEARER_TOKEN"]
    report_path = root / "runtime/hardware-verification.json"
    stop_file = root / "runtime/stop-hardware-verification"
    report = {"started_at": time.time(), "device_id": config["device_id"], "steps": [], "passed": False}

    def record():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        report_path.chmod(0o600)

    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token},
                                 timeout=30, trust_env=False) as http:
        async with streamable_http_client("http://127.0.0.1:8770/mcp", http_client=http) as (rd, wr, _):
            async with ClientSession(rd, wr) as client:
                await client.initialize()

                async def call(name, **params):
                    result = await asyncio.wait_for(client.call_tool(name,
                        {**params, "device_id": config["device_id"]}), 15)
                    value = json.loads(next(c.text for c in result.content if c.type == "text"))
                    if result.isError or (isinstance(value, dict) and (
                            value.get("error") or value.get("ok") is False)):
                        raise RuntimeError(f"{name}: {value}")
                    return value

                async def move(label, yaw, pitch, speed=30):
                    if stop_file.exists():
                        raise RuntimeError("Stopped by local stop file")
                    before = await call("get_head_angles")
                    distance = max(abs(before["yaw"] - yaw), abs(before["pitch"] - pitch))
                    deadline = time.monotonic() + max(4, distance / speed * 2 + 2)
                    started = time.monotonic()
                    requested = {"yaw": yaw, "pitch": pitch}
                    dispatched = await call("move_head", yaw=yaw, pitch=pitch, speed=speed)
                    yaw = dispatched.get("yaw_target", yaw)
                    pitch = dispatched.get("pitch_target", pitch)
                    await asyncio.sleep(.4)
                    previous_error, last_progress = distance, time.monotonic()
                    while True:
                        if stop_file.exists():
                            raise RuntimeError("Stopped by local stop file")
                        pose = await call("get_head_angles")
                        if pose.get("moving"):
                            if time.monotonic() > deadline:
                                raise RuntimeError(f"Timed motion did not settle: target=({yaw},{pitch})")
                            last_progress = time.monotonic()
                            await asyncio.sleep(.2)
                            continue
                        remaining = max(abs(pose["yaw"] - yaw), abs(pose["pitch"] - pitch))
                        if remaining <= 3:
                            break
                        if remaining < previous_error:
                            last_progress = time.monotonic()
                        if time.monotonic() > deadline or time.monotonic() - last_progress > 1.5:
                            raise RuntimeError(f"Position did not converge: target=({yaw},{pitch}), actual={pose}")
                        previous_error = remaining
                        await asyncio.sleep(.3)
                    report["steps"].append({"label": label, "requested": requested,
                        "target": {"yaw": yaw, "pitch": pitch},
                        "actual": pose, "elapsed_s": time.monotonic() - started})
                    record()
                    print(label, json.dumps(pose, ensure_ascii=False), flush=True)
                    await asyncio.sleep(.15)

                try:
                    report["initial"] = await call("get_head_angles")
                    low = report["initial"].get("pitch_min", 5)
                    high = report["initial"].get("pitch_max", 85)
                    front = min(high, max(15, low + 5))
                    up = min(high, max(35, front + 20))
                    down = max(7, low)
                    report["safe_pitch_range"] = [low, high]
                    # Stage increasing travel before the repetitive mixed-axis pattern.
                    for label, yaw, pitch in [("front", 0, front), ("left", 20, front), ("right", -20, front),
                            ("up", 0, up), ("down", 0, down), ("left-up", 25, up),
                            ("right-up", -25, up), ("left-down", 25, down), ("right-down", -25, down),
                            ("front", 0, front), ("left-wide", 60, front), ("front", 0, front),
                            ("right-wide", -60, front), ("front", 0, front), ("up-45", 0, max(front, 45)),
                            ("up-60", 0, min(high, 60)), ("up-45", 0, max(front, 45)), ("front", 0, front)]:
                        await move(label, yaw, pitch, speed=15)
                    await move("physical-limit-clamp", 0, 5, speed=15)
                    assert report["steps"][-1]["target"]["pitch"] >= low
                    pattern = [(25, front), (-25, front), (0, up), (0, down), (25, up), (-25, up),
                               (25, down), (-25, down), (0, front)]
                    for cycle in range(args.cycles):
                        for i, (yaw, pitch) in enumerate(pattern):
                            await move(f"cycle-{cycle + 1}-{i + 1}", yaw, pitch)
                    # Confirm both idle auto-release and next-motion re-engagement.
                    await asyncio.sleep(6)
                    report["after_idle"] = await call("get_head_angles")
                    await move("after-idle-reengage", 15, front + 5)
                    await move("final-front", 0, front)
                    report["passed"] = True
                except BaseException as exc:
                    report["error"] = f"{type(exc).__name__}: {exc}"
                    try:
                        report["emergency_release"] = await call("set_servo_torque",
                            yaw_enabled=False, pitch_enabled=False)
                    except Exception as release_error:
                        report["emergency_release_error"] = str(release_error)
                    raise
                finally:
                    report["finished_at"] = time.time()
                    record()
    print("Head motion acceptance passed", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
