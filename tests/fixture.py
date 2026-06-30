"""Recorded 24.10 schema plus deliberately varied monitoring data."""
import copy
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'files'))
from providers.centreon.repository import CONFIG, STORAGE, AUTH_CONFIG, AUTH_STORAGE
from providers.centreon.mapping import CentreonSnapshot
from providers.centreon import CentreonProvider

SCHEMA = json.loads((pathlib.Path(__file__).parent / 'fixtures/schema-24.10.json').read_text())


def sample():
    raw = {table: [] for table in STORAGE + CONFIG + AUTH_STORAGE + AUTH_CONFIG}
    raw['users'] = [{'contact_id': 1, 'contact_name': 'Administrator', 'contact_alias': 'admin',
                     'contact_admin': 1, 'contact_activate': '1'},
                    {'contact_id': 2, 'contact_name': 'Operator', 'contact_alias': 'operator',
                     'contact_admin': 0, 'contact_activate': '1'}]
    raw['hosts'] = [dict(host_id=1, name='lab', alias='Lab', display_name='Lab', address='127.0.0.1',
                         instance_id=1, enabled=1, checked=1, state=0, state_type=1,
                         last_hard_state=0, last_check=990, check_interval=1),
                    dict(host_id=2, name='router', alias='Router', display_name='Router', instance_id=1,
                         enabled=1, checked=1, state=1, state_type=0,
                         last_hard_state=0, last_check=995, check_interval=1)]
    raw['services'] = [dict(host_id=1, service_id=i+2, description=name, display_name=name,
                            enabled=1, checked=int(state != 4), state=state, state_type=1,
                            last_hard_state=state if state != 4 else 0,
                            last_check=990, check_interval=1, check_attempt=1, max_check_attempts=1,
                            output='état testé\ndetails', acknowledged=int(state == 1),
                            scheduled_downtime_depth=int(state == 2), execution_time=float(i))
                       for i, (name, state) in enumerate([('ok', 0), ('warning', 1), ('critical', 2),
                                                         ('unknown', 3), ('pending', 4)])]
    raw['instances'] = [dict(instance_id=1, name='Central', running=1, start_time=900,
                             last_alive=1000, version='24.10.12')]
    raw['hosts_hosts_parents'] = [dict(child_id=1, parent_id=2)]
    raw['hosts_hosts_dependencies'] = [dict(dependent_host_id=1, host_id=2)]
    raw['services_services_dependencies'] = [dict(dependent_host_id=1, dependent_service_id=3,
                                                  host_id=1, service_id=2)]
    raw['hostgroups'] = [dict(hostgroup_id=1, name='infra')]
    raw['hosts_hostgroups'] = [dict(host_id=i, hostgroup_id=1) for i in (1, 2)]
    raw['hostgroup'] = [dict(hg_name='infra', hg_alias='Infrastructure')]
    raw['servicegroups'] = [dict(servicegroup_id=1, name='checks')]
    raw['services_servicegroups'] = [dict(host_id=1, service_id=i+2, servicegroup_id=1) for i in range(5)]
    raw['servicegroup'] = [dict(sg_name='checks', sg_alias='Checks')]
    raw['customvariables'] = [dict(host_id=1, service_id=0, name=name, value=value)
                               for name, value in [('LAT', '48.85'), ('LONG', '2.35'), ('CRITICALITY', '2')]]
    raw['downtimes'] = [dict(downtime_id=123, internal_id=7, host_id=1, service_id=4,
                             author='operator', comment_data='Maintenance', start_time=950,
                             end_time=2000, fixed=1, duration=1050, type=1)]
    raw['comments'] = [dict(comment_id=124, internal_id=8, host_id=1, service_id=3,
                            author='operator', data='Investigating', entry_time=970, entry_type=4)]
    raw['acl_groups'] = [dict(acl_group_id=1, acl_group_activate='1')]
    raw['acl_group_contacts_relations'] = [dict(contact_contact_id=2, acl_group_id=1)]
    raw['centreon_acl'] = [dict(group_id=1, host_id=1, service_id=2)]
    config = {'contact': [dict(contact_name='monitor', alias='Monitor', email='monitor@example.test')],
              'contactgroup': [dict(contactgroup_name='operators', alias='Operators', members='monitor')],
              'host': [dict(host_name='lab', contact_groups='operators')],
              'service': [], 'timeperiod': [dict(timeperiod_name='24x7', alias='Always', monday='00:00-24:00')],
              'command': [dict(command_name='check_lab', command_line='/usr/local/bin/check_lab 0')]}
    return raw, copy.deepcopy(SCHEMA), config


class FixtureRepository:
    def __init__(self):
        self.raw, self.schema, self.config = sample()
        self.auth_enabled = True
        self.invalidations = 0
        self.command_generation = 0

    def snapshot(self):
        return CentreonSnapshot(self.raw, self.schema, self.config, now=1000,
                                auth_enabled=self.auth_enabled)

    def invalidate(self):
        self.invalidations += 1

    def history(self, parsed, snapshot):
        from providers.centreon.history import load
        return load(snapshot, self.raw.get('logs', []), parsed)


class Fixture(CentreonProvider):
    def __init__(self, commands=None):
        super().__init__(FixtureRepository(), commands)
