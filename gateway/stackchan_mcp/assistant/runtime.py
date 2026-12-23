"""Device audio -> VAD -> ASR -> shared Hermes route -> streamed local TTS."""
from __future__ import annotations

import asyncio
import base64
import struct
import wave
import contextlib
import json
import logging
from pathlib import Path
import re
import shlex
import time
import uuid

from ..stt.audio_utils import StreamingOpusDecoder
from ..tts.orchestrator import send_pcm_stream
from .intents import voice_action
from .journal import AudioCapture, EventJournal, trace_id
from .process import JSONWorker, WorkerError
from .vad import Endpoint, SileroVAD

logger = logging.getLogger(__name__)


def spoken_text(text, limit):
    text = re.sub(r"```.*?```", "代码已放在会话里。", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "链接见会话", text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s+|[-*]\s+)", "", text)
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"\n{2,}", "。", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit("。", 1)[0] + "。完整内容已保留在当前会话里。"
    return text


class VoiceAssistant:
    def __init__(self, gateway, config, *, native=None, speech=None, vad=None):
        self.gateway, self.config = gateway, config
        self.native = native or JSONWorker(config.hermes_command)
        self.speech = speech or JSONWorker(config.speech_command)
        self.vad = vad or SileroVAD(config.vad_model)
        self.current = None
        self.capture = None
        self.diagnostic_capture_next = False
        self.generation = 0
        self.last_input = self.last_reply = self.error = ""
        self.state = "starting"
        self.timings = {}
        self.last_audio = {}
        self.last_tts = {}
        self.last_telegram_echo = {}
        self.last_wake = {}
        self.last_progress_at = time.monotonic()
        self.progress_notices = 0
        self.active = None
        self.result_task = self.playback = self.monitor = None
        self.tasks = set()
        self.input_lock = asyncio.Lock()
        self.can_speak = asyncio.Event()
        self.can_speak.set()
        self.speech_sequence = 0
        self.listed_sessions = []
        self.closed = False
        self.notified_prompt = None
        self.state_path = Path(config.state_path)
        self.journal = EventJournal(self.state_path.parent / "assistant-events.jsonl")
        self.saved_route = None
        if self.state_path.exists():
            saved = json.loads(self.state_path.read_text())
            self.active = saved.get("active_task")
            self.last_reply = saved.get("last_reply", "")
            self.saved_route = (saved.get("session") or {}).get("stored_session_id")
            if saved.get("speaker") in config.voices.values():
                config.speaker = saved["speaker"]
            if saved.get("mode") in config.modes:
                config.mode = saved["mode"]

    def _spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)

        def done(completed):
            self.tasks.discard(completed)
            if not completed.cancelled() and completed.exception():
                self._event("task.error", error=repr(completed.exception()))
                logger.error("Voice assistant task failed", exc_info=completed.exception())
        task.add_done_callback(done)
        return task

    def status(self):
        return {"state": self.state, "device_connected": bool(self.gateway.esp32.connection_for(self.config.device_id)),
                "session": self.current, "speaker": self.config.speaker, "mode": self.config.mode,
                "last_input": self.last_input, "last_reply": self.last_reply,
                "active_task": self.active,
                "error": self.error, "timings": self.timings, "last_audio": self.last_audio,
                "last_tts": self.last_tts,
                "last_telegram_echo": self.last_telegram_echo,
                "last_wake": self.last_wake, "progress_notices": self.progress_notices,
                "playback_active": bool(self.playback and not self.playback.done())}

    def _event(self, name, **fields):
        self.journal.write(name, trace_id=fields.pop("trace_id", None) or trace_id.get()
            or (self.active or {}).get("trace_id"), device_id=self.config.device_id,
            route=(self.current or {}).get("stored_session_id"), **fields)

    def _audio_capture(self, name, sample_rate):
        if not self.config.debug_capture:
            return None
        directory = self.state_path.parent / "debug" / (trace_id.get() or uuid.uuid4().hex)
        return AudioCapture(directory, name, sample_rate)

    async def accept_pcm(self, pcm):
        """Computer audio uses the same VAD and ASR/action path as the microphone."""
        if self.capture is not None:
            raise ValueError("Robot microphone is already recording")
        if not pcm or len(pcm) % 2 or len(pcm) > self.config.max_record_seconds * 32000:
            raise ValueError("Expected bounded 16 kHz mono signed PCM16 little-endian audio")
        self.generation += 1
        trace_id.set(uuid.uuid4().hex)
        self._event("audio.upload", generation=self.generation, bytes=len(pcm))
        self.speech_sequence += 1
        await self.stop_playback()
        self.can_speak.clear()
        self.vad.reset()
        endpoint = Endpoint(silence_ms=self.config.silence_ms, max_seconds=self.config.max_record_seconds)
        for probability in self.vad.probabilities(pcm):
            endpoint.feed(probability)
        self.last_audio = {"source": "computer", "bytes": len(pcm), "speech_accepted": endpoint.accepted}
        await self._recognize({"session_id": "computer-input", "generation": self.generation,
            "trace_id": trace_id.get(), "diagnostic": self.config.debug_capture,
            "route": self.current["stored_session_id"] if self.current else None,
            "pcm": pcm, "endpoint": endpoint, "started": time.monotonic()})

    def _state(self, state, error=""):
        if self.state != state or self.error != error:
            self._event("state", previous=self.state, state=state, error=error)
        self.state, self.error = state, error
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.status(), ensure_ascii=False, indent=2))
        temporary.chmod(0o600)
        temporary.replace(self.state_path)

    async def start(self):
        await self.native.call("status")
        health = await self.speech.call("health")
        self._event("service.started", speech=health, mode=self.config.mode, speaker=self.config.speaker,
                    debug_capture=self.config.debug_capture)
        await self.refresh()
        if self.saved_route != self.current["stored_session_id"]:
            self.last_reply = ""
        if self.active and self.active["ref"]["session_id"] == self.current["session_id"]:
            trace_id.set(self.active.get("trace_id"))
            self._event("hermes.recover", admission_id=self.active["admission_id"])
            self.result_task = self._spawn(self._await_result(self.active))
            self._state("thinking")
        else:
            self.active = None
            self._state("idle")
        trace_id.set(None)
        self.monitor = self._spawn(self._monitor())

    async def refresh(self):
        latest = await self.native.call("status")
        previous_route = (self.current or {}).get("stored_session_id")
        changed = self.current and latest["stored_session_id"] != self.current["stored_session_id"]
        self.current = latest
        if changed:
            self._event("route.changed", previous_route=previous_route, title=latest.get("title"))
            self.last_reply = ""
            self.speech_sequence += 1
            await self.stop_playback()
            if self.active and self.active["ref"]["session_id"] != latest["session_id"]:
                if self.result_task:
                    self.result_task.cancel()
                self.active = None  # Old task belongs to Hermes, not the follow client.
            if not self.active and not self.capture:
                self._state("idle")
        return latest

    async def _monitor(self):
        while not self.closed:
            try:
                await self.refresh()
                prompts = self.current.get("prompts") or []
                if self.active and prompts:
                    key = (self.current["session_id"], prompts[0]["prompt_id"])
                    self._state("waiting")
                    if key != self.notified_prompt:
                        self.notified_prompt = key
                        self._spawn(self.say("任务需要你确认或补充信息，请在 Telegram 处理。"))
                elif self.active and self.state == "waiting":
                    self._state("thinking")
                interval = self.config.progress_interval_seconds
                if (self.active and self.state == "thinking" and interval and not self.capture
                        and time.monotonic() - self.last_progress_at >= interval):
                    self.last_progress_at = time.monotonic()
                    self.progress_notices += 1
                    self._spawn(self.say("还在处理中，完成后告诉你。"))
                if self.state in {"offline", "disconnected"}:
                    connection = self.gateway.esp32.connection_for(self.config.device_id)
                    if connection is not None and getattr(connection, "initialized", False):
                        self._state("thinking" if self.active else "idle")
            except (WorkerError, OSError, TimeoutError) as exc:
                self._state("offline", str(exc))
            await asyncio.sleep(2)

    async def _face(self, face):
        try:
            await self.gateway.esp32.call_tool("self.display.set_avatar", {"face": face}, device_id=self.config.device_id)
        except (ConnectionError, RuntimeError):
            logger.debug("Avatar unavailable")

    def on_event(self, kind, session_id, device_id, data=None):
        """Called from the WS reader: never wait for a device RPC on that same reader."""
        if device_id != self.config.device_id or self.closed:
            return
        live_connection = self.gateway.esp32.connection_for(device_id)
        if live_connection is not None and live_connection.session_id != session_id:
            return  # A replaced socket must not interrupt its replacement's recording/playback.
        if kind == "detect":
            self.last_wake = {"text": (data or {}).get("text", ""), "at": time.time()}
        elif kind == "start":
            trace_id.set(uuid.uuid4().hex)
            connection = self.gateway.esp32.connection_for(device_id)
            if connection is None or connection.protocol_version != 1:
                self._state("error", "语音助手需要协议版本一的设备连接")
                if connection is not None:
                    self._spawn(connection.send_listen_state("stop"))
                return
            self._discard_capture()
            self.generation += 1
            self.speech_sequence += 1
            self.can_speak.clear()
            self._spawn(self.stop_playback())
            self.vad.reset()
            self.capture = {"session_id": session_id, "generation": self.generation,
                "trace_id": trace_id.get(),
                "archive": self._audio_capture("microphone", 16000),
                "route": self.current["stored_session_id"] if self.current else None,
                "peak": 0, "max_vad": 0.0,
                "diagnostic": self.config.debug_capture or self.diagnostic_capture_next,
                "pcm": bytearray(), "decoder": StreamingOpusDecoder(),
                "endpoint": Endpoint(silence_ms=self.config.silence_ms, max_seconds=self.config.max_record_seconds),
                "started": time.monotonic()}
            self.capture["timer"] = asyncio.get_running_loop().call_later(
                self.config.max_record_seconds + 1, self.finish_capture)
            self.diagnostic_capture_next = False
            self._event("recording.started", generation=self.generation, diagnostic=self.capture["diagnostic"],
                audio_path=str(self.capture["archive"].path) if self.capture["archive"] else None)
            self._state("listening")
            self._spawn(self._face("happy"))
        elif kind == "stop":
            if self.capture and self.capture["session_id"] == session_id:
                self.finish_capture()
        elif kind == "abort":
            self._event("playback.abort_requested")
            self.speech_sequence += 1
            self._spawn(self.stop_playback())
        elif kind == "disconnect":
            self._event("device.disconnected", websocket_session=session_id)
            self.diagnostic_capture_next = False
            if self.capture and self.capture["session_id"] == session_id:
                self._discard_capture()
                self.can_speak.set()
            self.speech_sequence += 1
            self._spawn(self.stop_playback())
            self._state("disconnected")

    def on_audio(self, frame, session_id, device_id):
        capture = self.capture
        if not capture or device_id != self.config.device_id or capture["session_id"] != session_id:
            return
        try:
            if capture.get("archive"):
                capture["archive"].packet(frame)
            pcm = capture["decoder"].decode_frame(frame)
            if capture.get("archive"):
                capture["archive"].pcm(pcm)
            capture["pcm"].extend(pcm)
            capture["peak"] = max(capture["peak"], max(
                (abs(sample[0]) for sample in struct.iter_unpack("<h", pcm)), default=0))
            probabilities = self.vad.probabilities(pcm)
            capture["max_vad"] = max(capture["max_vad"], max(probabilities, default=0.0))
            if any(capture["endpoint"].feed(p) for p in probabilities):
                self.finish_capture()
        except Exception as exc:
            logger.warning("Microphone audio decode failed: %s", exc)
            self._event("recording.error", error=str(exc))
            self._discard_capture()
            self.can_speak.set()
            self._state("error", "麦克风音频解码失败")
            connection = self.gateway.esp32.connection_for(device_id)
            if connection and connection.session_id == session_id:
                self._spawn(connection.send_listen_state("stop"))

    def _discard_capture(self):
        if self.capture:
            self.capture["timer"].cancel()
            if self.capture.get("archive"):
                self.capture["archive"].close()
            self.capture = None

    def finish_capture(self):
        capture = self.capture
        if capture is None:
            return
        self._discard_capture()
        self._spawn(self._recognize(capture))

    async def _recognize(self, capture):
        trace_id.set(capture.get("trace_id") or trace_id.get() or uuid.uuid4().hex)
        self.last_audio = {"source": "computer" if capture["session_id"] == "computer-input" else "robot",
            "bytes": len(capture["pcm"]), "speech_accepted": capture["endpoint"].accepted,
            "peak": capture.get("peak"), "max_vad": capture.get("max_vad"),
            "speech_ms": capture["endpoint"].speech_ms,
            "generation": capture["generation"]}
        self._event("recording.finished", **self.last_audio)
        if capture.get("diagnostic"):
            if capture.get("archive"):
                path = capture["archive"].path
            else:
                directory = self.state_path.parent / "debug" / trace_id.get()
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                path = directory / ("uploaded.wav" if self.config.debug_capture else uuid.uuid4().hex + ".wav")
                with wave.open(str(path), "wb") as output:
                    output.setnchannels(1)
                    output.setsampwidth(2)
                    output.setframerate(16000)
                    output.writeframes(capture["pcm"])
                path.chmod(0o600)
            self.last_audio["diagnostic_audio"] = str(path)
            self._event("recording.saved", path=str(path), trace_id=capture.get("trace_id"))
        try:
            connection = self.gateway.esp32.connection_for(self.config.device_id)
            if connection and connection.session_id == capture["session_id"]:
                await connection.send_listen_state("stop")
            if not capture["endpoint"].accepted:
                return  # Silence/noise never reaches ASR or Hermes.
            self._state("recognizing")
            self._event("asr.started", generation=capture["generation"])
            self._spawn(self._face("thinking"))
            started = time.monotonic()
            result = await self.speech.call("asr", pcm=base64.b64encode(capture["pcm"]).decode())
            self.timings["asr_s"] = time.monotonic() - started
            self._event("asr.finished", text=(result or {}).get("text", ""), elapsed_seconds=self.timings["asr_s"],
                        generation=capture["generation"])
            if capture["generation"] != self.generation or self.capture is not None:
                self._event("asr.discarded", reason="recording_superseded")
                return
            text = (result or {}).get("text", "").strip()
            if not text:
                return
            current = await self.refresh()
            if capture["route"] and current["stored_session_id"] != capture["route"]:
                self._event("asr.discarded", reason="route_changed", recording_route=capture["route"])
                self.can_speak.set()
                await self.say("会话刚刚切换了，请再说一次。")
                return
            self.can_speak.set()
            await self.handle_text(text)
        except (WorkerError, OSError, TimeoutError) as exc:
            self._event("asr.error", error=str(exc))
            self._state("error", str(exc))
            self.can_speak.set()
            await self.say("语音处理暂时失败了，请再试一次。")
        finally:
            if capture["generation"] == self.generation:
                self.can_speak.set()
                if not self.active and not self.capture:
                    self._state("idle")
                    self._spawn(self._face("idle"))

    async def handle_text(self, text):
        if trace_id.get() is None:
            trace_id.set(uuid.uuid4().hex)
        self._event("input", text=text)
        if text.strip().rstrip("。！？.!?") in {"别说了", "停止播报", "安静", "停一下"}:
            self.last_input = text
            self.speech_sequence += 1
            await self.stop_playback()
            self._state("idle")
            self._spawn(self._record_quiet(text, self.current))
            return {"action": {"operation": "quiet"}}
        async with self.input_lock:
            self.last_input = text
            current = None
            try:
                current = await self.refresh()
                await self._echo_input(text, current)
                choices = self.listed_sessions or current["sessions"]
                action = voice_action(text, choices)
                operation = action["operation"]
                self._event("intent", action=action)
                if operation in {"new", "switch"}:
                    if operation == "new" and action.get("title") and any(
                            row.get("title") == action["title"] for row in current["sessions"]):
                        raise ValueError("已经有这个名字的会话，请换个名字，或者说切换到这个会话。")
                    await self.native.call("change", expected_session_id=current["stored_session_id"], action=action)
                    current = await self.refresh()
                    self.listed_sessions = []
                    await self._control_reply(text, ("已经新建会话，" if operation == "new" else "已经切换到，")
                                   + (current.get("title") or "未命名会话") + "。", current)
                elif operation == "list":
                    self.listed_sessions = [s for s in current["sessions"] if s.get("title")
                        and not s["title"].startswith("StackBridge声学验收-")][:8]
                    listing = "。".join(f"第{i}个，{row['title']}" for i, row in enumerate(self.listed_sessions, 1))
                    await self._control_reply(text, (listing + "。你可以说切换到第几个会话。")
                                              if listing else "还没有命名的会话。", current)
                elif operation == "cancel":
                    reply = await self.cancel_task()
                    await self._control_reply(text, reply, current)
                elif operation == "quiet":
                    self.speech_sequence += 1
                    await self.stop_playback()
                    self._state("idle")
                    await self._control_reply(text, "已停止播报。", current, speak=False)
                elif operation == "repeat":
                    await self._control_reply(text, self.last_reply or "还没有可以重新播报的结果。", current)
                elif operation == "mode":
                    self.config.mode = action["name"]
                    self._state("idle")
                    await self._control_reply(text, "已切换到" + action["name"] + "模式。", current)
                elif operation == "voice":
                    speaker = self.config.voices.get(action["name"])
                    if speaker is None:
                        raise ValueError("没有这个音色，可用音色是，" + "，".join(self.config.voices))
                    self.config.speaker = speaker
                    self._state("idle")
                    await self._control_reply(text, "好的，接下来使用这个声音。", current)
                elif operation == "volume":
                    result, error = await self.gateway.esp32.call_tool("self.audio_speaker.set_volume",
                        {"volume": action["volume"]}, device_id=self.config.device_id)
                    if error or (isinstance(result, dict) and result.get("isError")):
                        raise ValueError("设备音量调整失败")
                    await self._control_reply(text, "音量已调整。", current)
                else:
                    await self._submit(text, current)
                if not self.active and not self.capture:
                    self._state("idle")
                return {"action": action, "session_id": self.current["session_id"]}
            except (ValueError, WorkerError, TimeoutError, OSError) as exc:
                self._event("command.error", error=str(exc))
                self._state("error", str(exc))
                message = str(exc) if isinstance(exc, ValueError) else "操作暂时失败，请查看当前会话。"
                if "session_busy" in str(exc):
                    message = "当前会话还有任务，请等它完成，或者说取消当前任务。"
                elif "stale_route" in str(exc) or "session_superseded" in str(exc):
                    message = "会话刚刚发生变化，请重新说一次。"
                elif "title_conflict" in str(exc):
                    message = "这个会话名已经被使用，请换个名字。"
                if isinstance(exc, ValueError) and current:
                    try:
                        await self._control_reply(text, message, current, speak=False)
                    except (WorkerError, OSError, TimeoutError) as record_error:
                        self._event("hermes.control_failed", text=text, response=message, error=str(record_error))
                await self.say(message)
                return {"error": message}

    async def _record_quiet(self, text, current):
        try:
            current = current or await self.refresh()
            await self._echo_input(text, current)
            await self._control_reply(text, "已停止播报。", current, speak=False)
        except (WorkerError, OSError, TimeoutError) as exc:
            self._event("hermes.control_failed", text=text, error=str(exc))

    async def _control_reply(self, text, response, current, *, speak=True):
        receipt = await self.native.call("record", expected_session_id=current["stored_session_id"],
            request_id="stackbridge-control-" + uuid.uuid4().hex, text=text, response=response)
        self._event("hermes.control_recorded", text=text, response=response, receipt=receipt)
        # Busy controls enter the same durable FIFO behind the current task. Do not
        # hold the input lock waiting for that task: cancellation must remain available.
        if not current["running"] and not current["pending"]:
            for _ in range(40):
                result = await self.native.call("receipt", session_id=receipt["ref"]["session_id"],
                                                admission_id=receipt["admission_id"])
                if result["status"] in {"terminal", "unknown"}:
                    self._event("hermes.control_finished", receipt=result)
                    if result.get("outcome") != "completed":
                        raise WorkerError("Control transcript did not settle: " + str(result))
                    break
                await asyncio.sleep(.1)
            else:
                self._event("hermes.control_pending", receipt=receipt)
        if speak:
            await self.say(response)

    async def _echo_input(self, text, current=None):
        if not self.config.telegram_transcript_echo:
            return
        try:
            current = current or await self.refresh()
            result = await self.native.call("echo", expected_session_id=current["stored_session_id"],
                request_id="stackbridge-echo-" + (trace_id.get() or uuid.uuid4().hex), text=text)
            self.last_telegram_echo = {"trace_id": trace_id.get(), "text": text, **result}
            self._event("telegram.transcript", **self.last_telegram_echo)
        except (WorkerError, OSError, TimeoutError) as exc:
            self.last_telegram_echo = {"status": "unknown", "error": str(exc), "text": text}
            self._event("telegram.transcript_failed", **self.last_telegram_echo)
            # Display delivery never retries the agent's instruction or blocks local execution.

    async def _submit(self, text, current):
        if current["running"] or current["pending"]:
            raise ValueError("当前会话还有任务。你可以说取消当前任务，或者等它完成。")
        prompt = "[StackBridge 语音入口]\n" + self.config.modes[self.config.mode] + "\n\n用户说：" + text
        if self.config.tool_command:
            command = shlex.join(self.config.tool_command)
            prompt = ("[StackBridge 机器人助手能力]\n用户明确要求查看或操作机器人时，可用 terminal 执行 "
                + command + " tools 查询机器人工具，再用 " + command
                + " call 工具名 'JSON参数' 调用。使用现有工具参数，不猜测硬件命令。"
                "语音由StackBridge统一处理，不要调用额外的say或listen工具。"
                "机器人当前作为触摸屏语音终端使用，启用表情、声音、麦克风和摄像头；舵机已关闭，不执行头部动作。"
                "不要在语音回复中朗读内部命令、文件路径或接口信息。\n\n" + prompt)
        submitted_at = time.time()
        self._event("hermes.submit", text=text, prompt=prompt, mode=self.config.mode)
        receipt = await self.native.call("submit", expected_session_id=current["stored_session_id"],
            submission_id="stackbridge-" + uuid.uuid4().hex, text=text, api_text=prompt)
        self.active = receipt
        receipt["trace_id"] = trace_id.get()
        receipt["submitted_at"] = submitted_at
        self._event("hermes.accepted", admission_id=receipt["admission_id"], ref=receipt["ref"])
        self.last_progress_at = time.monotonic()
        self._state("thinking")
        self._spawn(self._face("thinking"))
        self.result_task = self._spawn(self._await_result(receipt))
        self._spawn(self.say("好，我来处理。"))

    async def _await_result(self, receipt):
        while self.active is receipt and not self.closed:
            try:
                result = await self.native.call("receipt", session_id=receipt["ref"]["session_id"],
                                                admission_id=receipt["admission_id"])
            except (WorkerError, TimeoutError, OSError) as exc:
                self._event("hermes.poll_error", error=str(exc), admission_id=receipt["admission_id"])
                self._state("offline", str(exc))
                await asyncio.sleep(2)
                continue  # Resume receipt polling only; never resubmit the prompt.
            if result["status"] in {"terminal", "unknown"}:
                try:
                    current = await self.refresh()
                except (WorkerError, TimeoutError, OSError) as exc:
                    self._state("offline", str(exc))
                    await asyncio.sleep(2)
                    continue
                self.active = None
                if current["session_id"] != receipt["ref"]["session_id"]:
                    return
                if result["status"] == "unknown":
                    text = "任务在重启后状态不明，请在 Telegram 确认。"
                elif result.get("outcome") == "interrupted":
                    text = "任务已取消。"
                else:
                    text = (result.get("result") or {}).get("final_response") or "任务已结束，详细结果请查看当前会话。"
                self.last_reply = spoken_text(text, self.config.speech_limit)
                self._event("hermes.finished", admission_id=receipt["admission_id"], outcome=result.get("outcome"),
                    status=result["status"], reply=text, spoken_reply=self.last_reply,
                    elapsed_seconds=time.time() - receipt["submitted_at"] if receipt.get("submitted_at") else None)
                await self.say(self.last_reply)
                self._state("idle")
                await self._face("idle")
                return
            await asyncio.sleep(.5)

    async def cancel_task(self):
        current = await self.refresh()
        self.speech_sequence += 1
        await self.stop_playback()
        if not current["running"]:
            self._event("hermes.cancel_skipped", reason="not_running")
            return "当前没有正在执行的任务。"
        self._event("hermes.cancel_requested", session_id=current["session_id"], generation=current["execution_generation"])
        await self.native.call("interrupt", session_id=current["session_id"],
                               execution_generation=current["execution_generation"])
        interrupted_session = current["session_id"]
        if self.result_task:
            self.result_task.cancel()
        self.active = None
        # Wait for the actual running admission to settle before claiming cancellation.
        for _ in range(40):
            current = await self.refresh()
            if current["session_id"] != interrupted_session:
                return "会话已切换，之前任务的取消结果请在 Telegram 查看。"
            if not current["running"]:
                self._event("hermes.cancelled", session_id=interrupted_session)
                return "任务已取消。"
            await asyncio.sleep(.25)
        return "取消请求已发出，任务还在停止中。"

    async def stop_playback(self):
        task = self.playback
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def say(self, text):
        self.speech_sequence += 1
        sequence = self.speech_sequence
        await self.can_speak.wait()
        if sequence != self.speech_sequence or self.closed:
            return
        await self.stop_playback()
        if sequence != self.speech_sequence or not self.can_speak.is_set() or self.capture:
            return
        if not self.gateway.esp32.connection_for(self.config.device_id):
            return
        text = spoken_text(text, self.config.speech_limit)
        if not text:
            return
        self.playback = self._spawn(self._play(text))
        with contextlib.suppress(asyncio.CancelledError):
            await self.playback

    async def _play(self, text):
        started = time.monotonic()
        if trace_id.get() is None:
            trace_id.set((self.active or {}).get("trace_id") or uuid.uuid4().hex)
        event = {"id": uuid.uuid4().hex, "text": text, "speaker": self.config.speaker,
                 "started_at": time.time(), "audio_seconds": 0.0, "status": "started"}
        self.last_tts = event
        synthesized = self._audio_capture("tts-" + event["id"] + "-synthesized", 24000)
        transmitted = self._audio_capture("tts-" + event["id"] + "-sent", 16000)
        sent_decoder = StreamingOpusDecoder() if transmitted else None
        if synthesized:
            event["synthesized_audio"] = str(synthesized.path)
            event["sent_audio"] = str(transmitted.path)
            event["worker_audio"] = str(synthesized.path.with_name("tts-" + event["id"] + "-generated.wav"))

        def record():
            self._event("tts." + event["status"], **event)

        record()

        async def chunks():
            first = True
            async for frame in self.speech.stream("tts", text=text, speaker=self.config.speaker,
                    instruct=self.config.tts_instruct or None, diagnostic_audio=event.get("worker_audio")):
                if frame["sample_rate"] != 24000:
                    raise WorkerError("Unexpected TTS sample rate")
                if first:
                    self.timings["tts_first_pcm_s"] = time.monotonic() - started
                    event["first_pcm_seconds"] = self.timings["tts_first_pcm_s"]
                    first = False
                pcm = base64.b64decode(frame["pcm"], validate=True)
                if synthesized:
                    synthesized.pcm(pcm)
                event["audio_seconds"] += len(pcm) / 48000
                event["generation_seconds"] = frame.get("generation_seconds")
                yield pcm
        self._state("speaking")
        await self._face("happy")

        def sent_frame(packet):
            transmitted.packet(packet)
            transmitted.pcm(sent_decoder.decode_frame(packet))

        try:
            await send_pcm_stream(self.gateway, chunks(), source_rate=24000,
                source_label="Qwen3-TTS/" + self.config.speaker + "/" + event["id"],
                device_id=self.config.device_id, frame_observer=sent_frame if transmitted else None)
            event["status"] = "completed"
        except asyncio.CancelledError:
            event["status"] = "interrupted"
            raise
        except (WorkerError, OSError, TimeoutError, RuntimeError) as exc:
            event["status"], event["error"] = "failed", str(exc)
            logger.warning("TTS %s failed: %s", event["id"], exc)
        finally:
            if synthesized:
                synthesized.close()
                transmitted.close()
            event["elapsed_seconds"] = time.monotonic() - started
            event["sent_frames"] = transmitted.packet_count if transmitted else None
            record()
        if not self.capture:
            if self.active:
                self._state("waiting" if self.current.get("prompts") else "thinking")
                await self._face("thinking")
            else:
                self._state("idle")
                await self._face("idle")

    async def close(self):
        self.closed = True
        self._discard_capture()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*list(self.tasks), return_exceptions=True)
        await self.speech.close()
        await self.native.close()
        self._state("stopped")
        self.journal.close()
