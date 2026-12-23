"""Control the running assistant or expose the community's hardware tools to Hermes."""
import argparse
import asyncio
import json
import os
import urllib.request


async def mcp_request(args, token):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, timeout=60, trust_env=False) as http:
        async with streamable_http_client(f"http://127.0.0.1:{args.mcp_port}/mcp", http_client=http) as (read, write, _):
            async with ClientSession(read, write) as client:
                await client.initialize()
                if args.action == "tools":
                    result = await client.list_tools()
                else:
                    result = await client.call_tool(args.name, json.loads(args.arguments))
                return result.model_dump(mode="json", exclude_none=True)


def main():
    from dotenv import load_dotenv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--control-port", type=int, default=8771)
    parser.add_argument("--mcp-port", type=int, default=8770)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("listen")
    text = sub.add_parser("text")
    text.add_argument("text")
    sub.add_parser("tools")
    tool = sub.add_parser("call")
    tool.add_argument("name")
    tool.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args()
    load_dotenv(args.env_file)
    token = os.getenv("STACKCHAN_TOKEN") or os.getenv("BEARER_TOKEN")
    if not token:
        raise SystemExit("Existing gateway token is not configured")
    if args.action in {"tools", "call"}:
        result = asyncio.run(mcp_request(args, token))
    else:
        path, data = ("/status", None) if args.action == "status" else (
            "/listen", b"{}") if args.action == "listen" else ("/text", json.dumps({"text": args.text}).encode())
        request = urllib.request.Request(f"http://127.0.0.1:{args.control_port}" + path, data=data,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
