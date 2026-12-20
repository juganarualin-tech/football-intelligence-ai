import os
import sys
from urllib.parse import parse_qsl, urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DB_PATH", "/tmp/football_ai.db")

from app import app as _fastapi_app


class _PathRewrite:
    """Restore the original path lost by the Vercel rewrite.

    vercel.json rewrites /(.*) to /api/index.py?__vercel_path=$1, so the
    ASGI scope path would otherwise always be /api/index.py and FastAPI
    would 404 every route.
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            params = parse_qsl(scope.get("query_string", b"").decode(), keep_blank_values=True)
            path = None
            kept = []
            for key, value in params:
                if key == "__vercel_path" and path is None:
                    path = value
                else:
                    kept.append((key, value))
            if path is not None:
                scope = dict(scope)
                scope["path"] = "/" + path.lstrip("/")
                scope["raw_path"] = scope["path"].encode()
                scope["query_string"] = urlencode(kept).encode()
        await self.inner(scope, receive, send)


app = _PathRewrite(_fastapi_app)
