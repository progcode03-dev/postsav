// PostSav Pinterest page relay (Cloudflare Worker).
//
// Fetches one public pin page, https://www.pinterest.com/pin/<id>/, for callers that send the shared
// secret in X-Relay-Key. Nothing else is fetched: no other paths, hosts, query strings or methods, so the
// Worker cannot be used as an open proxy. Media files are not relayed; PostSav downloads them from pinimg.com.

const PIN_PATH = /^\/pin\/(\d{5,25})\/?$/;
// Same regional-host pattern as media_sources.PINTEREST_HOST; redirects must stay on Pinterest.
const PINTEREST_HOST = /^(?:(?:www|[a-z]{2})\.)?pinterest\.(?:com|co\.[a-z]{2}|com\.[a-z]{2}|[a-z]{2})$/;
const UPSTREAM_HEADERS = { 'User-Agent': 'Mozilla/5.0', 'Accept-Language': 'en-US,en;q=0.9' };

function text(body, status) {
  return new Response(body, { status, headers: { 'Content-Type': 'text/plain', 'Cache-Control': 'no-store' } });
}

function keyMatches(given, expected) {
  if (typeof given !== 'string' || typeof expected !== 'string' || expected.length < 32) {
    return false;
  }
  const a = new TextEncoder().encode(given);
  const b = new TextEncoder().encode(expected);
  return a.byteLength === b.byteLength && crypto.subtle.timingSafeEqual(a, b);
}

export default {
  async fetch(request, env) {
    if (request.method !== 'GET') {
      return text('Method not allowed', 405);
    }
    const url = new URL(request.url);
    const match = PIN_PATH.exec(url.pathname);
    if (!match || url.search) {
      return text('Not found', 404);
    }
    // 401 always means a wrong or missing key; an upstream 401 is reported as 403 below.
    if (!keyMatches(request.headers.get('X-Relay-Key'), env.RELAY_KEY)) {
      return text('Unauthorized', 401);
    }
    let target = new URL(`https://www.pinterest.com/pin/${match[1]}/`);
    for (let hop = 0; hop < 5; hop++) {
      const upstream = await fetch(target, { headers: UPSTREAM_HEADERS, redirect: 'manual' });
      if (upstream.status >= 300 && upstream.status < 400) {
        const location = upstream.headers.get('Location');
        const next = location ? new URL(location, target) : null;
        if (!next || next.protocol !== 'https:' || next.username || next.password || next.port
            || !PINTEREST_HOST.test(next.hostname)) {
          return text('Pinterest redirected somewhere unsupported', 502);
        }
        target = next;
        continue;
      }
      return new Response(upstream.body, {
        status: upstream.status === 401 ? 403 : upstream.status,
        headers: { 'Content-Type': upstream.headers.get('Content-Type') || 'text/html', 'Cache-Control': 'no-store' },
      });
    }
    return text('Too many redirects from Pinterest', 502);
  },
};
