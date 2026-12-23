"""Voice controls, silence gating, route following and task interruption contracts."""
import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from stackchan_mcp.assistant.config import AssistantConfig
from stackchan_mcp.assistant.intents import voice_action
from stackchan_mcp.assistant.runtime import VoiceAssistant, spoken_text
from stackchan_mcp.assistant.vad import Endpoint


def test_explicit_controls_and_ambiguous_names():
    rows = [{"id": "one", "title": "服务器"}, {"id": "two", "title": "服务器维护"}]
    assert voice_action('新开一个对话，名字叫“语音验收”。', rows) == {"operation": "new", "title": "语音验收"}
    assert voice_action("切换到服务器那个对话。", rows)["target_session_id"] == "one"
    assert voice_action("切换到第二个会话", rows)["target_session_id"] == "two"
    with pytest.raises(ValueError):
        voice_action("切换到服务那个会话", rows)
    assert voice_action("告诉我怎么取消当前任务", rows)["operation"] == "chat"
    assert voice_action("取消当前任务。", rows)["operation"] == "cancel"
    assert voice_action("别说了", rows)["operation"] == "quiet"
    assert voice_action("音色改为Serena", rows)["name"] == "Serena"
    assert voice_action("切换到详细模式", rows)["operation"] == "mode"


def test_short_syllables_survive_unvoiced_gaps_but_single_click_does_not():
    utterance = Endpoint()
    for probability in [.9] * 3 + [.01] * 2 + [.9] * 3:
        utterance.feed(probability)
    assert utterance.accepted
    click = Endpoint()
    for probability in [.9] * 3 + [.01] * 260:
        click.feed(probability)
    assert not click.accepted


def test_explicit_recording_accepts_quiet_speech_without_accepting_background_noise():
    quiet = Endpoint()
    for probability in [.4] * 6 + [.01] * 22:
        quiet.feed(probability)
    assert quiet.accepted
    noise = Endpoint()
    for probability in [.1] * 260:
        noise.feed(probability)
    assert not noise.accepted


def test_silence_gate_and_speech_endpoint():
    silent = Endpoint()
    assert any(silent.feed(.01) for _ in range(260))
    assert not silent.accepted
    speech = Endpoint()
    assert not any(speech.feed(.9) for _ in range(10))
    assert speech.accepted
    assert not any(speech.feed(.01) for _ in range(21))
    assert speech.feed(.01)


def test_speech_output_keeps_details_in_transcript():
    value = spoken_text("# 结果\n**完成了**。[报告](https://example.org/report)\n```python\nprint(1)\n```", 600)
    assert "完成了" in value and "报告" in value
    assert "https" not in value and "print(1)" not in value


class Native:
    def __init__(self):
        self.state = {"session_id": "old", "stored_session_id": "old", "title": "旧会话",
            "running": False, "pending": [], "execution_generation": 2,
            "sessions": [{"id": "old", "title": "旧会话"}, {"id": "other", "title": "另一个"}]}
        self.calls = []
        self.settled = asyncio.Event()

    async def call(self, method, **params):
        self.calls.append((method, params))
        if method == "status":
            return copy.deepcopy(self.state)
        if method == "change":
            assert params["expected_session_id"] == self.state["stored_session_id"]
            target = params["action"].get("target_session_id", "new")
            self.state.update(session_id=target, stored_session_id=target, title="新会话")
            return {"session_id": target}
        if method == "submit":
            self.state["running"] = True
            return {"ref": {"session_id": self.state["session_id"]}, "admission_id": "own"}
        if method == "record":
            return {"ref": {"session_id": self.state["session_id"]}, "admission_id": "control"}
        if method == "receipt":
            if params["admission_id"] == "control":
                return {"status": "terminal", "outcome": "completed"}
            await self.settled.wait()
            self.state["running"] = False
            return {"status": "terminal", "outcome": "completed", "result": {"final_response": "任务完成了"}}
        if method == "interrupt":
            assert params["execution_generation"] == 2
            self.state["running"] = False
            return {"interrupted": True}
        raise AssertionError(method)

    async def close(self):
        pass


@pytest.fixture
def assistant(tmp_path):
    config = AssistantConfig("robot", ["unused"], ["unused"], "unused", str(tmp_path / "state.json"),
                             debug_capture=False, telegram_transcript_echo=False)
    device = SimpleNamespace(connection_for=lambda _: None, call_tool=AsyncMock())
    native = Native()
    speech = SimpleNamespace(close=AsyncMock(), call=AsyncMock(return_value={"ready": True}))
    value = VoiceAssistant(SimpleNamespace(esp32=device), config, native=native, speech=speech, vad=object())
    value.say = AsyncMock()
    return value


@pytest.mark.asyncio
async def test_session_list_omits_owned_acoustic_fixtures_and_keeps_spoken_indices(assistant):
    assistant.native.state["sessions"] = [
        {"id": "fixture", "title": "StackBridge声学验收-123"},
        {"id": "other", "title": "另一个"}, {"id": "old", "title": "旧会话"}]
    try:
        await assistant.handle_text("有哪些会话")
        assert "StackBridge声学验收" not in assistant.say.await_args.args[0]
        await assistant.handle_text("切换到第一个会话")
        assert assistant.current["session_id"] == "other"
    finally:
        await assistant.close()


@pytest.mark.asyncio
async def test_recording_started_while_stopping_old_playback_prevents_new_speech(assistant):
    async def start_recording():
        assistant.speech_sequence += 1
        assistant.can_speak.clear()
        assistant.capture = {"timer": SimpleNamespace(cancel=lambda: None)}
    assistant.stop_playback = AsyncMock(side_effect=start_recording)
    assistant.gateway.esp32.connection_for = lambda _: object()
    try:
        await VoiceAssistant.say(assistant, "这段过期的进度提示不应该播放")
        assert assistant.playback is None
        assert assistant.capture is not None
    finally:
        await assistant.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_transcript_echo_is_logged_without_resubmitting_on_delivery_failure(assistant, delivered):
    import json
    from stackchan_mcp.assistant.process import WorkerError
    assistant.config.telegram_transcript_echo = True
    original = assistant.native.call
    echoes = []

    async def call(method, **params):
        if method == "echo":
            echoes.append(params)
            if not delivered:
                raise WorkerError("delivery timeout")
            return {"status": "sent", "message_id": "telegram-message"}
        return await original(method, **params)

    assistant.native.call = call
    try:
        await assistant.handle_text("帮我检查一下")
        assert len(echoes) == 1 and echoes[0]["text"] == "帮我检查一下"
        assert sum(method == "submit" for method, _ in assistant.native.calls) == 1
        assert assistant.last_telegram_echo["status"] == ("sent" if delivered else "unknown")
        events = [json.loads(line) for line in (Path(assistant.config.state_path).parent / "assistant-events.jsonl").read_text().splitlines()]
        assert any(row["event"] == ("telegram.transcript" if delivered else "telegram.transcript_failed") for row in events)
    finally:
        await assistant.close()


@pytest.mark.asyncio
async def test_voice_new_switch_and_mode_use_same_native_route(assistant):
    await assistant.handle_text("新开一个对话，名字叫验收")
    assert assistant.current["session_id"] == "new"
    await assistant.handle_text("切换到另一个那个会话")
    assert assistant.current["session_id"] == "other"
    await assistant.handle_text("切换到详细模式")
    assert assistant.config.mode == "详细"
    assert Path(assistant.config.state_path).is_file()
    await assistant.close()


@pytest.mark.asyncio
async def test_local_controls_record_real_turns_and_chat_records_only_clean_input(assistant):
    try:
        await assistant.handle_text("切换到简洁模式。")
        recorded = [params for method, params in assistant.native.calls if method == "record"]
        assert len(recorded) == 1
        assert recorded[0]["text"] == "切换到简洁模式。"
        assert recorded[0]["response"] == "已切换到简洁模式。"
        assert not any(method == "submit" for method, _ in assistant.native.calls)
        await assistant.handle_text("我上一句说了什么？")
        submitted = [params for method, params in assistant.native.calls if method == "submit"]
        assert len(submitted) == 1 and submitted[0]["text"] == "我上一句说了什么？"
        assert "用户说：我上一句说了什么？" in submitted[0]["api_text"]
        assert len([method for method, _ in assistant.native.calls if method == "record"]) == 1
    finally:
        await assistant.close()


@pytest.mark.asyncio
async def test_refused_local_command_is_also_shared_context(assistant):
    try:
        result = await assistant.handle_text("音色改为不存在")
        assert result.get("error")
        recorded = [params for method, params in assistant.native.calls if method == "record"]
        assert len(recorded) == 1 and recorded[0]["text"] == "音色改为不存在"
        assert recorded[0]["response"] == result["error"]
        assert not any(method == "submit" for method, _ in assistant.native.calls)
    finally:
        await assistant.close()


@pytest.mark.asyncio
async def test_existing_name_is_explained_without_creating_an_untitled_session(assistant):
    result = await assistant.handle_text("新开一个对话，名字叫旧会话")
    assert "已经有" in result["error"]
    assert not any(method == "change" for method, _ in assistant.native.calls)
    assert assistant.current["stored_session_id"] == "old"
    await assistant.close()


@pytest.mark.asyncio
async def test_new_voice_prompt_and_generation_bound_cancel(assistant):
    await assistant.handle_text("帮我检查一下")
    assert assistant.active["admission_id"] == "own"
    submit = next(p for m, p in assistant.native.calls if m == "submit")
    assert submit["expected_session_id"] == "old"
    assert submit["text"] == "帮我检查一下"
    assert "用户说：帮我检查一下" in submit["api_text"]
    await assistant.handle_text("取消当前任务")
    assert not assistant.native.state["running"]
    assert any(m == "interrupt" and p["session_id"] == "old" for m, p in assistant.native.calls)
    assert assistant.active is None
    await assistant.close()


@pytest.mark.asyncio
async def test_phone_route_switch_does_not_interrupt_old_task_or_speak_old_reply(assistant):
    await assistant.handle_text("帮我检查一下")
    await asyncio.wait_for(assistant.input_lock.acquire(), timeout=2)
    assistant.input_lock.release()
    assistant.native.state.update(session_id="phone", stored_session_id="phone")
    await assistant.refresh()
    assistant.native.settled.set()
    assert assistant.active is None
    assert assistant.state == "idle"
    assert not any(m == "interrupt" for m, _ in assistant.native.calls)
    assert not any(call.args == ("任务完成了",) for call in assistant.say.call_args_list)
    await assistant.close()


@pytest.mark.asyncio
async def test_reconnected_robot_returns_to_idle_without_restarting_service(assistant):
    assistant.gateway.esp32.connection_for = lambda _: SimpleNamespace(initialized=True)
    assistant._state("disconnected")
    assistant._spawn(assistant._monitor())
    await asyncio.sleep(0)
    assert assistant.state == "idle"
    await assistant.close()


@pytest.mark.asyncio
async def test_long_running_task_gets_one_bounded_progress_notice(assistant):
    await assistant.refresh()
    assistant.active = {"ref": {"session_id": "old"}}
    assistant._state("thinking")
    assistant.last_progress_at -= assistant.config.progress_interval_seconds + 1
    assistant._spawn(assistant._monitor())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assistant.say.assert_awaited_once_with("还在处理中，完成后告诉你。")
    await assistant.close()


@pytest.mark.asyncio
async def test_stop_speaking_bypasses_a_busy_command_lock(assistant):
    assistant.playback = asyncio.create_task(asyncio.Event().wait())
    await assistant.input_lock.acquire()
    try:
        result = await asyncio.wait_for(assistant.handle_text("别说了"), timeout=2)
        assert result["action"]["operation"] == "quiet"
        assert assistant.playback.cancelled()
    finally:
        assistant.input_lock.release()
        await assistant.close()


@pytest.mark.asyncio
async def test_restart_resumes_own_receipt_without_resubmitting_prompt(assistant):
    await assistant.handle_text("请继续处理")
    await assistant.close()
    restarted = VoiceAssistant(assistant.gateway, assistant.config, native=assistant.native,
                                speech=assistant.speech, vad=object())
    restarted.say = AsyncMock()
    try:
        await restarted.start()
        assert restarted.active["admission_id"] == "own"
        assistant.native.settled.set()
        await asyncio.wait_for(restarted.result_task, timeout=2)
        assert sum(method == "submit" for method, _ in assistant.native.calls) == 1
        restarted.say.assert_awaited_with("任务完成了")
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_json_worker_eof_fails_pending_request_and_restarts_without_replay(tmp_path):
    import sys
    from stackchan_mcp.assistant.process import JSONWorker, WorkerError
    script = tmp_path / "worker.py"
    script.write_text('''import sys,json
for line in sys.stdin:
 r=json.loads(line)
 if r['method']=='exit': sys.exit(4)
 if r['method']=='cancel': continue
 print(json.dumps({'id':r['id'],'result':r['value']}),flush=True)
 print(json.dumps({'id':r['id'],'done':True}),flush=True)
''')
    worker = JSONWorker([sys.executable, str(script)])
    try:
        assert await worker.call("echo", value=42) == 42
        with pytest.raises(WorkerError, match="disconnected"):
            await worker.call("exit")
        assert await worker.call("echo", value=43) == 43
    finally:
        await worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("has_voice", [True, False])
@pytest.mark.parametrize("diagnostic", [True, False])
async def test_microphone_boundary_and_silence_gate(assistant, monkeypatch, has_voice, diagnostic):
    import stackchan_mcp.assistant.runtime as runtime
    connection = SimpleNamespace(session_id="live", protocol_version=1, send_listen_state=AsyncMock())
    assistant.gateway.esp32.connection_for = lambda _: connection
    monkeypatch.setattr(runtime, "StreamingOpusDecoder", lambda: SimpleNamespace(decode_frame=lambda frame: frame))
    probabilities = [.9] * 10 + [.01] * 22 if has_voice else [.01] * 260
    assistant.vad = SimpleNamespace(reset=lambda: None, probabilities=lambda pcm: probabilities)
    assistant.speech.call.return_value = {"text": "切换到简洁模式"}
    assistant.diagnostic_capture_next = diagnostic
    try:
        assistant.on_event("start", "live", "robot")
        assistant.on_event("disconnect", "old", "robot")
        assert assistant.capture is not None and assistant.state == "listening"
        assistant.on_audio(b"\x00\x00", "old", "robot")
        assert not assistant.capture["pcm"]
        assistant.on_audio(b"\x00\x00", "live", "robot")
        await asyncio.gather(*list(assistant.tasks))
        assert assistant.capture is None
        connection.send_listen_state.assert_awaited_once_with("stop")
        assert assistant.speech.call.await_count == int(has_voice)
        assert assistant.last_audio["peak"] == 0
        assert assistant.last_audio["max_vad"] == (.9 if has_voice else .01)
        assert not assistant.diagnostic_capture_next
        if diagnostic:
            import wave
            saved = Path(assistant.last_audio["diagnostic_audio"])
            with wave.open(str(saved)) as audio:
                assert audio.getframerate() == 16000
                assert audio.readframes(1) == b"\x00\x00"
            assert saved.stat().st_mode & 0o777 == 0o600
        else:
            assert "diagnostic_audio" not in assistant.last_audio
            assert not (assistant.state_path.parent / "recording-diagnostics").exists()
        assert assistant.last_input == ("切换到简洁模式" if has_voice else "")
    finally:
        await assistant.close()


@pytest.mark.asyncio
async def test_diagnostic_recording_requires_explicit_request_and_idle_microphone():
    from aiohttp.test_utils import TestClient, TestServer
    from stackchan_mcp.assistant.service import control_app
    connection = SimpleNamespace(initialized=True, send_listen_state=AsyncMock())
    value = SimpleNamespace(config=SimpleNamespace(device_id="robot"), capture=None, diagnostic_capture_next=False)
    gateway = SimpleNamespace(assistant=value, esp32=SimpleNamespace(connection_for=lambda _: connection))
    async with TestClient(TestServer(control_app(gateway, "test-only"))) as client:
        headers = {"Authorization": "Bearer test-only"}
        assert (await client.post("/listen", headers=headers, json={})).status == 202
        assert not value.diagnostic_capture_next
        assert (await client.post("/listen", headers=headers, json={"diagnostic": True})).status == 202
        assert value.diagnostic_capture_next
        value.capture = object()
        assert (await client.post("/listen", headers=headers, json={"diagnostic": True})).status == 409


@pytest.mark.asyncio
async def test_control_api_rejects_bad_auth_origin_and_audio(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer
    from stackchan_mcp.assistant.service import control_app
    value = SimpleNamespace(config=SimpleNamespace(max_record_seconds=25), capture=None)
    app = control_app(SimpleNamespace(assistant=value), "test-only")
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/status")).status == 401
        headers = {"Authorization": "Bearer test-only"}
        assert (await client.get("/status", headers={**headers, "Origin": "https://example.org"})).status == 403
        assert (await client.post("/audio", headers=headers, data=b"\x00\x00")).status == 400
        assert (await client.post("/audio", headers={**headers, "Content-Type": "audio/pcm", "X-Sample-Rate": "16000"},
                                  data=b"\x00")).status == 400


@pytest.mark.asyncio
async def test_broken_microphone_audio_stops_capture_without_submitting(assistant, monkeypatch):
    import stackchan_mcp.assistant.runtime as runtime
    connection = SimpleNamespace(session_id="live", protocol_version=1, send_listen_state=AsyncMock())
    assistant.gateway.esp32.connection_for = lambda _: connection

    def broken(frame):
        raise ValueError("corrupted Opus")

    monkeypatch.setattr(runtime, "StreamingOpusDecoder", lambda: SimpleNamespace(decode_frame=broken))
    assistant.vad = SimpleNamespace(reset=lambda: None)
    try:
        assistant.on_event("start", "live", "robot")
        assistant.on_audio(b"broken", "live", "robot")
        await asyncio.gather(*list(assistant.tasks))
        connection.send_listen_state.assert_awaited_once_with("stop")
        assert assistant.capture is None
        assistant.speech.call.assert_not_awaited()
        assert not any(method == "submit" for method, _ in assistant.native.calls)
    finally:
        await assistant.close()
