"""Opt-in live verification using fixed audio, the real robot, and an owned test conversation."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import subprocess
import time
import uuid
import wave

import aiohttp
from dotenv import dotenv_values

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gateway"))
from stackchan_mcp.assistant.process import JSONWorker
from stackchan_mcp.tts.audio_utils import resample_pcm16_linear


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True, help="explicitly allow the test route changes")
    parser.add_argument("--acoustic", action="store_true", help="play fixtures through Mac speakers into the real robot microphone")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    config = json.loads((root / "runtime/assistant.json").read_text())
    fixtures = root / "runtime/fixtures"
    report_path = root / "runtime/live-verification.json"
    env = dotenv_values(root / "gateway/.env")
    headers = {"Authorization": "Bearer " + (env.get("STACKCHAN_TOKEN") or env["BEARER_TOKEN"])}
    native = JSONWorker(config["hermes_command"])
    report = {"started_at": time.time(), "steps": [], "human_speech_tested": False,
              "robot_microphone_tested": args.acoustic}
    owned, original = set(), None
    old_volume = old_muted = None

    def applescript(*lines):
        command = ["osascript"]
        for line in lines:
            command.extend(["-e", line])
        return subprocess.check_output(command, text=True).strip()

    def record(name, **details):
        report["steps"].append({"name": name, **details})
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        report_path.chmod(0o600)
        print(name, json.dumps(details, ensure_ascii=False), flush=True)

    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as http:
        async def status():
            async with http.get("http://127.0.0.1:8771/status") as response:
                response.raise_for_status()
                return await response.json()

        async def post(path, **kwargs):
            async with http.post("http://127.0.0.1:8771" + path, **kwargs) as response:
                response.raise_for_status()
                return await response.json()

        async def wait(predicate, description, timeout=150):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                current = await status()
                if predicate(current):
                    return current
                if current["error"] and current["state"] not in {"offline", "disconnected"}:
                    raise RuntimeError(description + ": " + current["error"])
                await asyncio.sleep(.5)
            raise TimeoutError(description)

        async def audio(name):
            if args.acoustic:
                generation_before = (await status()).get("last_audio", {}).get("generation", -1)
                await post("/listen", json={"diagnostic": True})
                await wait(lambda s: s["state"] == "listening", "robot recording start", timeout=10)
                await asyncio.sleep(.7)
                record("mac_fixture_playback", fixture=name,
                    volume=applescript("output volume of (get volume settings)"),
                    muted=applescript("output muted of (get volume settings)"))
                process = await asyncio.create_subprocess_exec("afplay", str(fixtures / (name + ".wav")))
                try:
                    async with asyncio.timeout(15):
                        assert await process.wait() == 0, "Mac fixture playback failed"
                finally:
                    if process.returncode is None:
                        process.terminate()
                        await process.wait()
                captured = await wait(lambda s: s.get("last_audio", {}).get("generation", -1) > generation_before,
                                      "microphone utterance boundary", timeout=20)
                record("microphone_input", fixture=name, audio=captured["last_audio"])
                assert captured["last_audio"]["speech_accepted"], "Microphone utterance was rejected by VAD"
                return
            with wave.open(str(fixtures / (name + ".wav"))) as stream:
                assert stream.getnchannels() == 1 and stream.getsampwidth() == 2
                pcm = resample_pcm16_linear(stream.readframes(stream.getnframes()), stream.getframerate(), 16000)
            return await post("/audio", data=pcm, headers={"Content-Type": "audio/pcm", "X-Sample-Rate": "16000"})

        async def own_route():
            current = await status()
            if current["session"]["stored_session_id"] not in owned:
                raise RuntimeError("Route changed concurrently; stop testing without touching the new route")
            return current

        async def task(text):
            await own_route()
            await post("/text", json={"text": text})
            state = await wait(lambda s: s["last_input"] == text and bool(s.get("active_task")), "task admission")
            return state["active_task"]

        try:
            for attempt in range(120):
                try:
                    current = await status()
                    break
                except aiohttp.ClientError:
                    if attempt == 119:
                        raise
                    await asyncio.sleep(1)
            current = await wait(lambda s: s["device_connected"] and any(d["initialized"] for d in s["devices"]),
                                 "real robot reconnect and initialization")
            original = await native.call("status")
            report["original_session_id"] = original["stored_session_id"]
            assert not original["running"] and not original["pending"], "Do not test on a busy user conversation"
            assert any(row.get("title") == "StackBridge验收-自动跟随原型" for row in original["sessions"])
            if args.acoustic:
                old_volume = int(applescript("output volume of (get volume settings)"))
                old_muted = applescript("output muted of (get volume settings)") == "true"
                applescript("set volume output volume 65", "set volume without output muted")
            record("ready", device_connected=True, source="Mac speakers to real robot microphone"
                   if args.acoustic else "fixed recording uploads; no ambient microphone recording")
            if args.acoustic:
                # The device powers down the idle ADC after 15 seconds.
                # Exercise the first touch after that interval, too.
                await asyncio.sleep(16)
                record("microphone_cold_start", idle_seconds=16)
                current = await status()
                assert current["session"]["stored_session_id"] == original["stored_session_id"], \
                    "User route changed during the idle test"

            await post("/audio", data=b"\x00" * 64000,
                       headers={"Content-Type": "audio/pcm", "X-Sample-Rate": "16000"})
            silence = await wait(lambda s: s.get("last_audio", {}).get("bytes") == 64000 and s["state"] == "idle",
                                 "silence gate")
            assert not silence["last_audio"]["speech_accepted"]
            assert silence["last_input"] == current["last_input"]
            record("silence_blocked", no_asr_or_agent_submission=True)

            await audio("new")
            created = await wait(lambda s: s["session"]["stored_session_id"] != original["stored_session_id"],
                                  "voice new route")
            owned.add(created["session"]["stored_session_id"])
            report["created_session_id"] = created["session"]["stored_session_id"]
            created = await wait(lambda s: s["state"] == "idle", "new acknowledgement playback")
            assert created["last_input"].startswith(("新开", "新建"))
            assert (await native.call("status"))["stored_session_id"] == created["session"]["stored_session_id"]
            record("voice_new", recognized=created["last_input"], telegram_route_matches=True,
                   speaker=created["speaker"], timings=created["timings"])

            query = "请通过机器人硬件工具查询它当前是否连接，不要移动它。只用一句中文报告结果。"
            receipt = await task(query)
            response = await wait(lambda s: s["last_input"] == query and not s.get("active_task")
                                   and bool(s["last_reply"]) and s["state"] == "idle", "Hermes hardware query", timeout=240)
            final = await native.call("receipt", session_id=receipt["ref"]["session_id"],
                                      admission_id=receipt["admission_id"])
            assert final.get("outcome") == "completed"
            messages = (final.get("result") or {}).get("messages") or []
            tool_calls = [call for message in messages for call in (message.get("tool_calls") or [])]
            used_control = "stackchan_mcp.assistant.control" in json.dumps(tool_calls, ensure_ascii=False)
            assert used_control, "Hermes did not actually invoke the robot tool entry point"
            record("hermes_tools_and_spoken_result", completed=True, hardware_entry_invoked=used_control,
                   spoken_reply=response["last_reply"], timings=response["timings"])

            marker = "StackBridge-cancel-" + uuid.uuid4().hex[:8]
            progress_before = (await status()).get("progress_notices", 0)
            wait_seconds = max(45, config.get("progress_interval_seconds", 30) + 15)
            program = f"import time; print('{marker}', flush=True); time.sleep({wait_seconds}); print('test finished', flush=True)"
            command = "python3 -u -c " + __import__("shlex").quote(program)
            prompt = "请帮我验证本机取消功能：只执行一次这个终端命令，等待它结束后再回复完成，不要改成后台执行：\n" + command
            receipt = await task(prompt)
            # Exact command identity belongs to this admission; never kill a process by a broad name.
            import psutil
            child = None
            for _ in range(120):
                await own_route()
                for process in psutil.process_iter(["pid", "cmdline", "create_time"]):
                    argv = process.info["cmdline"] or []
                    if program in argv:
                        child = {"pid": process.pid, "created": process.info["create_time"]}
                        break
                if child:
                    break
                await asyncio.sleep(.5)
            assert child is not None, "The controlled terminal process did not start"
            progress = await wait(lambda s: s.get("progress_notices", 0) > progress_before
                                  and s.get("active_task") is not None, "long task progress feedback", timeout=90)
            record("long_task_progress", notices=progress["progress_notices"] - progress_before,
                   task_still_active=True)
            started = time.monotonic()
            await audio("cancel")
            cancelled = await wait(lambda s: "取消" in s["last_input"] and not s.get("active_task")
                                    and s["state"] == "idle", "voice cancellation")
            result = await native.call("receipt", session_id=receipt["ref"]["session_id"],
                                       admission_id=receipt["admission_id"])
            assert result.get("outcome") == "interrupted", result.get("outcome")
            still_running = False
            try:
                process = psutil.Process(child["pid"])
                still_running = process.create_time() == child["created"] and process.status() != psutil.STATUS_ZOMBIE
            except psutil.NoSuchProcess:
                pass
            assert not still_running, "Cancelled child still running"
            record("voice_cancel", recognized=cancelled["last_input"], task_outcome="interrupted",
                   child_stopped=True, elapsed_including_asr_and_ack_s=time.monotonic()-started)

            await audio("switch")
            switched = await wait(lambda s: s["session"].get("title") == "StackBridge验收-自动跟随原型",
                                    "voice switch route")
            owned.add(switched["session"]["stored_session_id"])
            switched = await wait(lambda s: s["state"] == "idle", "switch acknowledgement")
            assert (await native.call("status"))["stored_session_id"] == switched["session"]["stored_session_id"]
            record("voice_switch", recognized=switched["last_input"], telegram_route_matches=True)
            report["passed"] = True
        except Exception as exc:
            report["passed"], report["error"] = False, f"{type(exc).__name__}: {exc}"
            record("failed", error=report["error"])
            raise
        finally:
            try:
                if original and owned:
                    now = await native.call("status")
                    settle_deadline = time.monotonic() + 60
                    while (now["stored_session_id"] in owned and (now["running"] or now["pending"])
                           and time.monotonic() < settle_deadline):
                        # A failed acoustic assertion must not strand the
                        # finite owned wait task or forcibly replace work.
                        await asyncio.sleep(.5)
                        now = await native.call("status")
                    if now["stored_session_id"] in owned and not now["running"] and not now["pending"]:
                        await native.call("change", expected_session_id=now["stored_session_id"],
                            action={"operation": "switch", "target_session_id": original["stored_session_id"]})
                        restored = await wait(lambda s: s["session"]["stored_session_id"] == original["stored_session_id"],
                                              "restore original route")
                        record("restored", title=restored["session"].get("title"))
                    else:
                        record("restore_deferred", reason="route changed or work is still running")
            finally:
                try:
                    if old_volume is not None:
                        applescript(f"set volume output volume {old_volume}",
                            "set volume with output muted" if old_muted else "set volume without output muted")
                        record("mac_audio_restored", volume=old_volume, muted=old_muted)
                finally:
                    await native.close()
                    report["finished_at"] = time.time()
                    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
