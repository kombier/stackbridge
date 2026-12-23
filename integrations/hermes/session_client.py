"""Same-user Hermes native client. Run with Hermes's bootstrapped Python environment."""
import asyncio
import json
from contextlib import asynccontextmanager

import httpx

from hermes_cli.gateway_client import _session_ticket, connect_gateway
from hermes_cli.gateway_runtime import attachable, discover_gateway_endpoint
from hermes_constants import get_hermes_home


from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gateway"))
from stackchan_mcp.assistant.intents import voice_action


class SessionClient:
    def __init__(self, rpc, endpoint, http, session_key):
        self.rpc, self.endpoint, self.http, self.session_key = rpc, endpoint, http, session_key

    @classmethod
    @asynccontextmanager
    async def connect(cls, session_key):
        discovered = await asyncio.to_thread(discover_gateway_endpoint, get_hermes_home())
        if not attachable(discovered):
            raise RuntimeError('Hermes gateway is not available')
        async with connect_gateway(endpoint=discovered.endpoint) as rpc, httpx.AsyncClient(
                trust_env=False, timeout=20) as http:
            yield cls(rpc, discovered.endpoint, http, session_key)

    async def sessions(self):
        rows, offset = [], 0
        while True:
            # Tickets are single-use. Never cache them or replace the native authenticator.
            ticket = await asyncio.to_thread(_session_ticket, get_hermes_home(), self.endpoint, purpose='native-http')
            response = await self.http.get(self.endpoint.api_origin + '/api/sessions',
                params={'source': 'telegram', 'min_messages': 0, 'archived': 'include',
                        'limit': 100, 'offset': offset, 'order': 'recent'},
                headers={'x-hermes-gateway-ticket': ticket})
            response.raise_for_status()
            page = response.json()
            rows.extend(row for row in page['sessions'] if row.get('session_key') == self.session_key)
            offset += len(page['sessions'])
            if not page['sessions'] or offset >= page['total']:
                return rows

    async def current(self):
        active = [row for row in await self.sessions() if row.get('ended_at') is None]
        if len(active) != 1:
            raise RuntimeError('Telegram route is missing or ambiguous')
        return active[0]

    async def change(self, expected_session_id, **action):
        snapshot = await self.rpc.rpc('session.resume', session_id=expected_session_id)
        # Do not retry a timed-out lifecycle call automatically. Reconcile current() first.
        return await self.rpc.rpc('session.route.change', session_id=snapshot['session_id'],
            expected_session_id=expected_session_id, _timeout=120, **action)

    async def voice(self, text):
        current = await self.current()
        action = voice_action(text, await self.sessions())
        if action["operation"] not in {"new", "switch"}:
            raise ValueError("This entry point only creates or switches sessions")
        return await self.change(current['id'], **action)


async def _main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session-key', required=True)
    parser.add_argument('text', nargs='?', help='explicit Chinese new/switch command; omit to inspect')
    args = parser.parse_args()
    async with SessionClient.connect(args.session_key) as client:
        result = await client.voice(args.text) if args.text else {
            'current': (await client.current())['id'],
            'sessions': [{'id': row['id'], 'title': row.get('title')} for row in await client.sessions()]}
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    asyncio.run(_main())
