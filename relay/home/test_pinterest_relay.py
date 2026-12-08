"""Offline tests for the home Pinterest relay: run with python -m unittest test_pinterest_relay (in this folder)."""
import gzip
import http.client
import threading
import unittest
import urllib.error
from email.message import Message
from http.server import ThreadingHTTPServer

import pinterest_relay as relay

KEY = 'k' * 43
PIN = '933230354043913635'


def headers(**values):
    message = Message()
    for name, value in values.items():
        message[name.replace('_', '-')] = value
    return message


class FakeResponse:
    def __init__(self, status, body=b'', **extra):
        self.status, self.body, self.headers = status, body, headers(**extra)

    def read(self, limit):
        return self.body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, *responses):
        self.responses, self.urls = list(responses), []

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        response = self.responses.pop(0)
        if response.status >= 300:
            raise urllib.error.HTTPError(request.full_url, response.status, 'x', response.headers, None) if response.status >= 400 else _redirect(response)
        return response


def _redirect(response):
    error = urllib.error.HTTPError('u', response.status, 'x', response.headers, None)
    error.read = lambda limit=-1: b''
    return error


class FetchTests(unittest.TestCase):
    def test_follows_pinterest_redirects_only(self):
        opener = FakeOpener(FakeResponse(302, Location='https://in.pinterest.com/pin/1/'), FakeResponse(200, b'page', Content_Type='text/html'))
        self.assertEqual(relay.fetch_pin_page(PIN, opener), (200, 'text/html', b'page'))
        self.assertEqual(opener.urls, [f'https://www.pinterest.com/pin/{PIN}/', 'https://in.pinterest.com/pin/1/'])
        for target in ('https://evil.test/', 'http://www.pinterest.com/x', 'https://pinterest.com.evil.test/', 'https://u:p@www.pinterest.com/'):
            opener = FakeOpener(FakeResponse(301, Location=target))
            self.assertEqual(relay.fetch_pin_page(PIN, opener)[0], 502, target)

    def test_upstream_401_becomes_403_and_size_is_limited(self):
        self.assertEqual(relay.fetch_pin_page(PIN, FakeOpener(FakeResponse(401)))[0], 403)
        self.assertEqual(relay.fetch_pin_page(PIN, FakeOpener(FakeResponse(429)))[0], 429)
        huge = FakeResponse(200, b'x' * (relay.MAX_PAGE + 1))
        self.assertEqual(relay.fetch_pin_page(PIN, FakeOpener(huge))[0], 502)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def fake_fetch(pin_id):
            self.calls.append(pin_id)
            return 200, 'text/html', b'<html>' + b'x' * 5000 + b'</html>'

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), relay.make_handler(KEY, fake_fetch))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method='GET', **extra):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1], timeout=5)
        connection.request(method, path, headers={k.replace('_', '-'): v for k, v in extra.items()})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response, body

    def test_only_keyed_pin_requests_reach_pinterest(self):
        for path, expected in ((f'/pin/{PIN}/', 401), ('/', 404), ('/pin/1/', 404), (f'/pin/{PIN}/?x=1', 404), ('/https://evil.test/', 404)):
            self.assertEqual(self.request(path)[0].status, expected, path)
        self.assertEqual(self.request(f'/pin/{PIN}/', X_Relay_Key='w' * 43)[0].status, 401)
        self.assertEqual(self.request(f'/pin/{PIN}/', 'POST', X_Relay_Key=KEY)[0].status, 405)
        self.assertEqual(self.calls, [])

    def test_keyed_request_returns_the_page_gzipped_when_accepted(self):
        response, body = self.request(f'/pin/{PIN}/', X_Relay_Key=KEY, Accept_Encoding='gzip')
        self.assertEqual((response.status, response.getheader('Content-Encoding')), (200, 'gzip'))
        self.assertTrue(gzip.decompress(body).startswith(b'<html>'))
        response, body = self.request(f'/pin/{PIN}/', X_Relay_Key=KEY)
        self.assertIsNone(response.getheader('Content-Encoding'))
        self.assertEqual(self.calls, [PIN, PIN])


class KeyTests(unittest.TestCase):
    def test_invalid_keys_stop_startup(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {'RELAY_KEY': 'short'}):
            with self.assertRaises(SystemExit):
                relay.read_key('missing.env')
        with patch.dict(os.environ, {'RELAY_KEY': KEY}):
            self.assertEqual(relay.read_key('missing.env'), KEY)


if __name__ == '__main__':
    unittest.main()
