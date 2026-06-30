"""Centreon web ACLs and effective monitoring-contact authorization."""
import copy

from livestatus.errors import QueryError


def view(snapshot, user=None):
    if user is None:
        return snapshot.tables
    if not snapshot.auth_enabled:
        raise QueryError('AuthUser requires CENTREON_AUTH_ENABLED=1', 403)
    matched = [row for row in snapshot.raw['users'] if user == row['contact_alias']]
    if not matched:
        matched = [row for row in snapshot.raw['users'] if user == row['contact_name']]
    users = [row for row in matched if str(row['contact_activate']) == '1']
    if any(str(row['contact_admin']) == '1' for row in users):
        return snapshot.tables
    allowed_hosts, allowed_services = set(), set()
    contact_names = {user} | {r['contact_name'] for r in users}
    web_users = [row for row in users if str(row.get('contact_oreon', 1)) == '1']
    if web_users:
        ids = {row['contact_id'] for row in web_users}
        cgroups = {row['contactgroup_cg_id'] for row in snapshot.raw['contactgroup_contact_relation'] if row['contact_contact_id'] in ids}
        groups = {row['acl_group_id'] for row in snapshot.raw['acl_group_contacts_relations'] if row['contact_contact_id'] in ids}
        groups.update(row['acl_group_id'] for row in snapshot.raw['acl_group_contactgroups_relations'] if row['cg_cg_id'] in cgroups)
        groups.update(row['acl_group_id'] for row in snapshot.raw['acl_groups'] if row.get('all_contacts') or (cgroups and row.get('all_contact_groups')))
        active = {row['acl_group_id'] for row in snapshot.raw['acl_groups'] if str(row['acl_group_activate']) == '1'}
        for row in snapshot.raw['centreon_acl']:
            if row['group_id'] in groups & active:
                if row['service_id']:
                    allowed_services.add((row['host_id'], row['service_id']))
                else:
                    allowed_hosts.add(row['host_id'])
    elif not matched or users:
        # Native monitoring-contact semantics when no Centreon web user exists.
        allowed_hosts = {row['host_id'] for row in snapshot.tables['hosts'] if contact_names.intersection(row['contacts'])}
        allowed_services = {(row['host_id'], row['service_id']) for row in snapshot.tables['services']
                            if contact_names.intersection(row['contacts']) or row['host_id'] in allowed_hosts}
    # A permitted service needs its host to build joins; hide its other services.
    allowed_hosts.update(host_id for host_id, _ in allowed_services)
    tables = copy.deepcopy(snapshot.tables)
    tables['hosts'] = [row for row in tables['hosts'] if row['host_id'] in allowed_hosts]
    tables['services'] = [row for row in tables['services'] if (row['host_id'], row['service_id']) in allowed_services]
    names = {row['name'] for row in tables['hosts']}
    for row in tables['hosts']:
        for key in ('parents', 'childs', 'parent_dependencies', 'child_dependencies'):
            row[key] = [name for name in row[key] if name in names]
    for table in ('comments', 'downtimes'):
        tables[table] = [row for row in tables[table] if (row['_host_id'], row['_service_id']) in allowed_services
                         or (not row['_service_id'] and row['_host_id'] in allowed_hosts)]
    permitted_services = {(r['host_name'], r['description']) for r in tables['services']}
    for table in ('log', 'statehist'):
        tables[table] = [row for row in tables.get(table, []) if
            (row['host_name'], row['service_description']) in permitted_services or
            (not row['service_description'] and row['host_name'] in names)]
    for table in ('commands', 'timeperiods'):
        tables[table] = []  # Native global config is not resource-authorized.
    tables['contacts'] = [r for r in tables['contacts'] if r['name'] in contact_names]
    for row in tables['contactgroups']:
        row['members'] = [name for name in row['members'] if name in contact_names]
    tables['contactgroups'] = [r for r in tables['contactgroups'] if r['members']]
    snapshot.compose(tables)
    for table in ('hostgroups', 'servicegroups'):
        tables[table] = [row for row in tables[table] if row['members']]
    hosts = {row['host_id']: row for row in tables['hosts']}
    services = {(row['host_id'], row['service_id']): row for row in tables['services']}
    permitted_service_names = {(r['host_name'], r['description']) for r in tables['services']}
    comment_ids = {r['id'] for r in tables['comments']}
    downtime_ids = {r['id'] for r in tables['downtimes']}
    for row in tables['hosts'] + tables['services']:
        row['comments'] = [i for i in row['comments'] if i in comment_ids]
        row['downtimes'] = [i for i in row['downtimes'] if i in downtime_ids]
    for row in tables['services']:
        for key in ('parent_dependencies', 'child_dependencies'):
            row[key] = [pair for pair in row[key] if tuple(pair) in permitted_service_names]
        host = hosts[row['host_id']]
        row['host_comments'], row['host_downtimes'] = host['comments'], host['downtimes']
    for table in ('comments', 'downtimes'):
        for row in tables[table]:
            for key, value in hosts[row['_host_id']].items():
                row['host_' + key] = value
            service = services.get((row['_host_id'], row['_service_id']))
            if service:
                for key, value in service.items():
                    row['service_' + key] = value
    for table in ('log', 'statehist'):
        for row in tables.get(table, []):
            host = next((r for r in tables['hosts'] if r['name'] == row['host_name']), None)
            service = next((r for r in tables['services'] if r['host_name'] == row['host_name']
                            and r['description'] == row['service_description']), None)
            for prefix, joined in (('current_host_', host), ('current_service_', service)):
                if joined:
                    row.update({prefix + k: v for k, v in joined.items() if not k.startswith('_')})
            for key in list(row):
                if key.startswith(('current_contact_', 'current_command_')):
                    row[key] = copy.deepcopy(snapshot.prototypes[table][key])
    return tables
