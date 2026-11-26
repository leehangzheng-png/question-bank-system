"""Deployment readiness probe: bounded response, no redirects or body logging."""
from __future__ import annotations

import argparse
from http.client import HTTPException
import json
import sys
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8000/api/health')
    args = parser.parse_args(argv)
    try:
        # Local container checks must not inherit external proxy configuration.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(args.url, timeout=3) as response:
            if response.status != 200:
                raise ValueError('status')
            payload = response.read(65537)
            if len(payload) > 65536:
                raise ValueError('size')
        body = json.loads(payload)
        data = body.get('data') if isinstance(body, dict) else None
        if not (isinstance(data, dict) and type(body.get('code')) is int
                and body['code'] == 0 and data.get('database') == 'ok'
                and data.get('status') == 'ready'):
            raise ValueError('readiness')
    except (OSError, ValueError, urllib.error.URLError, HTTPException, RecursionError):
        print('Backend is not ready', file=sys.stderr)
        return 1
    print('Backend is ready')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
