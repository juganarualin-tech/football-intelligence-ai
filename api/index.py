import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DB_PATH", "/tmp/football_ai.db")

from app import app  # noqa: F401  Vercel ASGI entrypoint
