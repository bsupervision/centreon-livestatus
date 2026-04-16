"""Broker SQL logs mapped to Livestatus log entries and chronological state intervals.

History is loaded only on demand. State intervals start with UNMONITORED until
the retained log establishes a state; current states never fill missing history.
"""
import copy
import re

LOG = dict(time=0, lineno=0, **{'class': 0}, message='', type='', options='',
           comment='', plugin_output='', state=-1, state_type='', state_info='',
           attempt=0, service_description='', host_name='', contact_name='', command_name='')
STATE = dict(time=0, lineno=0, **{'from': 0}, until=0, duration=0, duration_part=0.0,
             state=-1, host_down=0, in_downtime=0, in_host_downtime=0, is_flapping=0,
             host_name='', service_description='', log_output='', long_log_output='',
             debug_info='')
for _name in ('ok', 'warning', 'critical', 'unknown', 'unmonitored'):
    STATE['duration_' + _name] = 0
    STATE['duration_part_' + _name] = 0.0

STRUCTURED = {0: 'SERVICE ALERT', 1: 'HOST ALERT', 2: 'SERVICE NOTIFICATION',
              3: 'HOST NOTIFICATION', 8: 'INITIAL SERVICE STATE', 9: 'INITIAL HOST STATE',
              10: 'SERVICE ACKNOWLEDGE ALERT', 11: 'HOST ACKNOWLEDGE ALERT',
              12: 'SERVICE EVENT HANDLER', 13: 'HOST EVENT HANDLER',
              14: 'GLOBAL SERVICE EVENT HANDLER', 15: 'GLOBAL HOST EVENT HANDLER'}
SERVICE_STATES = ('OK', 'WARNING', 'CRITICAL', 'UNKNOWN')
HOST_STATES = ('UP', 'DOWN', 'UNREACHABLE')


def prototypes(snapshot):
    joined = {**{'current_host_' + k: copy.deepcopy(v) for k, v in snapshot.prototypes['hosts'].items()},
              **{'current_service_' + k: copy.deepcopy(v) for k, v in snapshot.prototypes['services'].items()}}
    snapshot.prototypes['log'] = {**LOG, **joined,
        **{'current_contact_' + k: copy.deepcopy(v) for k, v in snapshot.prototypes['contacts'].items()},
        **{'current_command_' + k: copy.deepcopy(v) for k, v in snapshot.prototypes['commands'].items()}}
    snapshot.prototypes['statehist'] = {**STATE, **joined}


def log_row(item):
    row = dict(LOG)
    row.update(time=int(item.get('ctime') or 0), lineno=int(item.get('log_id') or 0),
               host_name=item.get('host_name') or '', service_description=item.get('service_description') or '')
    kind = int(item.get('msg_type') or 0)
    output = item.get('output') or ''
    row.update(state=int(item.get('status') or 0), attempt=int(item.get('retry') or 0),
               contact_name=item.get('notification_contact') or '',
               command_name=item.get('notification_cmd') or '')
    if kind in STRUCTURED:
        row['type'] = STRUCTURED[kind]
        fields = [row['host_name']] + ([row['service_description']] if row['type'].startswith(('SERVICE', 'INITIAL SERVICE', 'GLOBAL SERVICE')) else [])
        codes = SERVICE_STATES if row['service_description'] else HOST_STATES
        state = codes[row['state']] if row['state'] in range(len(codes)) else 'PENDING'
        if kind in (0, 1, 8, 9):
            row.update(state_type='HARD' if item.get('type') else 'SOFT', plugin_output=output)
            fields += [state, row['state_type'], str(row['attempt']), output]
            row['class'] = 6 if kind in (8, 9) else 1
        elif kind in (2, 3):
            row['class'], row['plugin_output'] = 3, output
            fields = [row['contact_name']] + fields + [state, row['command_name'], output]
        elif kind in (10, 11):
            row['class'], row['comment'] = 1, output
            fields += [state, row['contact_name'], output]
        else:
            row['class'], row['plugin_output'] = 8, output
            fields += [state, 'HARD' if item.get('type') else 'SOFT', str(row['attempt']), row['command_name'], output]
        row['options'] = ';'.join(fields)
        row['message'] = row['type'] + ': ' + row['options']
    else:
        message = re.sub(r'^\[\d+\]\s*', '', output)
        prefix, separator, options = message.partition(':')
        row.update(message=message, type=prefix if separator else '', options=options.strip() if separator else '')
        if prefix == 'EXTERNAL COMMAND':
            row['class'], row['command_name'] = 5, row['options'].split(';', 1)[0]
        elif prefix.startswith('PASSIVE '):
            row['class'] = 4
        elif prefix.startswith(('HOST DOWNTIME ALERT', 'SERVICE DOWNTIME ALERT', 'HOST FLAPPING ALERT', 'SERVICE FLAPPING ALERT')):
            row['class'] = 1
        elif any(word in message.lower() for word in ('starting', 'shutdown', 'restarting', 'bailing out')):
            row['class'] = 2
        else:
            row['class'] = 0
        fields = row['options'].split(';')
        if prefix.startswith(('HOST ', 'SERVICE ', 'PASSIVE HOST', 'PASSIVE SERVICE')) and fields:
            row['host_name'] = fields.pop(0)
            if 'SERVICE' in prefix and fields:
                row['service_description'] = fields.pop(0)
            if fields:
                row['state_type'] = fields.pop(0)
            row['comment'] = ';'.join(fields)
        elif prefix == 'EXTERNAL COMMAND' and len(fields) > 1:
            command = fields[0]
            if any(token in command for token in ('SVC', 'HOST', 'SERVICE')) and not any(
                    token in command for token in ('GROUP', 'DEL_', 'START_', 'STOP_')):
                row['host_name'] = fields[1]
                if any(token in command for token in ('SVC', 'SERVICE')) and len(fields) > 2:
                    row['service_description'] = fields[2]
    return row


def join(row, snapshot):
    host = next((r for r in snapshot.tables['hosts'] if r['name'] == row['host_name']), None)
    service = next((r for r in snapshot.tables['services'] if r['host_name'] == row['host_name']
                    and r['description'] == row['service_description']), None)
    for prefix, joined in (('current_host', host), ('current_service', service)):
        if joined:
            row.update({prefix + '_' + k: v for k, v in joined.items() if not k.startswith('_')})


def load(snapshot, items, parsed):
    result = copy.copy(snapshot)
    result.tables = dict(snapshot.tables)
    result.tables['log'] = []
    logs = sorted((log_row(item) for item in items), key=lambda r: (r['time'], r['lineno']))
    for entry in logs:
        row = {**copy.deepcopy(snapshot.prototypes['log']), **entry}
        join(row, snapshot)
        for table, prefix, key in (('contacts', 'current_contact_', 'contact_name'),
                                   ('commands', 'current_command_', 'command_name')):
            match = next((r for r in snapshot.tables[table] if r['name'] == row[key]), None)
            if match:
                row.update({prefix + k: v for k, v in match.items()})
        result.tables['log'].append(row)
    result.tables['statehist'] = intervals(snapshot, logs, parsed) if parsed.table == 'statehist' else []
    return result


def bounds(parsed, now):
    lower, upper = 0, int(now)
    if parsed.simple_filters:
        for expression in parsed.filter_expressions:
            fields = expression.split()
            if len(fields) == 3 and fields[0] == 'time':
                try:
                    timestamp = int(fields[2]) - parsed.time_offset
                except ValueError:
                    continue
                if fields[1] in ('>=', '>'):
                    lower = max(lower, timestamp + (fields[1] == '>'))
                elif fields[1] in ('<=', '<'):
                    upper = min(upper, timestamp - (fields[1] == '<'))
    return lower, upper


def intervals(snapshot, logs, parsed):
    lower, upper = bounds(parsed, snapshot.now)
    if upper <= lower or not logs:
        return []
    # Retention establishes the earliest point for which this source has facts.
    lower = max(lower, logs[0]['time'])
    resources = [(r['name'], '') for r in snapshot.tables['hosts']] + [
        (r['host_name'], r['description']) for r in snapshot.tables['services']]
    state = {key: dict(STATE, host_name=key[0], service_description=key[1], **{'from': lower}) for key in resources}
    result = []

    def emit(key, end):
        previous = state[key]
        start, end = max(lower, previous['from']), min(upper, end)
        if end <= start:
            return
        row = {**copy.deepcopy(snapshot.prototypes['statehist']), **previous}
        row.update(time=start, until=end, duration=end-start, duration_part=(end-start)/(upper-lower))
        row['from'] = start
        for code, name in ((0, 'ok'), (1, 'warning'), (2, 'critical'), (3, 'unknown'), (-1, 'unmonitored')):
            row['duration_' + name] = row['duration'] if row['state'] == code else 0
            row['duration_part_' + name] = row['duration_part'] if row['state'] == code else 0.0
        join(row, snapshot)
        result.append(row)

    for entry in logs:
        if entry['time'] > upper:
            break
        key = (entry['host_name'], entry['service_description'])
        updates = {}
        if entry['type'] in ('HOST ALERT', 'SERVICE ALERT', 'INITIAL HOST STATE', 'INITIAL SERVICE STATE',
                             'CURRENT HOST STATE', 'CURRENT SERVICE STATE'):
            updates['state'] = entry['state']
            if not key[1]:
                updates['host_down'] = int(entry['state'] > 0)
        elif 'DOWNTIME ALERT' in entry['type']:
            current = state.get(key, {}).get('_downtime_depth', 0)
            updates['_downtime_depth'] = max(0, current + (1 if entry['state_type'].startswith('STARTED') else -1))
            updates['in_downtime'] = int(updates['_downtime_depth'] > 0)
            if not key[1]:
                updates['in_host_downtime'] = updates['in_downtime']
        elif 'FLAPPING ALERT' in entry['type']:
            updates['is_flapping'] = int(entry['state_type'].startswith('STARTED'))
        elif entry['class'] == 2:
            # A stopped core is unmonitored until fresh initial/current states.
            if any(word in entry['message'].lower() for word in ('shutdown', 'shutting down', 'bailing out')):
                for resource in state:
                    emit(resource, entry['time'])
                    state[resource].update(state=-1, **{'from': entry['time']})
            continue
        if key not in state or not updates:
            continue
        changed = any(state[key].get(k) != v for k, v in updates.items())
        if changed:
            emit(key, entry['time'])
            state[key].update(updates, lineno=entry['lineno'], log_output=entry['plugin_output'],
                              long_log_output=entry['message'], **{'from': entry['time']})
        # Host changes split every service interval: historical host context must
        # follow the host at that time rather than today's joined runtime state.
        if not key[1] and changed:
            for resource in state:
                if resource[0] == key[0] and resource[1]:
                    emit(resource, entry['time'])
                    state[resource].update(host_down=int(state[key]['state'] > 0),
                                          in_host_downtime=state[key]['in_downtime'], **{'from': entry['time']})
    for key in state:
        emit(key, upper)
    # `time` restrictions define the history window, not just event start times.
    return sorted(result, key=lambda r: (r['from'], r['host_name'], r['service_description']))
