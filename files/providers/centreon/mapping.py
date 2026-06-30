"""Map Centreon rows to Livestatus tables, including joins and ACL-aware groups."""
import collections
import copy
import time

from .configuration import split
from livestatus.errors import SourceError


RENAMES = {'checked': 'has_been_checked', 'check_attempt': 'current_attempt',
           'active_checks': 'active_checks_enabled', 'passive_checks': 'accept_passive_checks',
           'notify': 'notifications_enabled', 'flap_detection': 'flap_detection_enabled',
           'flapping': 'is_flapping', 'percent_state_change': 'percent_state_change',
           'perfdata': 'perf_data', 'process_perfdata': 'process_performance_data',
           'notification_number': 'current_notification_number',
           'next_host_notification': 'next_notification'}
REQUIRED = {'hosts': {'host_id', 'name', 'instance_id', 'state', 'state_type', 'last_hard_state',
                      'checked', 'check_interval', 'last_check'},
            'services': {'host_id', 'service_id', 'description', 'state', 'state_type',
                         'last_hard_state', 'checked', 'check_interval', 'last_check'}}
RESOURCE_EXTRA = {'plugin_output': '', 'long_plugin_output': '', 'hard_state': 0,
                  'staleness': 0.0, 'groups': [], 'contacts': [], 'contact_groups': [],
                  'custom_variable_names': [], 'custom_variable_values': [],
                  'custom_variables': {}, 'comments': [], 'downtimes': [], 'business_impact': 0}
HOST_EXTRA = {'parents': [], 'childs': [], 'parent_dependencies': [], 'child_dependencies': [],
              'services': [], 'services_with_state': [], 'num_services': 0}
GROUP = {'name': '', 'alias': '', 'members': [], 'members_with_state': [], 'notes': '',
         'notes_url': '', 'action_url': '', 'num_hosts': 0, 'num_services': 0,
         'worst_host_state': 0, 'worst_service_state': 0}
CONTACT = {'name': '', 'alias': '', 'email': '', 'pager': '', 'groups': [], 'addresses': [],
           'host_notification_period': '', 'service_notification_period': '',
           'host_notifications_enabled': 0, 'service_notifications_enabled': 0,
           'custom_variable_names': [], 'custom_variable_values': []}
COMMENT = {'id': 0, 'host_name': '', 'service_description': '', 'author': '', 'comment': '',
           'entry_time': 0, 'entry_type': 0, 'expire_time': 0, 'expires': 0, 'persistent': 0,
           'source': 0, 'type': 0, 'is_service': 0}
DOWNTIME = {'id': 0, 'host_name': '', 'service_description': '', 'author': '', 'comment': '',
            'entry_time': 0, 'start_time': 0, 'end_time': 0, 'duration': 0, 'fixed': 0,
            'triggered_by': 0, 'type': 0, 'is_service': 0}


def default(sql_type):
    if any(word in sql_type for word in ('int', 'bit')):
        return 0
    if any(word in sql_type for word in ('double', 'float', 'decimal')):
        return 0.0
    return ''


def counts(row, hosts, services):
    row['num_hosts'], row['num_services'] = len(hosts), len(services)
    for values, kind, states in ((hosts, 'hosts', ('up', 'down', 'unreach')),
                                 (services, 'services', ('ok', 'warn', 'crit', 'unknown'))):
        row[f'num_{kind}_pending'] = sum(not item['has_been_checked'] for item in values)
        for code, name in enumerate(states):
            row[f'num_{kind}_{name}'] = sum(item['has_been_checked'] and item['state'] == code for item in values)
            row[f'num_{kind}_hard_{name}'] = sum(item['has_been_checked'] and item['hard_state'] == code for item in values)
        row[f'num_{kind}_pending'] = int(row[f'num_{kind}_pending'])
    row['worst_host_state'] = max((item['state'] for item in hosts if item['has_been_checked']), default=0)
    # Livestatus severity: OK < WARNING < UNKNOWN < CRITICAL.
    row['worst_service_state'] = max((item['state'] for item in services if item['has_been_checked']),
                                      key=lambda code: {0: 0, 1: 1, 3: 2, 2: 3}[code], default=0)
    row['worst_service_hard_state'] = max((item['hard_state'] for item in services if item['has_been_checked']),
                                           key=lambda code: {0: 0, 1: 1, 3: 2, 2: 3}[code], default=0)
    row['worst_host_hard_state'] = max((item['hard_state'] for item in hosts if item['has_been_checked']), default=0)
    for values, kind in ((hosts, 'hosts'), (services, 'services')):
        problems = [r for r in values if r['has_been_checked'] and r['state'] != 0]
        handled = sum(bool(r['acknowledged'] or r['scheduled_downtime_depth'] or
                          r.get('host_acknowledged') or r.get('host_scheduled_downtime_depth')) for r in problems)
        row[f'num_{kind}_handled_problems'] = handled
        row[f'num_{kind}_unhandled_problems'] = len(problems) - handled


class CentreonSnapshot:
    def __init__(self, raw, schema, config=None, now=None, auth_enabled=False, interval_length=60):
        self.raw, self.schema, self.config = raw, schema, config or {}
        self.auth_enabled = auth_enabled
        self.interval_length = interval_length
        self.now = time.time() if now is None else now
        for table, required in REQUIRED.items():
            if not required <= set(schema[table]):
                raise SourceError(f'Unsupported Centreon {table} schema')
        self.prototypes = {}
        self.tables = self.build()
        from .history import prototypes
        prototypes(self)
        self.tables['log'], self.tables['statehist'] = [], []
        self.catalog = {table: {key: 'list' if isinstance(value, list) else
                               'dict' if isinstance(value, dict) else
                               'float' if isinstance(value, float) else
                               'int' if isinstance(value, int) else 'string'
                               for key, value in prototype.items()}
                        for table, prototype in self.prototypes.items()}
        if config is None:
            for table in ('contacts', 'contactgroups', 'commands', 'timeperiods'):
                self.catalog.pop(table)
        self.catalog['columns'] = dict(table='string', name='string', type='string', description='string')
        self.tables['columns'] = [dict(table=table, name=key, type=kind,
                                      description=f'{table}.{key} (Centreon adapter)')
                                  for table, columns in self.catalog.items() for key, kind in columns.items()]

    def resource(self, item, table):
        prototype = {RENAMES.get(key, key): default(kind) for key, kind in self.schema[table].items()}
        prototype.pop('output', None)
        prototype.update(copy.deepcopy(RESOURCE_EXTRA))
        if table == 'hosts':
            prototype.update(copy.deepcopy(HOST_EXTRA))
        row = copy.deepcopy(prototype)
        for key, value in item.items():
            if key != 'output' and value is not None:
                row[RENAMES.get(key, key)] = value
        row['has_been_checked'] = int(bool(item.get('checked')) and item.get('state') in range(3 if table == 'hosts' else 4))
        if not row['has_been_checked']:
            row['state'] = 0
        row['hard_state'] = row['state'] if row.get('state_type') == 1 else row['last_hard_state']
        output = (item.get('output') or '').split('\n', 1)
        row['plugin_output'] = output[0]
        row['long_plugin_output'] = output[1].rstrip('\n') if len(output) > 1 else ''
        # Broker stores Engine time units; Livestatus exposes these intervals in minutes.
        for key in ('check_interval', 'retry_interval', 'notification_interval', 'first_notification_delay'):
            if key in row:
                row[key] = float(row[key] or 0) * self.interval_length / 60
        interval = float(row.get('check_interval') or 0) * 60
        row['staleness'] = max(0, (self.now - row['last_check']) / interval) if interval and row['has_been_checked'] else 0.0
        self.prototypes[table] = prototype
        return row

    def build(self):
        raw, config = self.raw, self.config
        tables = {}
        # Build prototypes even when the database currently has no objects.
        for table in ('hosts', 'services'):
            self.resource({}, table)
            tables[table] = [self.resource(item, table) for item in raw[table] if item.get('enabled')]
        hosts = {row['host_id']: row for row in tables['hosts']}
        services = {(row['host_id'], row['service_id']): row for row in tables['services']}
        tables['services'] = [row for row in tables['services'] if row['host_id'] in hosts]
        services = {(row['host_id'], row['service_id']): row for row in tables['services']}
        name_hosts = {row['name']: row for row in hosts.values()}
        for item in raw['hosts_hosts_parents']:
            child, parent = hosts.get(item['child_id']), hosts.get(item['parent_id'])
            if child is not None and parent is not None:
                child['parents'].append(parent['name'])
                parent['childs'].append(child['name'])
        for item in raw['hosts_hosts_dependencies']:
            child, parent = hosts.get(item['dependent_host_id']), hosts.get(item['host_id'])
            if child is not None and parent is not None:
                child['parent_dependencies'].append(parent['name'])
                parent['child_dependencies'].append(child['name'])
        for item in raw['services_services_dependencies']:
            child = services.get((item['dependent_host_id'], item['dependent_service_id']))
            parent = services.get((item['host_id'], item['service_id']))
            if child is not None and parent is not None:
                child.setdefault('parent_dependencies', []).append([hosts[parent['host_id']]['name'], parent['description']])
                parent.setdefault('child_dependencies', []).append([hosts[child['host_id']]['name'], child['description']])
        for row in tables['services']:
            row.setdefault('parent_dependencies', [])
            row.setdefault('child_dependencies', [])
        self.prototypes['services'].update(parent_dependencies=[], child_dependencies=[])
        for item in raw['customvariables']:
            sid = item.get('service_id')
            row = services.get((item['host_id'], sid)) if sid else hosts.get(item['host_id'])
            if row is not None:
                name = item['name'].lstrip('_')
                row['custom_variables'][name] = item.get('value') or ''
        for kind in ('host', 'service'):
            for item in config.get(kind, []):
                host = name_hosts.get(item.get('host_name'))
                if host is None:
                    continue
                row = host if kind == 'host' else next((r for r in tables['services']
                    if r['host_id'] == host['host_id'] and r['description'] == item.get('service_description')), None)
                if row is not None:
                    row['_contact_groups'] = split(item.get('contact_groups', ''))
                    row['_contacts'] = split(item.get('contacts', ''))
                    for key, value in item.items():
                        if key.startswith('_'):
                            row['custom_variables'].setdefault(key.lstrip('_'), value)
        for row in tables['hosts'] + tables['services']:
            variables = row['custom_variables']
            row['custom_variable_names'] = sorted(variables)
            row['custom_variable_values'] = [variables[key] for key in row['custom_variable_names']]
            value = variables.get('CRITICALITY', '0')
            row['business_impact'] = int(value) if str(value).isdigit() else 0
        severity = {item['severity_id']: item for item in raw['severities']}
        self.prototypes['hosts'].update(severity_level=0, severity_name='')
        self.prototypes['services'].update(severity_level=0, severity_name='')
        for row in tables['hosts'] + tables['services']:
            row.update(severity_level=0, severity_name='')
        for item in raw['resources']:
            level = severity.get(item.get('severity_id'))
            row = hosts.get(item['id']) if item['type'] == 1 else services.get((item['parent_id'], item['id']))
            if row is not None and level:
                row['severity_level'], row['severity_name'] = int(level['level']), level['name']
                if 'CRITICALITY' not in row['custom_variables']:
                    row['business_impact'] = row['severity_level']
        group_members = {}
        for item in config.get('contactgroup', []):
            group_members[item['contactgroup_name']] = split(item.get('members', ''))
        # Contact groups can include other groups; resolve without silent cycles.
        definitions = {item['contactgroup_name']: item for item in config.get('contactgroup', [])}
        def members(name, visited=()):
            if name in visited:
                raise SourceError('Cyclic Engine contact groups')
            names = set(group_members.get(name, []))
            for child in split(definitions.get(name, {}).get('contactgroup_members', '')):
                names.update(members(child, visited + (name,)))
            return sorted(names)
        group_members = {name: members(name) for name in definitions}
        tables['contacts'], tables['contactgroups'] = [], []
        self.prototypes['contacts'] = copy.deepcopy(CONTACT)
        self.prototypes['contactgroups'] = dict(name='', alias='', members=[])
        for item in config.get('contact', []):
            row = copy.deepcopy(CONTACT)
            row['name'] = item['contact_name']
            for key in row:
                if key in item and key not in ('name', 'groups', 'addresses', 'custom_variable_names', 'custom_variable_values'):
                    row[key] = int(item[key]) if isinstance(row[key], int) else item[key]
            row['groups'] = sorted(name for name, values in group_members.items() if row['name'] in values)
            row['addresses'] = [item.get(f'address{i}', '') for i in range(1, 7)]
            variables = {k.lstrip('_'): v for k, v in item.items() if k.startswith('_')}
            row['custom_variable_names'] = sorted(variables)
            row['custom_variable_values'] = [variables[k] for k in row['custom_variable_names']]
            tables['contacts'].append(row)
        for name, item in definitions.items():
            tables['contactgroups'].append(dict(name=name, alias=item.get('alias', name), members=group_members[name]))
        for row in tables['hosts'] + tables['services']:
            row['contact_groups'] = row.pop('_contact_groups', [])
            contacts = set(row.pop('_contacts', []))
            for group in row['contact_groups']:
                contacts.update(group_members.get(group, []))
            row['contacts'] = sorted(contacts)
        for table, prototype, field in (('commands', dict(name='', line=''), 'command'),
                                        ('timeperiods', dict(name='', alias='', exclude=[], include=[]), 'timeperiod')):
            self.prototypes[table] = prototype
            tables[table] = []
            for item in config.get(field, []):
                if table == 'commands':
                    row = dict(name=item['command_name'], line=item.get('command_line', ''))
                else:
                    row = dict(name=item['timeperiod_name'], alias=item.get('alias', ''),
                               exclude=split(item.get('exclude', '')), include=split(item.get('include', '')))
                    for day in ('sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'):
                        row[day] = item.get(day, '')
                        prototype[day] = ''
                tables[table].append(row)
        for table, prototype, text in (('comments', COMMENT, 'data'), ('downtimes', DOWNTIME, 'comment_data')):
            tables[table] = []
            self.prototypes[table] = {**copy.deepcopy(prototype),
                                     **{'host_' + k: copy.deepcopy(v) for k, v in self.prototypes['hosts'].items()},
                                     **{'service_' + k: copy.deepcopy(v) for k, v in self.prototypes['services'].items()}}
            for item in raw[table]:
                host = hosts.get(item['host_id'])
                service = services.get((item['host_id'], item.get('service_id')))
                if host is None or item.get('deletion_time') or (item.get('service_id') and service is None):
                    continue
                if table == 'comments' and item.get('expires') and (item.get('expire_time') or 0) < self.now:
                    continue
                if table == 'downtimes' and (item.get('cancelled') or (item.get('end_time') or 0) < self.now):
                    continue
                row = copy.deepcopy(self.prototypes[table])
                for key in prototype:
                    if key in item and item[key] is not None:
                        row[key] = item[key]
                native_id = int(item['internal_id'])
                poller = int(host['instance_id'])
                identifier = native_id if poller == 1 else (poller << 32) | native_id
                row.update(id=identifier, host_name=host['name'],
                           service_description=service['description'] if service else '',
                           author=item.get('author') or '', comment=item.get(text) or '',
                           is_service=int(service is not None))
                row['_host_id'], row['_service_id'] = item['host_id'], item.get('service_id') or 0
                row['_native_id'] = native_id
                if table == 'downtimes' and row['triggered_by'] and poller != 1:
                    row['triggered_by'] = (poller << 32) | row['triggered_by']
                for key, value in host.items():
                    row['host_' + key] = value
                if service:
                    for key, value in service.items():
                        row['service_' + key] = value
                tables[table].append(row)
                target = service if service else host
                target[table].append(row['id'])
        aliases = {item['hg_name']: item for item in raw['hostgroup']}
        hgroups = {}
        for item in raw['hostgroups']:
            detail = aliases.get(item['name'], {})
            hgroups[item['hostgroup_id']] = dict(name=item['name'], alias=detail.get('hg_alias') or item['name'],
                                                notes=detail.get('hg_notes') or '', notes_url=detail.get('hg_notes_url') or '',
                                                action_url=detail.get('hg_action_url') or '')
        aliases = {item['sg_name']: item.get('sg_alias') or item['sg_name'] for item in raw['servicegroup']}
        sgroups = {item['servicegroup_id']: dict(name=item['name'], alias=aliases.get(item['name'], item['name'])) for item in raw['servicegroups']}
        for item in raw['hosts_hostgroups']:
            if item['host_id'] in hosts and item['hostgroup_id'] in hgroups:
                hosts[item['host_id']]['groups'].append(hgroups[item['hostgroup_id']]['name'])
        for item in raw['services_servicegroups']:
            if (item['host_id'], item['service_id']) in services and item['servicegroup_id'] in sgroups:
                services[(item['host_id'], item['service_id'])]['groups'].append(sgroups[item['servicegroup_id']]['name'])
        tables['hostgroups'], tables['servicegroups'] = list(hgroups.values()), list(sgroups.values())
        self.compose(tables)
        self.prototypes['status'] = {**{key: default(value) for key, value in self.schema['instances'].items()},
                                     'program_start': 0, 'nagios_version': '', 'livestatus_version': '',
                                     'num_hosts': 0, 'num_services': 0, 'enable_notifications': 0,
                                     'execute_host_checks': 0, 'execute_service_checks': 0,
                                     'accept_passive_host_checks': 0, 'accept_passive_service_checks': 0}
        tables['status'] = []
        for item in raw['instances']:
            if item.get('deleted'):
                continue
            row = copy.deepcopy(self.prototypes['status'])
            row.update({key: value for key, value in item.items() if value is not None})
            row.update(program_start=item.get('start_time') or 0, nagios_version=item.get('version') or '',
                       livestatus_version='centreon-python-1.0',
                       num_hosts=sum(host['instance_id'] == item['instance_id'] for host in hosts.values()),
                       num_services=sum(hosts[s['host_id']]['instance_id'] == item['instance_id'] for s in services.values()))
            for dest, source in (('enable_notifications', 'notifications'), ('execute_host_checks', 'active_host_checks'),
                                 ('execute_service_checks', 'active_service_checks'),
                                 ('accept_passive_host_checks', 'passive_host_checks'),
                                 ('accept_passive_service_checks', 'passive_service_checks')):
                row[dest] = int(item.get(source) or 0)
            tables['status'].append(row)
        return tables

    def compose(self, tables):
        hosts, services = tables['hosts'], tables['services']
        by_id = {row['host_id']: row for row in hosts}
        by_host = collections.defaultdict(list)
        for service in services:
            by_host[service['host_id']].append(service)
        for host in hosts:
            own = by_host[host['host_id']]
            host['services'] = sorted(row['description'] for row in own)
            host['services_with_state'] = [[row['description'], row['state'], row['has_been_checked']] for row in own]
            counts(host, [], own)
        self.prototypes['hosts'].update({key: copy.deepcopy(value) for key, value in counts_prototype().items()})
        for service in services:
            for key, value in by_id[service['host_id']].items():
                service['host_' + key] = value
        self.prototypes['services'].update({'host_' + key: copy.deepcopy(value) for key, value in self.prototypes['hosts'].items()})
        self.prototypes['services']['host_groups'] = []
        for table, kind in (('hostgroups', 'hosts'), ('servicegroups', 'services')):
            self.prototypes[table] = {**copy.deepcopy(GROUP), **counts_prototype()}
            for index, group in enumerate(tables[table]):
                row = {**copy.deepcopy(self.prototypes[table]), **group}
                selected = [item for item in tables[kind] if row['name'] in item['groups']]
                if kind == 'hosts':
                    selected_hosts = selected
                    ids = {item['host_id'] for item in selected}
                    selected_services = [item for item in services if item['host_id'] in ids]
                    row['members'] = sorted(item['name'] for item in selected)
                    row['members_with_state'] = [[item['name'], item['state'], item['has_been_checked']] for item in selected]
                else:
                    selected_services = selected
                    ids = {item['host_id'] for item in selected}
                    selected_hosts = [item for item in hosts if item['host_id'] in ids]
                    row['members'] = sorted([item['host_name'], item['description']] for item in selected)
                    row['members_with_state'] = [[item['host_name'], item['description'], item['state'], item['has_been_checked']] for item in selected]
                counts(row, selected_hosts, selected_services)
                tables[table][index] = row
        for target, base, group_table, prefix in (('hostsbygroup', 'hosts', 'hostgroups', 'hostgroup'),
                                                 ('servicesbyhostgroup', 'services', 'hostgroups', 'hostgroup'),
                                                 ('servicesbygroup', 'services', 'servicegroups', 'servicegroup')):
            groups = {row['name']: row for row in tables[group_table]}
            extra = {prefix + '_' + key: copy.deepcopy(value) for key, value in self.prototypes[group_table].items()}
            self.prototypes[target] = {**self.prototypes[base], **extra}
            tables[target] = []
            for row in tables[base]:
                names = row['host_groups'] if target == 'servicesbyhostgroup' else row['groups']
                for name in sorted(set(names)):
                    if name in groups:
                        tables[target].append({**row, **{prefix + '_' + key: value for key, value in groups[name].items()}})
        by_service = {(row['host_id'], row['service_id']): row for row in services}
        for table in ('comments', 'downtimes'):
            if table not in tables:
                continue
            self.prototypes[table].update({'host_' + key: copy.deepcopy(value) for key, value in self.prototypes['hosts'].items()})
            self.prototypes[table].update({'service_' + key: copy.deepcopy(value) for key, value in self.prototypes['services'].items()})
            for row in tables[table]:
                for prefix, joined in (('host', by_id.get(row['_host_id'])),
                                        ('service', by_service.get((row['_host_id'], row['_service_id'])))):
                    if joined:
                        row.update({prefix + '_' + key: value for key, value in joined.items()})

    def view(self, user=None):
        from .authorization import view
        return view(self, user)


def counts_prototype():
    row = {}
    counts(row, [], [])
    return row
