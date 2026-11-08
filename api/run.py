"""Vercel serverless endpoint: runs one trading step (demo unless BYBIT_ENV=live). Triggered by Vercel Cron."""
import contextlib
import io
import os
import sys
from http.server import BaseHTTPRequestHandler

sys.path.append(os.path.join(os.path.dirname(__file__), ".."))
import trading_bot  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Vercel Cron sends "Authorization: Bearer <CRON_SECRET>". Reject everyone else.
        secret = os.environ.get("CRON_SECRET")
        if not secret or self.headers.get("Authorization") != f"Bearer {secret}":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b"unauthorized")
            return

        symbol = os.environ.get("SYMBOL", "BTCUSDT").upper()
        env = os.environ.get("BYBIT_ENV", "demo").lower()
        buf, status = io.StringIO(), 200
        with contextlib.redirect_stdout(buf):
            try:
                if env not in ("demo", "live"):
                    raise ValueError("BYBIT_ENV must be 'demo' or 'live'")
                if env == "live" and os.environ.get("CONFIRM_LIVE") != "YES":
                    raise ValueError("Live mode needs CONFIRM_LIVE=YES")
                trading_bot.live_step(symbol, trading_bot.Config(), env=env)
            except BaseException as e:  # includes SystemExit
                print(f"ERROR: {e}")
                status = 500
        out = buf.getvalue()
        print(out)  # shows up in Vercel logs
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(out.encode())

    def log_message(self, *args):  # keep logs clean
        pass
