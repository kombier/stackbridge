"""Hermes-owned API sidecar; all session access uses the authenticated native gateway."""
import asyncio
import json
import sys
from contextlib import AsyncExitStack
import contextlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from session_client import SessionClient


async def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-key", required=True)
    args = parser.parse_args()
    stack, client = AsyncExitStack(), None

    async def drain_events(owner):
        while True:
            frame = await owner.rpc.events.get()
            if isinstance(frame, Exception):
                return

    async def stop_drain(task):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def dispatch(request):
        nonlocal client, stack
        if client is None:
            client = await stack.enter_async_context(SessionClient.connect(args.session_key))
            stack.push_async_callback(stop_drain, asyncio.create_task(drain_events(client)))
        method = request["method"]
        if method in ("status", "list"):
            rows = await client.sessions()
            active = [r for r in rows if r.get("ended_at") is None]
            if len(active) != 1:
                raise RuntimeError("Telegram route is missing or ambiguous")
            snapshot = await client.rpc.rpc("session.resume", session_id=active[0]["id"])
            return {"session_id": snapshot["session_id"], "stored_session_id": active[0]["id"],
                    "title": active[0].get("title"), "running": snapshot["running"],
                    "pending": snapshot["pending"], "execution_generation": snapshot["execution_generation"],
                    "prompts": [{"prompt_id": p["prompt_id"], "kind": p["kind"]} for p in snapshot.get("prompts", [])],
                    "sessions": [{"id": r["id"], "title": r.get("title")} for r in rows if not r.get("archived")]}
        if method == "change":
            return await client.change(request["expected_session_id"], **request["action"])
        if method in ("echo", "record"):
            current = await client.current()
            if current["id"] != request["expected_session_id"]:
                raise RuntimeError("stale_route")
            snapshot = await client.rpc.rpc("session.resume", session_id=current["id"])
            if method == "record":
                return await client.rpc.rpc("session.route.record", session_id=snapshot["session_id"],
                    expected_session_id=current["id"], request_id=request["request_id"],
                    text=request["text"], response=request["response"])
            return await client.rpc.rpc("session.route.echo", session_id=snapshot["session_id"],
                expected_session_id=current["id"], request_id=request["request_id"],
                text="🎙 StackChan\n" + request["text"][:3900])
        if method == "submit":
            current = await client.current()
            if current["id"] != request["expected_session_id"]:
                raise RuntimeError("stale_route")
            snapshot = await client.rpc.rpc("session.resume", session_id=current["id"])
            if snapshot["running"] or snapshot["pending"]:
                raise RuntimeError("session_busy")
            return await client.rpc.rpc("prompt.submit", session_id=snapshot["session_id"],
                submission_id=request["submission_id"], text=request["text"], api_text=request.get("api_text"))
        if method == "receipt":
            return await client.rpc.rpc("prompt.receipt", session_id=request["session_id"],
                admission_id=request["admission_id"], include_result=True)
        if method == "interrupt":
            return await client.rpc.rpc("session.interrupt", session_id=request["session_id"],
                                        execution_generation=request["execution_generation"])
        raise ValueError("unknown native method")

    try:
        while line := await asyncio.to_thread(sys.stdin.readline):
            request = json.loads(line)
            if request.get("method") == "cancel":
                continue  # Client cancellation never implicitly interrupts an agent task.
            request_id = request["id"]
            try:
                result = await dispatch(request)
                print(json.dumps({"id": request_id, "result": result}, ensure_ascii=False), flush=True)
            except Exception as exc:
                print(json.dumps({"id": request_id, "error": f"{type(exc).__name__}: {exc}"}), flush=True)
                await stack.aclose()
                stack, client = AsyncExitStack(), None
            finally:
                print(json.dumps({"id": request_id, "done": True}), flush=True)
    finally:
        await stack.aclose()


if __name__ == "__main__":
    asyncio.run(main())
