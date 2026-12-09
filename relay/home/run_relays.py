"""Start the home relays for PostSav: the Pinterest page relay (127.0.0.1:8787), the YouTube proxy (127.0.0.1:8788)
and the YouTube service that runs yt-dlp here (127.0.0.1:8790).

Settings come from .env next to this file (git-ignored):
    RELAY_KEY=...                 shared with PostSav's PINTEREST_RELAY_KEY
    YOUTUBE_PROXY_USER=postsav
    YOUTUBE_PROXY_PASSWORD=...    part of PostSav's YOUTUBE_PROXY_URL
Tailscale Funnel publishes the two ports (see README.md). Logs go to logs/relays.log.
Run with pythonw.exe to keep it windowless; a second copy exits because the ports are taken.
"""
import asyncio
import logging
import os
import re
import sys
import threading
from http.server import ThreadingHTTPServer
from logging.handlers import RotatingFileHandler

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pinterest_relay  # noqa: E402
import youtube_proxy  # noqa: E402
import youtube_service  # noqa: E402

PINTEREST_PORT = 8787
YOUTUBE_PORT = 8788
SERVICE_PORT = 8790


def load_env(path):
    if os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                name, sep, value = line.strip().partition('=')
                if sep and name and not name.startswith('#'):
                    os.environ.setdefault(name, value.strip())


def main():
    os.makedirs(os.path.join(HERE, 'logs'), exist_ok=True)
    handler = RotatingFileHandler(os.path.join(HERE, 'logs', 'relays.log'), maxBytes=1_000_000, backupCount=3, encoding='utf-8')
    handlers = [handler] + ([logging.StreamHandler()] if sys.stderr else [])  # pythonw has no console
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s', handlers=handlers)
    load_env(os.path.join(HERE, '.env'))
    key = pinterest_relay.read_key(os.path.join(HERE, '.env'))
    user = os.environ.get('YOUTUBE_PROXY_USER', 'postsav').strip()
    password = os.environ.get('YOUTUBE_PROXY_PASSWORD', '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,256}', password) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', user):
        raise SystemExit('YOUTUBE_PROXY_USER / YOUTUBE_PROXY_PASSWORD are missing or invalid in .env')
    try:
        pinterest = ThreadingHTTPServer(('127.0.0.1', PINTEREST_PORT), pinterest_relay.make_handler(key))
    except OSError:
        logging.getLogger('relays').warning('Port %d is in use; another copy is probably running.', PINTEREST_PORT)
        raise SystemExit(1)
    threading.Thread(target=pinterest.serve_forever, daemon=True).start()
    logging.getLogger('relays').info('Pinterest relay listening on 127.0.0.1:%d', PINTEREST_PORT)
    try:
        service = youtube_service.make_server(SERVICE_PORT, key)
    except OSError:
        logging.getLogger('relays').warning('Port %d is in use; the YouTube service is not started.', SERVICE_PORT)
    else:
        threading.Thread(target=service.serve_forever, daemon=True).start()
        logging.getLogger('relays').info('YouTube service listening on 127.0.0.1:%d', SERVICE_PORT)
    asyncio.run(youtube_proxy.serve(YOUTUBE_PORT, user, password))


if __name__ == '__main__':
    main()
