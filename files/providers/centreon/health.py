"""Check actual Centreon Engine liveness through the deployed socket."""
import time


def healthcheck():
    from livestatus.client import request
    rows = request('GET status\nColumns: running last_alive')
    if not rows or any(not running or time.time() - alive > 120 for running, alive in rows):
        raise SystemExit(1)
