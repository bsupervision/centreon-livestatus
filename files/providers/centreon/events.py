"""Centreon change tokens for Livestatus wait triggers."""
import json


def event_token(snapshot, trigger, repository):
    tables = snapshot.tables
    resources = tables['hosts'] + tables['services']
    checks = [(r['host_id'], r.get('service_id', 0), r['last_check']) for r in resources]
    states = [(r['host_id'], r.get('service_id', 0), r['state'], r['hard_state']) for r in resources]
    program = [{k: v for k, v in r.items() if k not in ('last_alive', 'last_command_check')}
               for r in tables['status']]
    events = {'check': checks, 'state': states, 'program': program,
              'comment': tables['comments'], 'downtime': tables['downtimes'],
              'log': snapshot.raw.get('log_cursor', 0),
              'command': repository.command_generation}
    return json.dumps(events if trigger == 'all' else events[trigger], sort_keys=True, default=str)
