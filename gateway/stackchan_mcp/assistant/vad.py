"""16 kHz Silero ONNX inference and utterance boundaries (no PyTorch dependency).

The model's 512-sample input, 64-sample context and recurrent state follow
snakers4/silero-vad's MIT-licensed OnnxWrapper interface.
"""
from __future__ import annotations


class SileroVAD:
    def __init__(self, model_path):
        import numpy as np
        import onnxruntime as ort
        self.np = np
        options = ort.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self):
        self.state = self.np.zeros((2, 1, 128), dtype="float32")
        self.context = self.np.zeros((1, 64), dtype="float32")
        self.buffer = b""

    def probabilities(self, pcm):
        self.buffer += pcm
        values = []
        while len(self.buffer) >= 1024:
            frame, self.buffer = self.buffer[:1024], self.buffer[1024:]
            samples = self.np.frombuffer(frame, dtype="<i2").astype("float32")[None, :] / 32768
            audio = self.np.concatenate((self.context, samples), axis=1)
            out, self.state = self.session.run(None, {
                "input": audio, "state": self.state, "sr": self.np.array(16000, dtype="int64"),
            })
            self.context = audio[:, -64:]
            values.append(float(out[0][0]))
        return values


class Endpoint:
    def __init__(self, *, silence_ms=704, min_speech_ms=160, max_seconds=25):
        self.silence_ms, self.min_speech_ms, self.max_seconds = silence_ms, min_speech_ms, max_seconds
        self.elapsed_ms = self.speech_ms = self.trailing_ms = self.run_ms = 0
        self.longest_run_ms = 0
        self.accepted = False

    def feed(self, probability):
        self.elapsed_ms += 32
        # Recording is explicitly opened by touch/control. Favor quiet,
        # short Chinese commands; duration checks still reject brief noise.
        if probability >= .3:
            self.run_ms += 32
            self.speech_ms += 32
            self.trailing_ms = 0
            self.longest_run_ms = max(self.longest_run_ms, self.run_ms)
            # Short Chinese syllables can be separated by unvoiced frames.
            # Keep the total speech requirement without demanding one
            # uninterrupted 160 ms run; isolated clicks still do not pass.
            self.accepted |= self.speech_ms >= self.min_speech_ms and self.longest_run_ms >= 96
        else:
            self.run_ms = 0
            self.trailing_ms += 32
        return ((self.accepted and self.trailing_ms >= self.silence_ms)
                or (not self.accepted and self.elapsed_ms >= 8000)
                or self.elapsed_ms >= self.max_seconds * 1000)
