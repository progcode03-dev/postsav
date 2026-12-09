"""PostSav YouTube service for a home connection (yt-dlp runs here, not on the host).

Instead of tunnelling dozens of small yt-dlp requests through a proxy (about 2 s each), PostSav sends this service
one request per step and gets the result back:

    POST /info      {"url": "https://www.youtube.com/watch?v=<id>"}            -> the post JSON (title, formats)
    POST /download  {"url": "...", "selection": "mp4-720" | "mp3-192" ...}     -> the finished MP4/MP3 file

Every request needs the shared secret in X-Relay-Key. The URL must be a single YouTube video, the selection must be
one the video offers, and files are limited to 250 MB. It listens on 127.0.0.1 only; Tailscale Funnel publishes it.
The extraction code is PostSav's own youtube_sources.py, so a lookup answers exactly as the website's local one would.
"""
import hmac
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))  # the repository root, for youtube_sources

import youtube_sources  # noqa: E402

MAX_FILE = 250 * 1024 * 1024
MAX_BODY = 2048
SELECTION = re.compile(r'(?:mp4-[0-9]{3,4}|mp3-[0-9]{3})')
CACHE_SECONDS = 15 * 60
CACHE_ENTRIES = 64
CHUNK = 256 * 1024
DOWNLOAD_ROOT = os.path.join(HERE, 'downloads')

log = logging.getLogger('youtube_service')


def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001 - any failure just means "look on PATH"
        return shutil.which('ffmpeg')


def base_options(ffmpeg):
    opts = dict(quiet=True, no_warnings=True, noprogress=True, noplaylist=True, socket_timeout=30,
                retries=2, max_filesize=MAX_FILE)
    if ffmpeg:
        opts['ffmpeg_location'] = ffmpeg
    return opts


def clean_stale(root=DOWNLOAD_ROOT, older_than=3600):
    if not os.path.isdir(root):
        return
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if time.time() - os.path.getmtime(path) > older_than:
            shutil.rmtree(path, ignore_errors=True)


def make_handler(key, ffmpeg, lookup=None, fetch=None, root=DOWNLOAD_ROOT):
    """`lookup(url)` returns a post dict; `fetch(post, asset, workdir)` returns (path, quality, mime)."""
    options = base_options(ffmpeg)
    lookup = lookup or (lambda url: youtube_sources.local_youtube_post(url, options, MAX_FILE, bool(ffmpeg)))
    fetch = fetch or (lambda post, asset, workdir: youtube_sources.local_download_youtube(
        post, asset, workdir, options, MAX_FILE, bool(ffmpeg)))
    lookups = threading.BoundedSemaphore(4)
    downloads = threading.BoundedSemaphore(2)
    cache = {}
    cache_lock = threading.Lock()

    def remembered(url):
        with cache_lock:
            entry = cache.get(url)
            return entry[1] if entry and time.monotonic() - entry[0] < CACHE_SECONDS else None

    def remember(url, post):
        with cache_lock:
            cache[url] = (time.monotonic(), post)
            while len(cache) > CACHE_ENTRIES:
                cache.pop(min(cache, key=lambda k: cache[k][0]))

    class ServiceHandler(BaseHTTPRequestHandler):
        server_version = 'PostSavYouTube'
        sys_version = ''

        def send_json(self, status, payload):
            body = json.dumps(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def failure(self, error, url):
            if isinstance(error, youtube_sources.YouTubeExtractionError):
                log.warning('%s failed: code=%s detail=%s', self.path, error.code, error.provider_detail)
                return self.send_json(error.status, dict(error=str(error), code=error.code, detail=error.provider_detail))
            if isinstance(error, ValueError):
                return self.send_json(422, dict(error=str(error)))
            log.warning('%s failed: %s', self.path, type(error).__name__)
            self.send_json(502, dict(error='The home YouTube service hit an unexpected error.'))

        def read_request(self):
            """Return the checked JSON body, or None after sending the error response."""
            try:
                length = int(self.headers.get('Content-Length', ''))
            except ValueError:
                length = 0
            # Read (a bounded amount of) the body before replying: answering with it unread can reset the connection.
            raw = self.rfile.read(min(max(length, 0), 4 * MAX_BODY))
            if not hmac.compare_digest(self.headers.get('X-Relay-Key', '').encode(), key.encode()):
                self.send_json(401, dict(error='Unauthorized'))
                return None
            try:
                if not 0 < length <= MAX_BODY:
                    raise ValueError
                data = json.loads(raw)
                if not isinstance(data, dict) or not isinstance(data.get('url'), str):
                    raise ValueError
            except ValueError:
                self.send_json(400, dict(error='Send a small JSON body with a "url".'))
                return None
            data['url'] = youtube_sources.youtube_url(data['url'])
            if not data['url']:
                self.send_json(400, dict(error='Only single YouTube video links are supported.'))
                return None
            return data

        def get_post(self, url):
            post = remembered(url)
            if post is None:
                post = lookup(url)
                remember(url, post)
            return post

        def do_POST(self):
            if self.path not in ('/info', '/download'):
                return self.send_json(404, dict(error='Not found'))
            data = self.read_request()
            if data is None:
                return
            url = data['url']
            started = time.monotonic()
            if self.path == '/info':
                if not lookups.acquire(blocking=False):
                    return self.send_json(503, dict(error='The home YouTube service is busy.'))
                try:
                    post = lookup(url)
                    remember(url, post)
                except Exception as error:  # noqa: BLE001 - reported to the caller as JSON
                    return self.failure(error, url)
                finally:
                    lookups.release()
                log.info('info %s ok in %.1fs', post['id'], time.monotonic() - started)
                return self.send_json(200, post)
            selection = data.get('selection')
            if not isinstance(selection, str) or not SELECTION.fullmatch(selection):
                return self.send_json(400, dict(error='Choose one of the available formats.'))
            if not downloads.acquire(blocking=False):
                return self.send_json(503, dict(error='The home YouTube service is busy.'))
            workdir = None
            try:
                post = self.get_post(url)
                asset = dict(post['assets'][0], selection=selection)
                if selection not in asset['youtube_options']:
                    return self.send_json(400, dict(error='Choose one of the available formats.'))
                os.makedirs(root, exist_ok=True)
                workdir = tempfile.mkdtemp(prefix='job_', dir=root)
                path, quality, mime = fetch(post, asset, workdir)
                size = os.path.getsize(path)
                self.send_response(200)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(size))
                self.send_header('X-Quality', quality)
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                with open(path, 'rb') as handle:
                    while chunk := handle.read(CHUNK):
                        self.wfile.write(chunk)
                log.info('download %s %s ok, %d bytes, %.1fs', post['id'], selection, size, time.monotonic() - started)
            except OSError as error:
                log.warning('download %s stopped: %s', selection, type(error).__name__)  # e.g. the caller hung up
            except Exception as error:  # noqa: BLE001 - reported to the caller as JSON
                self.failure(error, url)
            finally:
                downloads.release()
                if workdir:
                    shutil.rmtree(workdir, ignore_errors=True)

        def refuse(self):
            self.send_json(405, dict(error='Method not allowed'))

        do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = refuse

        def log_message(self, *args):
            pass  # requests are summarised above without headers, keys or links

    return ServiceHandler


def make_server(port, key, ffmpeg=None):
    ffmpeg = ffmpeg or find_ffmpeg()
    os.environ.pop('YOUTUBE_SERVICE_URL', None)  # this process does the work; it must never call a service
    os.environ.pop('YOUTUBE_PROXY_URL', None)  # and it already is the home connection
    clean_stale()
    if not ffmpeg:
        log.warning('ffmpeg was not found: MP3 and separate video/audio formats are unavailable.')
    return ThreadingHTTPServer(('127.0.0.1', port), make_handler(key, ffmpeg))


def main():
    import argparse
    sys.path.insert(0, HERE)
    import pinterest_relay
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', type=int, default=8790)
    parser.add_argument('--key-file', default=os.path.join(HERE, '.env'))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
    server = make_server(args.port, pinterest_relay.read_key(args.key_file))
    log.info('YouTube service listening on http://127.0.0.1:%d', args.port)
    server.serve_forever()


if __name__ == '__main__':
    main()
