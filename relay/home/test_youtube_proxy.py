"""Offline tests for the home YouTube proxy: run with python -m unittest test_youtube_proxy (in this folder)."""
import asyncio
import socket
import unittest

import youtube_proxy as proxy

USER, PASSWORD = 'postsav', 'p' * 43
AUTH = proxy.expected_authorization(USER, PASSWORD)


class HostTests(unittest.TestCase):
    def test_only_youtube_and_google_video_hosts_are_allowed(self):
        for host in ('www.youtube.com', 'youtube.com', 'rr3---sn-abc.googlevideo.com', 'i.ytimg.com', 'youtu.be', 'WWW.YOUTUBE.COM.'):
            self.assertTrue(proxy.host_allowed(host), host)
        for host in ('evil.test', 'youtube.com.evil.test', 'notyoutube.com', 'pinterest.com', '127.0.0.1', 'localhost', '', 'a..youtube.com'):
            self.assertFalse(proxy.host_allowed(host), host)


class ProxyServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connected = []

        async def resolver(host, port, type):
            address = '10.0.0.5' if host == 'internal.youtube.com' else '142.250.1.1'
            return [(socket.AF_INET, type, 6, '', (address, port))]

        async def connect(address, port):
            self.connected.append((address, port))
            upstream_reader = asyncio.StreamReader()
            upstream_reader.feed_data(b'hello from youtube')
            upstream_reader.feed_eof()

            class Writer:
                def write(self, data):
                    pass

                async def drain(self):
                    pass

                def close(self):
                    pass

            return upstream_reader, Writer()

        self.server = await asyncio.start_server(proxy.make_handler(USER, PASSWORD, resolver, connect), '127.0.0.1', 0, limit=proxy.HEADER_LIMIT)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def send(self, request):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write(request.encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        return data.decode('latin-1')

    async def test_authorized_connect_to_youtube_is_tunnelled(self):
        reply = await self.send(f'CONNECT www.youtube.com:443 HTTP/1.1\r\nHost: www.youtube.com:443\r\nProxy-Authorization: {AUTH}\r\n\r\n')
        self.assertTrue(reply.startswith('HTTP/1.1 200'))
        self.assertIn('hello from youtube', reply)
        self.assertEqual(self.connected, [('142.250.1.1', 443)])

    async def test_missing_or_wrong_credentials_get_407(self):
        for extra in ('', 'Proxy-Authorization: Basic d3Jvbmc6d3Jvbmc=\r\n'):
            reply = await self.send(f'CONNECT www.youtube.com:443 HTTP/1.1\r\n{extra}\r\n')
            self.assertTrue(reply.startswith('HTTP/1.1 407'), reply)
        self.assertEqual(self.connected, [])

    async def test_other_hosts_ports_methods_and_private_addresses_are_refused(self):
        cases = (('CONNECT evil.test:443', '403'), ('CONNECT www.youtube.com:80', '403'), ('CONNECT 127.0.0.1:443', '403'),
                 ('CONNECT internal.youtube.com:443', '403'), ('GET http://www.youtube.com/', '405'))
        for line, status in cases:
            reply = await self.send(f'{line} HTTP/1.1\r\nProxy-Authorization: {AUTH}\r\n\r\n')
            self.assertTrue(reply.startswith(f'HTTP/1.1 {status}'), (line, reply))
        self.assertEqual(self.connected, [])

    async def test_oversized_headers_are_dropped(self):
        reply = await self.send('CONNECT www.youtube.com:443 HTTP/1.1\r\nX: ' + 'a' * 20000 + '\r\n\r\n')
        self.assertEqual(reply, '')


if __name__ == '__main__':
    unittest.main()
