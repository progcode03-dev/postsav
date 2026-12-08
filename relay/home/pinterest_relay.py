"""PostSav Pinterest page relay for a home connection (Python standard library only).

Same protocol as relay/pinterest/worker.js: GET /pin/<digits>/ with the shared secret in X-Relay-Key returns
https://www.pinterest.com/pin/<id>/ as fetched from this machine's connection. Nothing else is fetched, so it
is not an open proxy. It listens on 127.0.0.1 only; a tunnel (for example Tailscale Funnel) publishes it.

    python pinterest_relay.py [--port 8787] [--key-file .env]

The key file holds one line, RELAY_KEY=<32+ letters, digits, - or _>. PostSav's PINTEREST_RELAY_KEY must match.
"""
import argparse
import gzip
import hmac
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlsplit

PIN_PATH = re.compile(r'/pin/(\d{5,25})/?')
PINTEREST_HOST = re.compile(r'(?:(?:www|[a-z]{2})\.)?pinterest\.(?:com|co\.[a-z]{2}|com\.[a-z]{2}|[a-z]{2})')
KEY_FORMAT = re.compile(r'[A-Za-z0-9_-]{32,256}')
UPSTREAM_HEADERS = {'User-Agent': 'Mozilla/5.0', 'Accept-Language': 'en-US,en;q=0.9'}
MAX_PAGE = 12 * 1024 * 1024
MAX_PARALLEL = 4

log = logging.getLogger('pinterest_relay')


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # every hop is checked by fetch_pin_page instead


_opener = urllib.request.build_opener(_NoRedirects)


def read_key(path):
    key = os.environ.get('RELAY_KEY', '').strip()
    if not key and os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                if line.startswith('RELAY_KEY='):
                    key = line.split('=', 1)[1].strip()
    if not KEY_FORMAT.fullmatch(key):
        raise SystemExit(f'RELAY_KEY is missing or invalid. Put RELAY_KEY=<32+ letters, digits, - or _> in {path}.')
    return key


def fetch_pin_page(pin_id, opener=_opener):
    """Return (status, content_type, body) for one pin page, following redirects only within Pinterest."""
    url = f'https://www.pinterest.com/pin/{pin_id}/'
    for _ in range(5):
        request = urllib.request.Request(url, headers=UPSTREAM_HEADERS)
        try:
            response = opener.open(request, timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            status = response.status if hasattr(response, 'status') else response.code
            if 300 <= status < 400:
                location = urljoin(url, response.headers.get('Location', ''))
                parts = urlsplit(location)
                if (parts.scheme != 'https' or parts.username or parts.password or parts.port
                        or not PINTEREST_HOST.fullmatch(parts.hostname or '')):
                    return 502, 'text/plain', b'Pinterest redirected somewhere unsupported'
                url = location
                continue
            body = response.read(MAX_PAGE + 1)
            if len(body) > MAX_PAGE:
                return 502, 'text/plain', b'Pinterest page exceeds the size limit'
            # 401 from the relay always means a wrong key, so Pinterest's own 401 is passed on as 403.
            return (403 if status == 401 else status), response.headers.get('Content-Type', 'text/html'), body
    return 502, 'text/plain', b'Too many redirects from Pinterest'


def make_handler(key, fetch=fetch_pin_page):
    slots = threading.BoundedSemaphore(MAX_PARALLEL)

    class RelayHandler(BaseHTTPRequestHandler):
        server_version = 'PostSavRelay'
        sys_version = ''

        def send_body(self, status, content_type, body):
            if 'gzip' in self.headers.get('Accept-Encoding', '') and len(body) > 1024:
                body = gzip.compress(body, 6)
                encoded = True
            else:
                encoded = False
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            if encoded:
                self.send_header('Content-Encoding', 'gzip')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            match = PIN_PATH.fullmatch(self.path)
            if not match:
                return self.send_body(404, 'text/plain', b'Not found')
            given = self.headers.get('X-Relay-Key', '')
            if not hmac.compare_digest(given.encode(), key.encode()):
                return self.send_body(401, 'text/plain', b'Unauthorized')
            if not slots.acquire(blocking=False):
                return self.send_body(503, 'text/plain', b'Relay busy')
            started = time.monotonic()
            try:
                status, content_type, body = fetch(match[1])
            except (OSError, ValueError) as error:
                log.warning('pin %s failed: %s', match[1], type(error).__name__)
                status, content_type, body = 502, 'text/plain', b'Could not reach Pinterest'
            finally:
                slots.release()
            log.info('pin %s -> %s, %d bytes, %.1fs', match[1], status, len(body), time.monotonic() - started)
            self.send_body(status, content_type, body)

        def refuse(self):
            self.send_body(405, 'text/plain', b'Method not allowed')

        do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = refuse

        def log_message(self, *args):
            pass  # request lines are summarised in do_GET without headers or keys

    return RelayHandler


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--key-file', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    server = ThreadingHTTPServer(('127.0.0.1', args.port), make_handler(read_key(args.key_file)))
    log.info('Pinterest relay listening on http://127.0.0.1:%d', args.port)
    server.serve_forever()


if __name__ == '__main__':
    main()
