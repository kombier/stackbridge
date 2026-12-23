"""Standalone LAN robot gateway with a loopback control API."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
from pathlib import Path
import secrets
import signal

from aiohttp import web


def control_app(gateway, token):
    @web.middleware
    async def authorize(request, handler):
        if request.headers.get("Origin"):
            raise web.HTTPForbidden(text="Browser cross-origin requests are not accepted")
        expected = "Bearer " + token
        if not secrets.compare_digest(request.headers.get("Authorization", ""), expected):
            raise web.HTTPUnauthorized()
        return await handler(request)

    app = web.Application(middlewares=[authorize], client_max_size=60 * 32000)

    async def status(request):
        result = gateway.assistant.status()
        result["devices"] = gateway.esp32.list_devices()
        return web.json_response(result)

    async def text(request):
        body = await request.json()
        value = body.get("text")
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise web.HTTPBadRequest(text="text must contain 1 to 4000 characters")
        gateway.assistant._spawn(gateway.assistant.handle_text(value.strip()))
        return web.json_response({"accepted": True}, status=202)

    async def listen(request):
        connection = gateway.esp32.connection_for(gateway.assistant.config.device_id)
        if not connection or not connection.initialized:
            raise web.HTTPConflict(text="Selected robot is not connected")
        body = await request.json() if request.can_read_body else {}
        diagnostic = body.get("diagnostic", False)
        if not isinstance(diagnostic, bool):
            raise web.HTTPBadRequest(text="diagnostic must be boolean")
        if gateway.assistant.capture is not None:
            raise web.HTTPConflict(text="Microphone is already recording")
        gateway.assistant.diagnostic_capture_next = diagnostic
        try:
            await connection.send_listen_state("start")
        except BaseException:
            gateway.assistant.diagnostic_capture_next = False
            raise
        return web.json_response({"accepted": True}, status=202)

    async def audio(request):
        if request.content_type != "audio/pcm" or request.headers.get("X-Sample-Rate") != "16000":
            raise web.HTTPBadRequest(text="Use audio/pcm, X-Sample-Rate: 16000, mono PCM16 little-endian")
        pcm = await request.read()
        if not pcm or len(pcm) % 2 or len(pcm) > gateway.assistant.config.max_record_seconds * 32000:
            raise web.HTTPBadRequest(text="Invalid PCM length")
        if gateway.assistant.capture is not None:
            raise web.HTTPConflict(text="Microphone is already recording")
        gateway.assistant._spawn(gateway.assistant.accept_pcm(pcm))
        return web.json_response({"accepted": True}, status=202)

    app.router.add_get("/status", status)
    app.router.add_post("/text", text)
    app.router.add_post("/listen", listen)
    app.router.add_post("/audio", audio)
    return app


async def run(args):
    from dotenv import load_dotenv
    from ..cli import _ensure_libopus_findable
    from ..gateway import Gateway
    from ..cli import _acquire_startup_lock
    from ..http_server import build_app, make_dispatch_fn
    from ..queue import CommandQueue
    import uvicorn
    if args.env_file:
        load_dotenv(args.env_file)
    _ensure_libopus_findable()
    token = os.getenv("STACKCHAN_TOKEN") or os.getenv("BEARER_TOKEN")
    if not token:
        raise RuntimeError("Configure the existing STACKCHAN_TOKEN before starting the LAN gateway")
    owner = _acquire_startup_lock(mode="streamable-http", http_endpoint=f"http://127.0.0.1:{args.mcp_port}/mcp",
                                  started_by="stackbridge")
    os.environ["STACKBRIDGE_CONFIG"] = str(Path(args.config).resolve())
    gateway = Gateway()
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopped.set)
    runner = None
    mcp_server = mcp_task = stopped_task = None
    try:
        await gateway.start(advertise_mdns=not args.no_mdns)
        runner = web.AppRunner(control_app(gateway, token))
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", args.control_port).start()
        queue = CommandQueue()
        mcp_app = build_app(queue, gateway=gateway, owner_id=owner["owner_id"], host="127.0.0.1",
                            port=args.mcp_port, token=token, dispatch_fn=make_dispatch_fn(gateway))
        mcp_server = uvicorn.Server(uvicorn.Config(mcp_app, host="127.0.0.1", port=args.mcp_port,
                                                   log_level="warning", lifespan="on"))
        mcp_server.capture_signals = contextlib.nullcontext  # This service owns its signal handlers.
        mcp_task = asyncio.create_task(mcp_server.serve())
        logging.getLogger(__name__).info("StackBridge ready; control API on 127.0.0.1:%d", args.control_port)
        stopped_task = asyncio.create_task(stopped.wait())
        done, _ = await asyncio.wait([stopped_task, mcp_task], return_when=asyncio.FIRST_COMPLETED)
        if mcp_task in done:
            await mcp_task
    finally:
        if stopped_task:
            stopped_task.cancel()
        if mcp_server:
            mcp_server.should_exit = True
        if mcp_task:
            await mcp_task
        if runner:
            await runner.cleanup()
        await gateway.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--env-file")
    parser.add_argument("--control-port", type=int, default=8771)
    parser.add_argument("--mcp-port", type=int, default=8770)
    parser.add_argument("--no-mdns", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
