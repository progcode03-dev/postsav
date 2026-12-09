# Home relays (Pinterest + YouTube)

Pinterest gives Render's connection an empty page, and refuses Cloudflare Workers outright (403, tested 2026-12-08). YouTube answers Render with 429/403. Both work from an ordinary home connection. These small programs let the deployed PostSav borrow that connection. The Pinterest relay and the proxy use only the Python standard library; the YouTube service also runs PostSav's own `youtube_sources.py` with yt-dlp, ffmpeg (from `imageio-ffmpeg`) and Node.js (`pip install -r requirements.txt`).

| Program | Local port | Used by PostSav as | What it allows |
|---|---|---|---|
| `pinterest_relay.py` | 127.0.0.1:8787 | `PINTEREST_RELAY_URL` + `PINTEREST_RELAY_KEY` | `GET /pin/<digits>/` with the key in `X-Relay-Key`; fetches only `www.pinterest.com/pin/<id>/`, gzip-compressed |
| `youtube_service.py` | 127.0.0.1:8790 | `YOUTUBE_SERVICE_URL` (key: `PINTEREST_RELAY_KEY`) | `POST /info` and `POST /download` with the key in `X-Relay-Key`; single YouTube video links only, offered formats only, up to 250 MB. **Recommended**: yt-dlp runs here, so a lookup takes about 5 s instead of about 45 s |
| `youtube_proxy.py` | 127.0.0.1:8788 | `YOUTUBE_PROXY_URL` | `CONNECT` to port 443 of YouTube/Google video hosts only, with Basic proxy credentials; traffic inside stays end-to-end encrypted |

All listen on localhost only. [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) publishes them over HTTPS with a stable `https://<machine>.<tailnet>.ts.net` name.

## Settings

`.env` in this folder (git-ignored) holds `RELAY_KEY`, `YOUTUBE_PROXY_USER` and `YOUTUBE_PROXY_PASSWORD`. Generate values with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

## Run

`run_relays.py` starts all three. A shortcut in the Windows Startup folder (`PostSav relays.lnk`) runs it with `pythonw.exe` at every logon, without a window. Logs: `logs/relays.log` (rotated, no keys or page contents).

## Publish with Tailscale Funnel

After signing in to Tailscale once, `python finish_setup.py` does all of this. It turns on the three Funnel ports (443, 8443 and 10000), tests them, and writes the four Render values to `RENDER_SETTINGS.txt` (git-ignored). By hand:

```powershell
tailscale up
tailscale funnel --bg 8787
tailscale funnel --bg --tls-terminated-tcp=8443 tcp://127.0.0.1:8788
tailscale funnel --bg --https=10000 8790
tailscale funnel status
```

The first `funnel` command may print a link to enable Funnel for the tailnet. The `--bg` settings persist across restarts, and Tailscale runs as a Windows service.

## Render settings

Add these as secret environment variables on the Render web service. `<host>` is the `*.ts.net` name shown by `tailscale funnel status`.

- `PINTEREST_RELAY_URL` = `https://<host>`
- `PINTEREST_RELAY_KEY` = the `RELAY_KEY` value
- `YOUTUBE_SERVICE_URL` = `https://<host>:10000` (the key is the `PINTEREST_RELAY_KEY` above; recommended)
- `YOUTUBE_PROXY_URL` = `https://<YOUTUBE_PROXY_USER>:<YOUTUBE_PROXY_PASSWORD>@<host>:8443` (the slower fallback; ignored while `YOUTUBE_SERVICE_URL` is set)

## Limits

- The PC must be on and logged in, with Tailscale connected.
- Every Pinterest lookup made by site visitors uses this home IP. Every YouTube lookup and download does too, and each finished video is uploaded to the site, so YouTube downloads use this connection's bandwidth (at most 2 downloads at once, 250 MB each). Finished files are deleted from `downloads/` right after sending.
- If Pinterest or YouTube rate-limit the home IP, the site reports it as before.

Tests: `python -m unittest test_pinterest_relay test_youtube_proxy test_youtube_service` in this folder.
