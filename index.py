"""Vercel entrypoint: serves the FastAPI app defined in app/app.py."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "app"))

from app import app  # noqa: E402,F401  (app/app.py, found first because app/ leads sys.path)
