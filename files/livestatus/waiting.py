"""Livestatus wait conditions consume opaque provider event tokens."""
import time

from .errors import QueryError


def object_row(parsed, snapshot):
    rows = snapshot.view(parsed.user)[parsed.table]
    if parsed.wait_object is None:
        return rows[0] if parsed.table == 'status' and rows else None
    name = parsed.wait_object
    if parsed.table == 'services':
        host, separator, service = name.partition(';' if ';' in name else ' ')
        return next((r for r in rows if separator and r['host_name'] == host and r['description'] == service), None)
    return next((r for r in rows if r['name'] == name), None)


def wait(provider, parsed, snapshot):
    if not parsed.wait_requested:
        return snapshot
    if parsed.wait_object is not None and object_row(parsed, snapshot) is None:
        raise QueryError('WaitObject does not exist or is not permitted', 452)
    deadline = time.monotonic() + parsed.wait_timeout if parsed.wait_timeout else None
    trigger = parsed.wait_trigger or 'all'
    initial = provider.event_token(trigger, snapshot)
    while True:
        row = object_row(parsed, snapshot)
        satisfied = not parsed.wait_conditions or (row is not None and all(
            condition(parsed.adjust_times(row)) for condition in parsed.wait_conditions))
        changed = provider.event_token(trigger, snapshot) != initial
        if satisfied and (parsed.wait_conditions or changed or not parsed.wait_trigger):
            return snapshot
        if deadline is not None and time.monotonic() >= deadline:
            return snapshot
        # Bounded, fresh snapshots; an unavailable source fails the request.
        time.sleep(min(0.25, max(0, deadline - time.monotonic())) if deadline else 0.25)
        snapshot = provider.refresh()
