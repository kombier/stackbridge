"""Validated local configuration; credentials stay in the gateway's existing dotenv file."""
from dataclasses import dataclass, field
import json
from pathlib import Path

DEFAULT_MODES = {
    "简洁": "请用中文自然、简洁地回复，适合小型语音助手播报。先说结果，通常三句以内；必要细节可继续保留在会话里。",
    "详细": "请用中文清楚地解释，保留重要依据、步骤和限制，适合语音播报；避免依赖表格表达。",
}


@dataclass
class AssistantConfig:
    device_id: str
    hermes_command: list[str]
    speech_command: list[str]
    vad_model: str
    state_path: str
    speaker: str = "Serena"
    mode: str = "简洁"
    voices: dict = field(default_factory=lambda: {"Serena": "Serena", "Vivian": "Vivian", "Uncle_Fu": "Uncle_Fu"})
    modes: dict = field(default_factory=lambda: dict(DEFAULT_MODES))
    silence_ms: int = 704
    max_record_seconds: int = 25
    speech_limit: int = 600
    tool_command: list[str] = field(default_factory=list)
    tts_instruct: str = ""
    progress_interval_seconds: int = 30
    debug_capture: bool = True
    telegram_transcript_echo: bool = True

    @classmethod
    def load(cls, path):
        config = cls(**json.loads(Path(path).read_text()))
        for command in (config.hermes_command, config.speech_command):
            if not isinstance(command, list) or not command or any(not isinstance(v, str) for v in command):
                raise ValueError("worker commands must be argument lists")
            if not Path(command[0]).is_file():
                raise ValueError("worker interpreter does not exist")
        if not config.device_id or not Path(config.vad_model).is_file():
            raise ValueError("device_id and an existing local VAD model are required")
        if config.mode not in config.modes or config.speaker not in config.voices.values():
            raise ValueError("unknown initial prompt mode or speaker")
        if not isinstance(config.tts_instruct, str) or len(config.tts_instruct) > 500:
            raise ValueError("tts_instruct must be a string of at most 500 characters")
        if not isinstance(config.debug_capture, bool):
            raise ValueError("debug_capture must be boolean")
        if not isinstance(config.telegram_transcript_echo, bool):
            raise ValueError("telegram_transcript_echo must be boolean")
        if not isinstance(config.progress_interval_seconds, int) or not (
                config.progress_interval_seconds == 0 or 15 <= config.progress_interval_seconds <= 600):
            raise ValueError("progress_interval_seconds must be 0 or between 15 and 600")
        if not 320 <= config.silence_ms <= 2000 or not 3 <= config.max_record_seconds <= 60:
            raise ValueError("invalid recording limits")
        if not 100 <= config.speech_limit <= 3000:
            raise ValueError("speech_limit must be between 100 and 3000")
        return config
