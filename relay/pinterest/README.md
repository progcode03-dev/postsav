# Pinterest page relay (Cloudflare Worker)

> **Status, 2026-12-08: does not work.** Deployed and tested: Pinterest answers Cloudflare Workers with its own "Pinterest - Forbidden" (403) page. Use the home relay in `../home/` instead. This Worker is kept as a reference for the relay protocol.

Pinterest returns an empty page shell to some hosting providers' connections (Render since late 2026), so PostSav cannot read the pin's structured data there. This Worker fetches the pin page from Cloudflare's network instead.

What it does and does not do:

- Accepts only `GET /pin/<digits>/` with the shared secret in the `X-Relay-Key` header. Every other path, method or query string is refused, so it is not an open proxy.
- Fetches only `https://www.pinterest.com/pin/<id>/`, following redirects only to Pinterest hosts over HTTPS.
- Returns Pinterest's status and page. A wrong key is `401`; Pinterest's own `401` is passed on as `403`.
- Does not relay images or videos. PostSav downloads those from `pinimg.com` itself.
- Runs on Cloudflare's free Workers plan.

## Deploy

```powershell
cd relay\pinterest
npx wrangler login
npx wrangler deploy
npx wrangler secret put RELAY_KEY
```

Use a random key of at least 32 characters made of letters, digits, `-` and `_`. For example, `python -c "import secrets; print(secrets.token_urlsafe(32))"` prints one.

## Connect PostSav

In the Render dashboard, open the web service, then Environment, and add two secret variables:

- `PINTEREST_RELAY_URL`: the Worker URL printed by `wrangler deploy`, for example `https://postsav-pinterest-relay.<account>.workers.dev`
- `PINTEREST_RELAY_KEY`: the same key given to `wrangler secret put RELAY_KEY`

Save, let Render redeploy, then check that `/readyz` shows `"pinterest_relay_configured": true` and that a pin lookup works. Never commit the key or place it in browser code.

A relay does not guarantee access. If Pinterest also withholds pins from Cloudflare, the site reports `pinterest_server_blocked` as before.
