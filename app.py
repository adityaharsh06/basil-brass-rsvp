"""Vercel entry point (Flask preset looks for `app` in app.py). Local: `flask --app app run`."""
from api.index import app  # noqa: F401
