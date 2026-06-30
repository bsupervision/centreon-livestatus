import ast
import pathlib
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fixture import Fixture, sample
from livestatus.errors import QueryError, SourceError
from livestatus.lql import Query
from livestatus.service import query
from providers.centreon.configuration import objects
from providers.centreon.repository import Repository
from providers.centreon.mapping import CentreonSnapshot


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.source = Fixture()

    def get(self, request):
        return query(self.source, request)

    def test_states_flags_pending_and_real_hard_states(self):
        rows = self.get('GET services\nColumns: description state has_been_checked acknowledged scheduled_downtime_depth')
        self.assertEqual(rows, [['ok',0,1,0,0], ['warning',1,1,1,0], ['critical',2,1,0,1],
                                ['unknown',3,1,0,0], ['pending',0,0,0,0]])
        self.assertEqual(self.get('GET hosts\nColumns: state hard_state\nFilter: name = router'), [[1,0]])

    def test_group_tables_members_and_counts(self):
        self.assertEqual(self.get('GET hostgroups\nColumns: name alias members num_hosts num_services'),
                         [['infra','Infrastructure',['lab','router'],2,5]])
        self.assertEqual(self.get('GET servicesbygroup\nColumns: servicegroup_name\nStats: has_been_checked = 1'), [['checks',4]])
        self.assertEqual(self.get('GET servicesbyhostgroup\nColumns: hostgroup_name\nStats: has_been_checked = 0'), [['infra',1]])

    def test_group_membership_list_filters_and_automap(self):
        self.assertEqual(self.get('GET hosts\nColumns: name\nFilter: groups >= infra'), [['lab'],['router']])
        self.assertEqual(self.get('GET hosts\nColumns: name\nFilter: parents ='), [['router']])
        self.assertEqual(self.get('GET hosts\nColumns: parents child_dependencies\nFilter: name = lab'), [[['router'],[]]])
        self.assertEqual(self.get('GET hosts\nColumns: childs\nFilter: name = router'), [[['lab']]])
        self.assertEqual(self.get('GET hosts\nColumns: name\nFilter: groups < infra'), [])
        self.assertEqual(self.get('GET hosts\nColumns: name\nFilter: groups <= INFRA'), [['lab'],['router']])

    def test_stats_grouping_boolean_and_numeric(self):
        request = ('GET services\nColumns: host_name host_alias\n'
                   'Filter: description ~~ ^(ok|unknown)$\nFilter: description = pending\nOr: 2\n'
                   'Stats: state = 0\nStats: has_been_checked = 1\nStatsAnd: 2\n'
                   'Stats: state = 3\nStats: has_been_checked = 0\nStatsOr: 2')
        self.assertEqual(self.get(request), [['lab','Lab',1,2]])
        self.assertEqual(self.get('GET services\nStats: avg execution_time\nStats: max execution_time\nStats: sum execution_time'), [[2.0,4.0,10.0]])
        self.assertEqual(self.get('GET hosts\nFilter: name = missing\nStats: state = 0'), [[0]])

    def test_downtime_and_comment_details(self):
        self.assertEqual(self.get('GET downtimes\nColumns: id author comment start_time end_time\nFilter: service_description = critical'),
                         [[7,'operator','Maintenance',950,2000]])
        self.assertEqual(self.get('GET comments\nColumns: id comment service_description'), [[8,'Investigating','warning']])

    def test_custom_variables_contacts_commands_and_status(self):
        self.assertEqual(self.get('GET hosts\nColumns: custom_variable_names custom_variable_values\nFilter: name = lab'),
                         [[['CRITICALITY','LAT','LONG'],['2','48.85','2.35']]])
        self.assertEqual(self.get('GET contactgroups\nColumns: name members'), [['operators',['monitor']]])
        self.assertEqual(self.get('GET commands\nColumns: name line'), [['check_lab','/usr/local/bin/check_lab 0']])
        self.assertEqual(self.get('GET status\nColumns: program_start nagios_version num_hosts num_services'), [[900,'24.10.12',2,5]])

    def test_authuser_prunes_groups_and_joined_metadata(self):
        self.assertEqual(self.get('GET services\nColumns: description\nAuthUser: operator'), [['ok']])
        self.assertEqual(self.get('GET hostgroups\nColumns: members num_services\nAuthUser: operator'), [[['lab'],1]])
        self.assertEqual(self.get('GET servicesbygroup\nColumns: servicegroup_members\nAuthUser: operator'), [[[['lab','ok']]]])
        self.assertEqual(self.get('GET hosts\nColumns: parents services\nAuthUser: operator'), [[[],['ok']]])
        self.assertEqual(self.get('GET services\nColumns: description\nAuthUser: unknown'), [])
        self.assertEqual(len(self.get('GET services\nColumns: description\nAuthUser: admin')),5)
        self.source.repository.raw['users'][0]['contact_activate'] = '0'
        self.assertEqual(self.get('GET services\nColumns: description\nAuthUser: admin'), [])

    def test_staleness_and_unchecked_are_not_healthy(self):
        self.source.repository.raw['hosts'][0]['last_check'] = 100
        self.assertEqual(self.get('GET hosts\nColumns: staleness\nFilter: name = lab'), [[15.0]])
        self.source.repository.raw['hosts'][0]['checked'] = 0
        self.assertEqual(self.get('GET hosts\nColumns: has_been_checked staleness\nFilter: name = lab'), [[0,0.0]])

    def test_severity_and_expired_comments(self):
        self.source.repository.raw['resources'] = [dict(id=2,parent_id=1,type=0,severity_id=9)]
        self.source.repository.raw['severities'] = [dict(severity_id=9,level=4,name='Business critical')]
        self.assertEqual(self.get('GET services\nColumns: severity_level business_impact\nFilter: description = ok'), [[4,4]])
        self.source.repository.raw['comments'][0].update(expires=1,expire_time=900)
        self.assertEqual(self.get('GET comments\nColumns: id'), [])

    def test_formats_headers_order_and_limits(self):
        snapshot = self.source.snapshot()
        q = Query('GET hosts\nColumns: name parents\nOrderBy: name desc\nLimit: 1\nColumnHeaders: on\nSeparators: 10 9 44 124', snapshot.catalog)
        self.assertEqual(q.encode(q.evaluate(snapshot)), b'name\tparents\nrouter\t\n')
        q = Query('GET hosts\nColumns: name\nOutputFormat: python3', snapshot.catalog)
        self.assertEqual(ast.literal_eval(q.encode(q.evaluate(snapshot)).decode()), [['lab'],['router']])
        q = Query('GET services\nColumns: plugin_output\nLimit: 1\nOutputFormat: python', snapshot.catalog)
        encoded = q.encode(q.evaluate(snapshot)).decode()
        self.assertEqual(ast.literal_eval(encoded), [['état testé']])
        self.assertIn("u'", encoded)
        self.assertIn(['description'], self.get('GET columns\nColumns: name\nFilter: table = services'))

    def test_unknown_columns_headers_and_schema_drift_fail(self):
        for request in ('GET invented\nColumns: name','GET hosts\nColumns: invented',
                        'GET hosts\nColumns: name\nInvented: value'):
            with self.subTest(request=request), self.assertRaises(QueryError):
                self.get(request)
        del self.source.repository.schema['hosts']['last_hard_state']
        with self.assertRaises(SourceError):
            self.source.snapshot()

    def test_empty_tables_keep_column_metadata(self):
        self.source.repository.raw['hosts'] = []
        self.source.repository.raw['services'] = []
        self.assertEqual(self.get('GET hosts\nColumns: name hard_state'), [])
        self.assertEqual(self.get('GET servicesbygroup\nColumns: servicegroup_name\nStats: state = 0'), [])


class ProviderTests(unittest.TestCase):
    def test_five_second_engine_intervals_use_minutes_in_livestatus(self):
        raw, schema, config = sample()
        raw['hosts'][0].update(check_interval=12, retry_interval=6, notification_interval=24,
                               first_notification_delay=3)
        snapshot = CentreonSnapshot(raw, schema, config, now=1000, interval_length=5)
        host, service = snapshot.tables['hosts'][0], snapshot.tables['services'][0]
        self.assertEqual([host[key] for key in ('check_interval', 'retry_interval',
                                               'notification_interval', 'first_notification_delay')],
                         [1.0, 0.5, 2.0, 0.25])
        self.assertAlmostEqual(host['staleness'], 10 / 60)
        self.assertAlmostEqual(service['check_interval'], 5 / 60)
        self.assertEqual(service['staleness'], 2.0)
        self.assertEqual(raw['hosts'][0]['check_interval'], 12)

    def test_engine_interval_environment_and_invalid_values(self):
        with patch.dict('os.environ', {'CENTREON_DB_PASSWORD': 'test', 'CENTREON_INTERVAL_LENGTH': '5'}):
            self.assertEqual(Repository.from_environment().interval_length, 5)
        for interval in (0, -5):
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                Repository('db', 'reader', 'test', interval_length=interval)

    def test_inheritance_and_nested_contactgroups(self):
        with tempfile.TemporaryDirectory() as directory:
            pathlib.Path(directory,'objects.cfg').write_text('define host {\nname base\nregister 0\ncontacts monitor\n}\n'
                'define host {\nhost_name lab\nuse base\ncontacts +second\n}\n')
            hosts = objects(directory)['host']
            self.assertEqual(len(hosts),1)
            self.assertEqual(hosts[0]['contacts'],'monitor,second')
            with self.assertRaises(SourceError):
                objects(directory + '/missing')

    def test_expired_database_cache_is_not_returned_on_failure(self):
        source = Repository('missing','test','test')
        source.cached, source.expires = Fixture().snapshot(), 0
        fake = SimpleNamespace(connect=lambda **kwargs: (_ for _ in ()).throw(OSError('offline')),
                               cursors=SimpleNamespace(DictCursor=object))
        with patch.dict('sys.modules', {'pymysql':fake}), self.assertLogs(level='WARNING'), self.assertRaises(SourceError):
            source.snapshot()



class ProtocolTests(unittest.TestCase):
    def test_masks_dictionaries_natural_order_and_localtime(self):
        source = Fixture()
        source.repository.raw['hosts'][0]['modified_attributes'] = 5
        # Recorded schema uses real Broker's modified_attributes field.
        name = 'modified_attributes'
        self.assertIn(name, source.snapshot().catalog['hosts'])
        self.assertEqual(query(source, f'GET hosts\nColumns: name\nFilter: {name} ~ 4'), [['lab']])
        self.assertEqual(query(source, f'GET hosts\nColumns: name\nFilter: {name} =~ 7'), [['lab'], ['router']])
        self.assertEqual(query(source, f'GET hosts\nColumns: name\nFilter: {name} ~~ 2'), [])
        self.assertEqual(query(source, 'GET hosts\nColumns: name\nFilter: custom_variables = LAT 48.85'), [['lab']])
        self.assertEqual(query(source, 'GET hosts\nColumns: name custom_variables.LAT\nOrderBy: custom_variables.LAT desc'), [['lab','48.85'], ['router','']])
        source.repository.raw['hosts'][0]['alias'], source.repository.raw['hosts'][1]['alias'] = 'host10', 'host2'
        self.assertEqual(query(source, 'GET hosts\nColumns: alias\nOrderBy: alias natural'), [['host2'], ['host10']])
        with patch('livestatus.lql.time.time', return_value=1000):
            self.assertEqual(query(source, 'GET hosts\nColumns: last_check\nLocaltime: 4600\nFilter: last_check >= 4591'), [[4595]])
            with self.assertRaises(QueryError):
                query(source, 'GET hosts\nLocaltime: 87400')

    def test_wait_immediate_timeout_transition_and_authorization(self):
        source = Fixture()
        base = 'GET services\nColumns: state\nFilter: description = critical\nWaitObject: lab;critical\n'
        started = time.monotonic()
        self.assertEqual(query(source, base + 'WaitCondition: state = 2\nWaitTimeout: 1000'), [[2]])
        self.assertLess(time.monotonic()-started, 0.2)
        started = time.monotonic()
        self.assertEqual(query(source, base + 'WaitCondition: state = 0\nWaitTimeout: 100'), [[2]])
        self.assertGreaterEqual(time.monotonic()-started, 0.09)
        timer = threading.Timer(0.1, lambda: source.repository.raw['services'][2].update(state=0))
        timer.start()
        try:
            self.assertEqual(query(source, base + 'WaitCondition: state = 0\nWaitTrigger: check\nWaitTimeout: 1000'), [[0]])
        finally:
            timer.join()
        with self.assertRaises(QueryError) as error:
            query(source, base + 'AuthUser: operator\nWaitTimeout: 1')
        self.assertEqual(error.exception.code, 452)

    def test_wait_trigger_without_condition_and_boolean_conditions(self):
        source = Fixture()
        timer = threading.Timer(0.1, lambda: source.repository.raw['hosts'][0].update(last_check=1001))
        timer.start()
        try:
            self.assertEqual(query(source, 'GET hosts\nColumns: last_check\nFilter: name = lab\nWaitTrigger: check\nWaitTimeout: 1500'), [[1001]])
        finally:
            timer.join()
        self.assertEqual(query(source, 'GET hosts\nColumns: name\nFilter: name = lab\nWaitObject: lab\n'
            'WaitCondition: state = 1\nWaitCondition: state = 0\nWaitConditionOr: 2\n'
            'WaitCondition: name = router\nWaitConditionNegate:\nWaitConditionAnd: 2\nWaitTimeout: 50'), [['lab']])

    def test_history_intervals_downtime_host_context_retention_and_acl(self):
        source = Fixture()
        source.repository.raw['logs'] = [
            dict(log_id=1,ctime=800,msg_type=9,type=1,host_name='lab',status=0,retry=1,output='UP'),
            dict(log_id=2,ctime=800,msg_type=8,type=1,host_name='lab',service_description='ok',status=0,retry=1,output='OK'),
            dict(log_id=3,ctime=850,msg_type=0,type=1,host_name='lab',service_description='ok',status=2,retry=1,output='Fault'),
            dict(log_id=4,ctime=875,msg_type=5,output='SERVICE DOWNTIME ALERT: lab;ok;STARTED;Maintenance'),
            dict(log_id=5,ctime=900,msg_type=1,type=1,host_name='lab',status=1,retry=1,output='DOWN'),
            dict(log_id=6,ctime=925,msg_type=5,output='SERVICE DOWNTIME ALERT: lab;ok;STOPPED;Ended'),
            dict(log_id=7,ctime=950,msg_type=0,type=1,host_name='lab',service_description='ok',status=0,retry=1,output='Recovered')]
        q = 'GET statehist\nColumns: from until state in_downtime host_down duration\nFilter: host_name = lab\nFilter: service_description = ok\nFilter: time >= 840\nFilter: time < 981'
        rows = query(source, q)
        self.assertEqual(rows, [[840,850,0,0,0,10],[850,875,2,0,0,25], [875,900,2,1,0,25],
                                [900,925,2,1,1,25],[925,950,2,0,1,25],[950,980,0,0,1,30]])
        self.assertEqual(sum(r[-1] for r in rows),140)
        self.assertEqual(query(source, q + '\nAuthUser: unknown'), [])
        joined = query(source, 'GET log\nColumns: current_host_services\nFilter: type = SERVICE ALERT\nAuthUser: operator')
        self.assertEqual(joined, [[['ok']],[['ok']]])
        durations = query(source, 'GET statehist\nFilter: host_name = lab\nFilter: service_description = ok\n'
            'Filter: time >= 840\nFilter: time < 981\nStats: sum duration_critical\nStats: sum duration_part')
        self.assertEqual(durations, [[100,1.0]])
        # Missing retained state history stays explicitly UNMONITORED.
        self.assertTrue(all(row[0] == -1 for row in query(source,
            'GET statehist\nColumns: state\nFilter: host_name = router')))

    def test_log_classes_and_raw_commands(self):
        source = Fixture()
        source.repository.raw['logs'] = [dict(log_id=1,ctime=900,msg_type=2,type=1,host_name='lab',
            service_description='critical',status=2,notification_contact='monitor',notification_cmd='mail',output='Fault'),
            dict(log_id=2,ctime=901,msg_type=5,output='EXTERNAL COMMAND: ENABLE_SVC_CHECK;lab;critical')]
        self.assertEqual(query(source, 'GET log\nColumns: class type host_name service_description command_name'),
            [[3,'SERVICE NOTIFICATION','lab','critical','mail'],[5,'EXTERNAL COMMAND','lab','critical','ENABLE_SVC_CHECK']])

    def test_group_severity_unknown_above_warning(self):
        source = Fixture()
        source.repository.raw['services'][2]['state'] = 0
        self.assertEqual(query(source, 'GET servicegroups\nColumns: worst_service_state'), [[3]])
