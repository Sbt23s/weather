"""Vercel serverless entry point: Vercel serves the WSGI object named `app`."""
from app import create_app

app = create_app()
