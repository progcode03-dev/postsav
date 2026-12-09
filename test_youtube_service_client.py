"""Tests for PostSav's client of the home YouTube service (YOUTUBE_SERVICE_URL)."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

import requests

import youtube_sources as ys

URL = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'
KEY = 'k' * 40
ENV = {'YOUTUBE_SERVICE_URL': 'https://home.example.ts.net:10000', 'PINTEREST_RELAY_KEY': KEY}


def service_post():
    return dict(platform='youtube', id='jNQXAC9IVRw', url=URL, title='Me at the zoo', uploader='jawed', warnings=['w'],
                assets=[dict(kind='video', source=URL, youtube=True, thumbnail='https://i.ytimg.com/vi/x/hq.jpg', label='x',
                             choices=[], youtube_options={'mp4-240': dict(format='18', extension='mp4', label='MP4 · 240p', estimated_bytes=1000),
                                                          'mp3-128': dict(format='140', extension='mp3', label='MP3 · 128 kbps', estimated_bytes=500)})])


def reply(status=200, payload=None, headers=None, body=b'', content=None):
    response = mock.MagicMock()
    response.status_code = status
    response.headers = headers or {}
    response.json.return_value = payload if payload is not None else {}
    response.iter_content.return_value = [body] if content is None else content
    response.__enter__.return_value = response
    return response


def with_env(**extra):
    return mock.patch.dict(os.environ, {**ENV, **extra}, clear=False)


class ConfigTests(unittest.TestCase):
    def test_unset_means_the_local_extractor_is_used(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(ys.service_config())

    def test_a_valid_setting_is_returned_without_the_trailing_slash(self):
        with with_env(YOUTUBE_SERVICE_URL='https://home.example.ts.net:10000/'):
            self.assertEqual(ys.service_config(), ('https://home.example.ts.net:10000', KEY))

    def test_a_dedicated_key_wins_over_the_pinterest_key(self):
        with with_env(YOUTUBE_SERVICE_KEY='s' * 40):
            self.assertEqual(ys.service_config()[1], 's' * 40)

    def test_unsafe_settings_are_rejected(self):
        for bad in ('http://home.example.ts.net', 'https://u:p@home.example.ts.net', 'https://home.example.ts.net/x',
                    'https://home.example.ts.net?a=1', 'https://', 'https://home.example.ts.net:0'):
            with with_env(YOUTUBE_SERVICE_URL=bad), self.assertRaises(ValueError, msg=bad):
                ys.service_config()
        with with_env(PINTEREST_RELAY_KEY='short'), self.assertRaises(ValueError):
            ys.service_config()


class LookupTests(unittest.TestCase):
    def lookup(self, response):
        with with_env(), mock.patch('requests.post', return_value=response) as post:
            try:
                return ys.youtube_post(URL, {}, 250 * 1024 * 1024, True), post
            except Exception as error:  # noqa: BLE001
                return error, post

    def test_one_request_with_the_key_returns_a_rebuilt_post(self):
        post, call = self.lookup(reply(payload=service_post()))
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args[0], 'https://home.example.ts.net:10000/info')
        self.assertEqual(call.call_args.kwargs['headers'], {'X-Relay-Key': KEY})
        self.assertFalse(call.call_args.kwargs['allow_redirects'])
        self.assertEqual((post['title'], post['id']), ('Me at the zoo', 'jNQXAC9IVRw'))
        self.assertEqual([c['id'] for c in post['assets'][0]['choices']], ['mp4-240', 'mp3-128'])
        self.assertNotIn('format', post['assets'][0]['youtube_options']['mp4-240'])  # selectors stay on the service

    def test_a_service_that_returns_another_video_is_rejected(self):
        payload = service_post()
        payload['id'] = 'AAAAAAAAAAA'
        error, _ = self.lookup(reply(payload=payload))
        self.assertIsInstance(error, ys.YouTubeExtractionError)

    def test_unexpected_format_ids_are_dropped_and_none_left_is_an_error(self):
        payload = service_post()
        payload['assets'][0]['youtube_options'] = {'bestvideo; rm': dict(label='x', estimated_bytes=1)}
        error, _ = self.lookup(reply(payload=payload))
        self.assertIsInstance(error, ys.YouTubeExtractionError)

    def test_a_youtube_block_keeps_its_code_and_status(self):
        error, _ = self.lookup(reply(503, dict(error='blocked', code='youtube_server_blocked', detail='HTTP Error 429')))
        self.assertEqual((error.code, error.status), ('youtube_server_blocked', 503))

    def test_a_restricted_video_is_a_plain_message(self):
        error, _ = self.lookup(reply(422, dict(error='This YouTube video is restricted.')))
        self.assertIsInstance(error, ValueError)
        self.assertEqual(str(error), 'This YouTube video is restricted.')

    def test_a_pc_that_is_off_is_reported_as_unavailable(self):
        with with_env(), mock.patch('requests.post', side_effect=requests.ConnectionError('refused')):
            with self.assertRaises(ys.YouTubeExtractionError) as caught:
                ys.youtube_post(URL, {}, 1, True)
        self.assertEqual((caught.exception.code, caught.exception.status), ('youtube_service_unavailable', 503))

    def test_a_rejected_key_is_reported_as_unavailable_not_as_the_visitors_fault(self):
        error, _ = self.lookup(reply(401, dict(error='Unauthorized')))
        self.assertEqual(error.code, 'youtube_service_unavailable')

    def test_local_extraction_is_used_when_no_service_is_configured(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(ys, 'local_youtube_post', return_value='local') as local:
            self.assertEqual(ys.youtube_post(URL, {}, 1, True), 'local')
        local.assert_called_once()


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.workdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.workdir, True)
        self.asset = dict(service_post()['assets'][0], selection='mp4-240')
        self.post = service_post()

    def download(self, response, selection='mp4-240'):
        asset = dict(self.asset, selection=selection)
        with with_env(), mock.patch('requests.post', return_value=response) as post:
            return ys.download_youtube(self.post, asset, self.workdir, {}, 1000, True), post

    def test_the_file_is_written_into_the_work_folder(self):
        headers = {'Content-Type': 'video/mp4', 'X-Quality': '240p', 'Content-Length': '5'}
        (path, quality, mime), call = self.download(reply(headers=headers, body=b'hello'))
        self.assertEqual((quality, mime, os.path.dirname(path)), ('240p', 'video/mp4', self.workdir))
        with open(path, 'rb') as handle:
            self.assertEqual(handle.read(), b'hello')
        self.assertEqual(call.call_args.kwargs['json'], {'url': URL, 'selection': 'mp4-240'})

    def test_an_mp3_keeps_its_type(self):
        headers = {'Content-Type': 'audio/mpeg', 'X-Quality': '128kbps'}
        (path, quality, mime), _ = self.download(reply(headers=headers, body=b'id3'), selection='mp3-128')
        self.assertEqual((os.path.basename(path), quality, mime), ('youtube.mp3', '128kbps', 'audio/mpeg'))

    def test_an_unoffered_selection_never_reaches_the_service(self):
        with with_env(), mock.patch('requests.post') as post, self.assertRaises(ValueError):
            ys.download_youtube(self.post, dict(self.asset, selection='mp4-2160'), self.workdir, {}, 1000, True)
        post.assert_not_called()

    def test_a_file_over_the_limit_is_cut_off(self):
        headers = {'Content-Type': 'video/mp4', 'X-Quality': '240p'}
        with self.assertRaises(ValueError):
            self.download(reply(headers=headers, content=[b'x' * 600, b'x' * 600]))

    def test_a_truncated_transfer_is_an_error(self):
        headers = {'Content-Type': 'video/mp4', 'X-Quality': '240p', 'Content-Length': '10'}
        with self.assertRaises(ys.YouTubeExtractionError):
            self.download(reply(headers=headers, body=b'short'))

    def test_a_response_with_the_wrong_type_is_refused(self):
        with self.assertRaises(ys.YouTubeExtractionError):
            self.download(reply(headers={'Content-Type': 'text/html', 'X-Quality': '240p'}, body=b'<html>'))


if __name__ == '__main__':
    unittest.main()
