"""After `tailscale up` has signed in: publish both relays with Funnel, test them, and write RENDER_SETTINGS.txt.

    python finish_setup.py

Secrets are written only to RENDER_SETTINGS.txt (git-ignored), never printed.
"""
import json
import os
import subprocess
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
TAILSCALE = r'C:\Program Files\Tailscale\tailscale.exe' if os.name == 'nt' else 'tailscale'
TEST_PIN = '933230354043913635'


def tailscale(*args, timeout=120):
    try:
        result = subprocess.run([TAILSCALE, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        # `tailscale funnel` waits (forever) for Funnel to be enabled on the tailnet; show its enable link.
        parts = (error.stdout or '', error.stderr or '')
        return 1, ''.join(p.decode(errors='replace') if isinstance(p, bytes) else p for p in parts).strip()
    return result.returncode, (result.stdout + result.stderr).strip()


def load_env():
    values = {}
    with open(os.path.join(HERE, '.env'), encoding='utf-8') as handle:
        for line in handle:
            name, sep, value = line.strip().partition('=')
            if sep:
                values[name] = value
    return values


def main():
    code, out = tailscale('status', '--json')
    status = json.loads(out) if code == 0 and out.startswith('{') else {}
    if status.get('BackendState') != 'Running':
        sys.exit('Tailscale is not signed in yet. Run `tailscale up` (or open the Tailscale app) and sign in first.')
    host = status['Self']['DNSName'].rstrip('.')
    for args in (('funnel', '--bg', '--yes', '8787'), ('funnel', '--bg', '--yes', '--tls-terminated-tcp=8443', 'tcp://127.0.0.1:8788'),
                 ('funnel', '--bg', '--yes', '--https=10000', '8790')):
        code, out = tailscale(*args)
        if code != 0:
            print(out)
            sys.exit('Funnel could not be turned on. If a login.tailscale.com link is shown above, open it, allow Funnel, then run this again.')
    env = load_env()
    settings = {
        'PINTEREST_RELAY_URL': f'https://{host}',
        'PINTEREST_RELAY_KEY': env['RELAY_KEY'],
        'YOUTUBE_PROXY_URL': f"https://{env['YOUTUBE_PROXY_USER']}:{env['YOUTUBE_PROXY_PASSWORD']}@{host}:8443",
        'YOUTUBE_SERVICE_URL': f'https://{host}:10000',  # the key is PINTEREST_RELAY_KEY; when set, YouTube bypasses the proxy
    }
    path = os.path.join(HERE, 'RENDER_SETTINGS.txt')
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write('Add these on Render: web service > Environment > Add Environment Variable (mark as secret), then Save.\n\n')
        handle.writelines(f'{name}\n{value}\n\n' for name, value in settings.items())
    print(f'Funnel is on for https://{host} (Pinterest), {host}:8443 (YouTube proxy) and {host}:10000 (YouTube service).')
    print(f'Render values written to {path}')
    try:
        page = requests.get(f"{settings['PINTEREST_RELAY_URL']}/pin/{TEST_PIN}/", headers={'X-Relay-Key': env['RELAY_KEY']}, timeout=60)
        print('Pinterest relay test:', page.status_code, 'OK' if b'VideoObject' in page.content else 'page without pin data')
    except requests.RequestException as error:
        print('Pinterest relay test failed:', type(error).__name__)
    try:
        proxied = requests.get('https://www.youtube.com/robots.txt', proxies={'https': settings['YOUTUBE_PROXY_URL']}, timeout=60)
        print('YouTube proxy test:', proxied.status_code, 'OK' if proxied.ok else '')
    except requests.RequestException as error:
        print('YouTube proxy test failed:', type(error).__name__)
    try:
        started = time.monotonic()
        info = requests.post(f"{settings['YOUTUBE_SERVICE_URL']}/info", json={'url': 'https://www.youtube.com/watch?v=jNQXAC9IVRw'},
                             headers={'X-Relay-Key': env['RELAY_KEY']}, timeout=120)
        print(f'YouTube service test: {info.status_code} in {time.monotonic() - started:.1f}s', 'OK' if info.ok else '')
    except requests.RequestException as error:
        print('YouTube service test failed:', type(error).__name__)


if __name__ == '__main__':
    main()
