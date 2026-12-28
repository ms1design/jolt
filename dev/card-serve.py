#!/usr/bin/env python3
"""No-cache static server for the dev card bundle.

HA's ``/local`` static handler sends revalidate-able cache headers, so a
rebuilt ``jolt-ha-card.js`` can serve stale from the browser cache until the
resource URL's ``?v=`` bait changes. This server sends ``Cache-Control:
no-store`` — the browser refetches on every load, so dev card iterations are
plain 'build + reload', no version bumps, no container restarts.

Usage: python3 dev/card-serve.py [--port 8941] [--dir frontend/dist]

Point the lovelace resource at ``http://127.0.0.1:8941/jolt-ha-card.js`` once;
the resource entry never changes again.
"""

from __future__ import annotations

import argparse
import functools
import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

CACHE = "no-store, max-age=0"


class NoCacheHandler(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        # ES-module loads cross-origin (HA :8123 ← this server): the browser
        # demands CORS or the module never executes.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", CACHE)
        super().end_headers()

    def guess_type(self, path: str) -> str:  # noqa: D102
        if path.endswith(".js"):
            return "text/javascript"
        return super().guess_type(path)

    def log_message(self, fmt: str, *args: object) -> None:  # quieter dev loops
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8941)
    parser.add_argument("--dir", default="frontend/dist")
    args = parser.parse_args()
    handler = functools.partial(NoCacheHandler, directory=args.dir)
    server = ThreadingHTTPServer(("0.0.0.0", args.port), handler)
    print(f"card-serve: {args.dir} on :{args.port} (Cache-Control: {CACHE})")
    server.serve_forever()


if __name__ == "__main__":
    main()
