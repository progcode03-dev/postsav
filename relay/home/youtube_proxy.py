"""Restricted HTTPS tunnel (CONNECT) proxy so PostSav's YouTube lookups and downloads use this home connection.

PostSav already supports an operator-managed proxy through YOUTUBE_PROXY_URL. This proxy:
- listens on 127.0.0.1 only (Tailscale Funnel publishes it with TLS),
- requires HTTP Basic proxy credentials (YOUTUBE_PROXY_USER / YOUTUBE_PROXY_PASSWORD),
- accepts only CONNECT to port 443 of YouTube and Google video hosts, never private addresses,
- limits simultaneous tunnels and closes idle ones.
The traffic inside each tunnel stays end-to-end encrypted between PostSav and YouTube.
"""
import asyncio
import base64
import hmac
import ipaddress
import logging
import re
import socket

ALLOWED_DOMAINS = ('youtube.com', 'youtu.be', 'youtube-nocookie.com', 'googlevideo.com', 'ytimg.com', 'ggpht.com',
                   'googleapis.com', 'google.com', 'gstatic.com')
HOST_FORMAT = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+')
MAX_TUNNELS = 16
HEADER_LIMIT = 8192
IDLE_SECONDS = 120

log = logging.getLogger('youtube_proxy')


def host_allowed(host):
    host = host.lower().rstrip('.')
    return bool(HOST_FORMAT.fullmatch(host)) and any(host == d or host.endswith('.' + d) for d in ALLOWED_DOMAINS)


def expected_authorization(user, password):
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


async def _reply(writer, status, reason, extra=''):
    writer.write(f'HTTP/1.1 {status} {reason}\r\n{extra}Content-Length: 0\r\nConnection: close\r\n\r\n'.encode())
    try:
        await writer.drain()
    finally:
        writer.close()


async def _pipe(source, target):
    try:
        while True:
            data = await asyncio.wait_for(source.read(65536), IDLE_SECONDS)
            if not data:
                break
            target.write(data)
            await target.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        target.close()


async def _public_address(host, resolver):
    for family, _, _, _, address in await resolver(host, 443, type=socket.SOCK_STREAM):
        if family in (socket.AF_INET, socket.AF_INET6) and ipaddress.ip_address(address[0]).is_global:
            return address[0]
    return None


def make_handler(user, password, resolver=None, connect=asyncio.open_connection):
    expected = expected_authorization(user, password).encode()
    slots = asyncio.Semaphore(MAX_TUNNELS)

    async def handle(reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 15)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return
        lines = head.decode('latin-1').split('\r\n')
        request = lines[0].split(' ')
        headers = {}
        for line in lines[1:]:
            name, sep, value = line.partition(':')
            if sep:
                headers[name.strip().lower()] = value.strip()
        if not hmac.compare_digest(headers.get('proxy-authorization', '').encode(), expected):
            return await _reply(writer, 407, 'Proxy Authentication Required', 'Proxy-Authenticate: Basic realm="postsav"\r\n')
        if len(request) != 3 or request[0] != 'CONNECT':
            return await _reply(writer, 405, 'Method Not Allowed')
        host, _, port = request[1].rpartition(':')
        if port != '443' or not host_allowed(host):
            log.info('refused tunnel to %s', request[1][:120])
            return await _reply(writer, 403, 'Forbidden')
        if slots.locked():
            return await _reply(writer, 503, 'Busy')
        async with slots:
            try:
                address = await _public_address(host, resolver or asyncio.get_running_loop().getaddrinfo)
                if not address:
                    return await _reply(writer, 403, 'Forbidden')
                upstream_reader, upstream_writer = await asyncio.wait_for(connect(address, 443), 15)
            except (OSError, asyncio.TimeoutError):
                return await _reply(writer, 502, 'Bad Gateway')
            writer.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            await writer.drain()
            await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))

    return handle


async def serve(port, user, password):
    server = await asyncio.start_server(make_handler(user, password), '127.0.0.1', port, limit=HEADER_LIMIT)
    log.info('YouTube proxy listening on 127.0.0.1:%d', port)
    async with server:
        await server.serve_forever()
