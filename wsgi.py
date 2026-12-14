"""Production WSGI entrypoint for Gunicorn."""

from app import app, initialize_model

initialize_model()
application = app
