"""JSON-lines subprocess client with cancellable streaming replies, without a shell."""
from __future__ import annotations

import asyncio
import contextlib
import json
import uuid


class WorkerError(RuntimeError):
    pass


class JSONWorker:
    def __init__(self, command: list[str]):
        if not command or any(not isinstance(part, str) for part in command):
            raise ValueError("worker command must be a nonempty list of strings")
        self.command = command
        self.process = None
        self.reader = None
        self.pending = {}
        self.start_lock = asyncio.Lock()

    async def start(self):
        async with self.start_lock:
            if self.process is not None and self.process.returncode is None:
                return
            if self.reader is not None:
                await self.reader
            self.process = await asyncio.create_subprocess_exec(
                *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
            self.reader = asyncio.create_task(self._read(self.process))

    async def _read(self, process):
        try:
            while line := await process.stdout.readline():
                try:
                    frame = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue  # Some model loaders print progress before inference starts.
                if isinstance(frame, dict) and frame.get("id") in self.pending:
                    self.pending[frame["id"]].put_nowait(frame)
        finally:
            await process.wait()
            for queue in list(self.pending.values()):
                queue.put_nowait({"error": "worker disconnected", "done": True})

    async def stream(self, method, *, timeout=180, **params):
        await self.start()
        request_id = uuid.uuid4().hex
        queue = self.pending[request_id] = asyncio.Queue()
        completed = False
        try:
            self.process.stdin.write((json.dumps({"id": request_id, "method": method, **params}) + "\n").encode())
            await self.process.stdin.drain()
            while True:
                async with asyncio.timeout(timeout):
                    frame = await queue.get()
                if frame.get("error"):
                    completed = True
                    raise WorkerError(frame["error"])
                if frame.get("done"):
                    completed = True
                    break
                yield frame
        finally:
            self.pending.pop(request_id, None)
            if not completed and self.process.returncode is None:
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.process.stdin.write((json.dumps({"method": "cancel", "target": request_id}) + "\n").encode())
                    await self.process.stdin.drain()

    async def call(self, method, **params):
        result = None
        async for frame in self.stream(method, **params):
            result = frame.get("result")
        return result

    async def close(self):
        if self.process is None:
            return
        if self.process.returncode is None:
            self.process.stdin.close()
            try:
                async with asyncio.timeout(5):
                    await self.process.wait()
            except TimeoutError:
                self.process.terminate()
                await self.process.wait()
        if self.reader:
            await self.reader
