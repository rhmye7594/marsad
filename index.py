"""Entry point for serverless hosts (Vercel detects ``app`` here).

The full application lives in ``app/main.py``; this module only re-exports it so
a platform that looks for ``index.py`` finds an ASGI application.
"""
from app.main import app  # noqa: F401
