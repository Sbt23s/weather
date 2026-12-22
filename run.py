"""Entry point. Runs the Flask app with Waitress (falls back to Flask dev server)."""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    host = app.config["HOST"]
    port = app.config["PORT"]
    print(f"Starting AirGuard AQI server on http://{host}:{port}")
    if app.config["DEBUG"]:
        app.run(host=host, port=port, debug=True, use_reloader=False)
    else:
        try:
            from waitress import serve

            serve(app, host=host, port=port, threads=8)
        except ImportError:
            app.run(host=host, port=port, debug=False, threaded=True)
