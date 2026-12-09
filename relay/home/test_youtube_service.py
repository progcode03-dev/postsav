"""Offline tests for the home YouTube service: run with python -m unittest test_youtube_service (in this folder)."""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

import requests

import youtube_service
from youtube_sources import YouTubeExtractionError

KEY = 'k' * 40
VIDEO = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'


def fake_post(url):
    options = {'mp4-240': dict(label='MP4 · 240p', estimated_bytes=1000), 'mp3-128': dict(label='MP3 · 128 kbps', estimated_bytes=500)}
    return dict(platform='youtube', id='jNQXAC9IVRw', url=url, title='Me at the zoo', uploader='jawed', warnings=[],
                assets=[dict(kind='video', source=url, youtube=True, thumbnail=None, label='x', choices=[], youtube_options=options)])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.lookups = []
        self.fetches = []
        self.addCleanup(shutil.rmtree, self.root, True)

    def start(self, lookup=None, fetch=None):
        def default_lookup(url):
            self.lookups.append(url)
            return fake_post(url)

        def default_fetch(post, asset, workdir):
            self.fetches.append((asset['selection'], workdir))
            path = os.path.join(workdir, 'youtube.mp4')
            with open(path, 'wb') as handle:
                handle.write(b'x' * 300_000)
            return path, '240p', 'video/mp4'

        handler = youtube_service.make_handler(KEY, 'ffmpeg', lookup or default_lookup, fetch or default_fetch, root=self.root)
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f'http://127.0.0.1:{server.server_address[1]}'

    def assert_cleaned_up(self):
        for _ in range(40):  # the workdir is removed just after the last byte is sent
            if not os.listdir(self.root):
                return
            time.sleep(0.05)
        self.fail(f'work folder left behind: {os.listdir(self.root)}')

    def call(self, path, body, key=KEY):
        headers = {'X-Relay-Key': key} if key else {}
        return requests.post(self.base + path, data=json.dumps(body) if not isinstance(body, bytes) else body, headers=headers, timeout=10)

    def test_a_wrong_or_missing_key_is_refused_before_any_work(self):
        self.start()
        for key in ('', 'wrong' * 10):
            self.assertEqual(self.call('/info', {'url': VIDEO}, key=key).status_code, 401)
        self.assertEqual(self.lookups, [])

    def test_only_single_youtube_video_links_are_accepted(self):
        self.start()
        for url in ('https://example.com/watch?v=jNQXAC9IVRw', 'https://www.youtube.com/playlist?list=PL1', 'file:///etc/passwd', 'x'):
            self.assertEqual(self.call('/info', {'url': url}).status_code, 400, url)
        self.assertEqual(self.call('/info', b'not json').status_code, 400)
        self.assertEqual(self.call('/info', {'url': 5}).status_code, 400)
        self.assertEqual(self.call('/info', b'{"url": "' + b'a' * 5000 + b'"}').status_code, 400)
        self.assertEqual(self.lookups, [])

    def test_info_returns_the_post_for_the_canonical_url(self):
        self.start()
        reply = self.call('/info', {'url': 'https://youtu.be/jNQXAC9IVRw?t=3'})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()['title'], 'Me at the zoo')
        self.assertEqual(self.lookups, [VIDEO])

    def test_download_streams_the_finished_file_and_removes_the_workdir(self):
        self.start()
        reply = self.call('/download', {'url': VIDEO, 'selection': 'mp4-240'})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(len(reply.content), 300_000)
        self.assertEqual(reply.headers['Content-Type'], 'video/mp4')
        self.assertEqual(reply.headers['X-Quality'], '240p')
        self.assert_cleaned_up()

    def test_a_second_download_reuses_the_remembered_lookup(self):
        self.start()
        self.call('/info', {'url': VIDEO})
        self.call('/download', {'url': VIDEO, 'selection': 'mp4-240'})
        self.call('/download', {'url': VIDEO, 'selection': 'mp3-128'})
        self.assertEqual(len(self.lookups), 1)
        self.assertEqual(len(self.fetches), 2)

    def test_unknown_or_malformed_selections_are_refused(self):
        self.start()
        for selection in ('mp4-1080', '../x', 'bestvideo', '', None, 5):
            self.assertEqual(self.call('/download', {'url': VIDEO, 'selection': selection}).status_code, 400, selection)
        self.assertEqual(self.fetches, [])

    def test_a_youtube_block_is_passed_on_with_its_code(self):
        def blocked(url):
            raise YouTubeExtractionError('blocked', 'HTTP Error 429', url, code='youtube_server_blocked', status=503)
        self.start(lookup=blocked)
        reply = self.call('/info', {'url': VIDEO})
        self.assertEqual((reply.status_code, reply.json()['code']), (503, 'youtube_server_blocked'))

    def test_a_restricted_video_is_a_422_with_the_message(self):
        def restricted(url):
            raise ValueError('This YouTube video is restricted.')
        self.start(lookup=restricted)
        reply = self.call('/info', {'url': VIDEO})
        self.assertEqual((reply.status_code, reply.json()['error']), (422, 'This YouTube video is restricted.'))

    def test_an_unexpected_error_hides_its_details_and_cleans_up(self):
        def broken(post, asset, workdir):
            raise RuntimeError('C:\\secret\\path failed')
        self.start(fetch=broken)
        reply = self.call('/download', {'url': VIDEO, 'selection': 'mp4-240'})
        self.assertEqual(reply.status_code, 502)
        self.assertNotIn('secret', reply.text)
        self.assert_cleaned_up()

    def test_other_methods_and_paths_are_refused(self):
        self.start()
        self.assertEqual(requests.get(self.base + '/info', timeout=10).status_code, 405)
        self.assertEqual(self.call('/elsewhere', {'url': VIDEO}).status_code, 404)

    def test_downloads_beyond_the_parallel_limit_get_a_busy_reply(self):
        release = threading.Event()
        started = threading.Barrier(3)

        def slow(post, asset, workdir):
            started.wait(5)
            release.wait(10)
            path = os.path.join(workdir, 'youtube.mp4')
            open(path, 'wb').write(b'x')
            return path, '240p', 'video/mp4'
        self.start(fetch=slow)
        replies = []
        threads = [threading.Thread(target=lambda: replies.append(self.call('/download', {'url': VIDEO, 'selection': 'mp4-240'}).status_code))
                   for _ in range(2)]
        for thread in threads:
            thread.start()
        started.wait(5)
        busy = self.call('/download', {'url': VIDEO, 'selection': 'mp4-240'}).status_code
        release.set()
        for thread in threads:
            thread.join()
        self.assertEqual(busy, 503)
        self.assertEqual(sorted(replies), [200, 200])


if __name__ == '__main__':
    unittest.main()
