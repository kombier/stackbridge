"""Opt-in Mac-speaker -> robot microphone -> wake/ASR/TTS acceptance.

Temporarily enables Mac speaker output and restores its previous volume/mute.
Uses a dedicated native Hermes session and restores the original idle route.
"""
import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import time

import aiohttp
from dotenv import dotenv_values

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from stackchan_mcp.assistant.process import JSONWorker


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True)
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 11))
    parser.add_argument("--activation", choices=("wake", "control"), default="wake")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "runtime/assistant.json").read_text())
    fixtures = root / "runtime/product-fixtures"
    for name in ("wake", "near-miss", "mode", "quiet"):
        if not (fixtures / (name + ".wav")).is_file():
            raise ValueError("Missing synthetic acoustic fixture: " + name)
    env = dotenv_values(root / "gateway/.env")
    token = env.get("STACKCHAN_TOKEN") or env["BEARER_TOKEN"]
    native = JSONWorker(config["hermes_command"])
    report_path = root / "runtime/acoustic-verification.json"
    report = {"started_at": time.time(), "source": "Mac speakers to robot microphone", "steps": [], "passed": False}
    original = owned = None
    old_volume = old_muted = None

    def record(name, **details):
        report["steps"].append({"name": name, **details})
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        report_path.chmod(0o600)
        print(name, json.dumps(details, ensure_ascii=False), flush=True)

    def applescript(*lines):
        command = ["osascript"]
        for line in lines:
            command.extend(["-e", line])
        return subprocess.check_output(command, text=True).strip()

    async def play(name):
        process = await asyncio.create_subprocess_exec("afplay", str(fixtures / (name + ".wav")))
        try:
            async with asyncio.timeout(15):
                if await process.wait() != 0:
                    raise RuntimeError("Mac audio playback failed")
        finally:
            if process.returncode is None:
                process.terminate()
                await process.wait()

    async with aiohttp.ClientSession(headers={"Authorization": "Bearer " + token},
                                     timeout=aiohttp.ClientTimeout(total=5)) as http:
        async def status():
            async with http.get("http://127.0.0.1:8771/status") as response:
                response.raise_for_status()
                return await response.json()

        async def wait(predicate, label, timeout=30):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                s = await status()
                if s.get("error"):
                    raise RuntimeError(s["error"])
                if predicate(s):
                    return s
                await asyncio.sleep(.1)
            raise TimeoutError(label)

        try:
            initial = await status()
            assert initial["state"] == "idle" and initial["device_connected"], "Robot must be connected and idle"
            original = await native.call("status")
            assert not original["running"] and not original["pending"], "User route must be idle"
            await native.call("change", expected_session_id=original["stored_session_id"],
                action={"operation": "new", "title": "StackBridge声学验收-" + str(int(time.time()))})
            owned = (await native.call("status"))["stored_session_id"]
            await wait(lambda s: s["session"]["stored_session_id"] == owned, "gateway follows test route")
            old_volume = int(applescript("output volume of (get volume settings)"))
            old_muted = applescript("output muted of (get volume settings)") == "true"
            applescript("set volume output volume 65", "set volume without output muted")

            before = await status()
            # The device's own popup cue and room noise must not become a
            # command after manual activation, including at quiet-speech VAD.
            generation_before = before.get("last_audio", {}).get("generation", -1)
            async with http.post("http://127.0.0.1:8771/listen", json={}) as response:
                response.raise_for_status()
            silent = await wait(lambda s: s.get("last_audio", {}).get("generation", -1) > generation_before
                and s["state"] == "idle", "microphone silence ends without submission", timeout=15)
            assert not silent["last_audio"]["speech_accepted"], "Popup cue or room noise passed the speech gate"
            assert silent["last_input"] == before["last_input"] and silent["timings"] == before["timings"], \
                "Silence reached ASR or command handling"
            assert not silent["active_task"], "Silence submitted an execution task"
            record("microphone_silence_blocked", audio=silent["last_audio"], no_asr_or_agent_submission=True)

            before = await status()
            wake_before = before.get("last_wake", {}).get("at", 0)
            if args.activation == "wake":
                await play("near-miss")
                await asyncio.sleep(1)
                after = await status()
                assert after.get("last_wake", {}).get("at", 0) == wake_before and after["state"] == "idle", \
                    "A partial wake phrase incorrectly activated recording"
                record("near_miss_rejected", fixture="白老板，今天的天气不错")

            for i in range(args.rounds):
                before = await status()
                assert before["session"]["stored_session_id"] == owned, "Route changed outside the test"
                wake_before = before.get("last_wake", {}).get("at", 0)
                generation_before = before.get("last_audio", {}).get("generation", -1)
                started = time.monotonic()
                if args.activation == "wake":
                    playback = asyncio.create_task(play("wake"))
                    try:
                        listening = await wait(lambda s: s.get("last_wake", {}).get("at", 0) > wake_before
                            and s["state"] == "listening", "actual custom wake and recording", timeout=8)
                        wake_elapsed = time.monotonic() - started
                    finally:
                        await playback
                else:
                    async with http.post("http://127.0.0.1:8771/listen", json={}) as response:
                        response.raise_for_status()
                    listening = await wait(lambda s: s["state"] == "listening", "manual recording activation")
                    wake_elapsed = time.monotonic() - started
                await asyncio.sleep(.7)
                await play("mode")
                completed = await wait(lambda s: s.get("last_audio", {}).get("generation", -1) > generation_before
                    and "简洁" in s["last_input"] and s["state"] == "idle", "microphone ASR and acknowledgement")
                assert completed["last_audio"]["source"] == "robot" and completed["last_audio"]["speech_accepted"]
                record("round-" + str(i + 1), activation=args.activation,
                    wake=listening["last_wake"] if args.activation == "wake" else None, wake_elapsed_s=wake_elapsed,
                    recognized=completed["last_input"], microphone_bytes=completed["last_audio"]["bytes"],
                    microphone_metrics={k: completed["last_audio"].get(k) for k in ("peak", "max_vad", "speech_ms")},
                    timings=completed["timings"], finished_idle=True)
                await asyncio.sleep(1)
            # Use a harmless owned text task to produce a long spoken reply,
            # then invoke the same StartListening API used by manual controls.
            text = ("这是一段用于验证语音播报打断功能的测试文字，机器人正在用普通话连续说话，"
                    "这段测试只检查声音能否及时停止，不执行文件操作，也不修改系统设置，"
                    "接下来仍然继续朗读同一段测试说明，以便自动程序有足够时间触发打断，"
                    "完成测试后恢复原来的会话和电脑扬声器状态。")
            async with http.post("http://127.0.0.1:8771/text", json={"text":
                    "请逐字回复引号里的测试文字，不要删减、解释或调用工具：\n「" + text + "」"}) as response:
                response.raise_for_status()
            await wait(lambda s: s["state"] == "speaking" and len(s.get("last_reply", "")) >= 80,
                       "owned long acknowledgement for interruption", timeout=90)
            await asyncio.sleep(1)
            async with http.post("http://127.0.0.1:8771/listen", json={}) as response:
                response.raise_for_status()
            listening = await wait(lambda s: s["state"] == "listening", "StartListening interrupts playback")
            assert not listening["playback_active"], "Old speech is still being sent"
            # Speak after the 487 ms popup cue and microphone warm-up,
            # matching the documented user interaction.
            await asyncio.sleep(.7)
            await play("quiet")
            quiet = await wait(lambda s: "别说" in s["last_input"] and s["state"] == "idle",
                               "microphone stop-speaking command")
            assert not quiet["playback_active"]
            record("spoken_playback_interrupt", recognized=quiet["last_input"], old_playback_stopped=True,
                   source="StartListening API plus acoustic microphone command")
            report["passed"] = True
        except BaseException as exc:
            record("failed", error=f"{type(exc).__name__}: {exc}", last_audio=(await status()).get("last_audio"))
            raise
        finally:
            if old_volume is not None:
                applescript(f"set volume output volume {old_volume}",
                    "set volume with output muted" if old_muted else "set volume without output muted")
                record("mac_audio_restored", volume=old_volume, muted=old_muted)
            try:
                if owned:
                    now = await native.call("status")
                    if now["stored_session_id"] == owned and not now["running"] and not now["pending"]:
                        await native.call("change", expected_session_id=owned,
                            action={"operation": "switch", "target_session_id": original["stored_session_id"]})
                        await wait(lambda s: s["session"]["stored_session_id"] == original["stored_session_id"],
                                   "restore original route")
                        record("original_route_restored")
                    else:
                        record("restore_deferred", reason="route changed or test work is still settling")
            finally:
                await native.close()
                report["finished_at"] = time.time()
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
                report_path.chmod(0o600)


if __name__ == "__main__":
    asyncio.run(main())
