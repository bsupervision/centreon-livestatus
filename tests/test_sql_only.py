"""SQL-only monitoring must not read Engine files or optional ACL tables."""
import contextlib
import os
import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fixture import sample
from livestatus.contracts import ExternalCommand
from livestatus.errors import QueryError, SourceError
from livestatus.service import query
from providers.centreon.provider import CentreonProvider
from providers.centreon.repository import Repository


class SqlOnlyTests(unittest.TestCase):
    def setUp(self):
        self.raw, self.schema, self.config = sample()
        self.statements = []
        self.auth_allowed = False
        self.cursor = Mock()
        self.cursor.execute.side_effect = self.execute
        self.connection = Mock()
        self.connection.cursor.side_effect = lambda: contextlib.nullcontext(self.cursor)
        mysql = SimpleNamespace(connect=Mock(return_value=self.connection),
                                cursors=SimpleNamespace(DictCursor=object))
        self.mysql = patch.dict('sys.modules', {'pymysql': mysql})
        self.mysql.start()
        self.addCleanup(self.mysql.stop)
        self.provider = CentreonProvider(Repository('database', 'reader', 'password'))

    def execute(self, sql):
        self.statements.append(sql)
        if 'acl' in sql or 'contact' in sql:
            if not self.auth_allowed:
                raise PermissionError('SELECT denied on optional authorization tables')
        if sql.startswith('SHOW COLUMNS'):
            table = re.findall(r'`([^`]+)`', sql)[-1]
            self.cursor.fetchall.return_value = [dict(Field=k, Type=v) for k, v in self.schema.get(table, {}).items()]
        elif 'MAX(log_id)' in sql:
            self.cursor.fetchone.return_value = {'latest_id': 0}
        elif sql.startswith('SELECT'):
            table = re.findall(r'`([^`]+)`', sql)[-1]
            self.cursor.fetchall.return_value = self.raw['users' if table == 'contact' else table]

    def test_monitoring_without_engine_files_or_contact_privileges(self):
        with patch('providers.centreon.repository.objects', side_effect=AssertionError('No file access')):
            self.assertEqual(query(self.provider, 'GET services\nColumns: description state'),
                             [['ok', 0], ['warning', 1], ['critical', 2], ['unknown', 3], ['pending', 0]])
            self.assertEqual(query(self.provider, 'GET hostgroups\nColumns: alias members'),
                             [['Infrastructure', ['lab', 'router']]])
            self.assertEqual(query(self.provider, 'GET hosts\nColumns: parents custom_variables.LAT\nFilter: name = lab'),
                             [[['router'], '48.85']])
        self.assertFalse(any('contact' in sql or 'acl' in sql for sql in self.statements))
        self.connection.close.assert_called_once()
        self.connection.rollback.assert_called_once()

    def test_disabled_features_are_rejected(self):
        for table in ('contacts', 'contactgroups', 'commands', 'timeperiods'):
            with self.subTest(table=table), self.assertRaises(QueryError):
                query(self.provider, 'GET ' + table)
        for user in ('admin', 'operator', 'unknown'):
            with self.subTest(user=user), self.assertRaises(QueryError) as error:
                query(self.provider, 'GET hosts\nColumns: name\nAuthUser: ' + user)
            self.assertEqual(error.exception.code, 403)
        with patch.object(self.provider.repository, 'snapshot', side_effect=AssertionError('No source needed')):
            with self.assertRaises(QueryError):
                self.provider.command(ExternalCommand.parse('COMMAND [1000] ENABLE_NOTIFICATIONS'))

    def test_sql_authorization_can_be_enabled_without_engine_files(self):
        self.auth_allowed = True
        self.provider.repository.auth_enabled = True
        self.assertEqual(query(self.provider, 'GET services\nColumns: description\nAuthUser: operator'), [['ok']])
        self.assertEqual(query(self.provider, 'GET hosts\nColumns: name\nAuthUser: unknown'), [])
        self.assertEqual(len(query(self.provider, 'GET hosts\nColumns: name\nAuthUser: admin')), 2)

    def test_engine_metadata_can_be_enabled_without_sql_authorization(self):
        self.provider.repository.engine_dir = '/generated-config'
        with patch('providers.centreon.repository.objects', return_value=self.config) as reader:
            self.assertEqual(query(self.provider, 'GET contactgroups\nColumns: name members'),
                             [['operators', ['monitor']]])
            self.assertEqual(query(self.provider, 'GET commands\nColumns: name'), [['check_lab']])
            reader.assert_called_once_with('/generated-config')
        self.assertFalse(any('contact' in sql or 'acl' in sql for sql in self.statements))

    def test_explicit_metadata_path_must_exist(self):
        self.provider.repository.engine_dir = '/missing-engine-configuration'
        with self.assertLogs(level='WARNING'), self.assertRaises(SourceError):
            self.provider.snapshot()

    def test_environment_defaults_need_only_sql_credentials(self):
        with patch.dict(os.environ, {'CENTREON_DB_PASSWORD': 'password'}, clear=True):
            provider = CentreonProvider.from_environment()
        self.assertEqual(provider.repository.engine_dir, '')
        self.assertFalse(provider.repository.auth_enabled)
        with self.assertRaises(QueryError):
            provider.command(ExternalCommand.parse('COMMAND [1000] ENABLE_NOTIFICATIONS'))
