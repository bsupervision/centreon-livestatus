"""Centreon 24.10 databases: consistent, read-only snapshots with explicit mappings."""
import logging
import os
import threading
import time

from .configuration import objects
from livestatus.errors import SourceError
from .mapping import CentreonSnapshot


STORAGE = ('hosts', 'services', 'instances', 'hostgroups', 'hosts_hostgroups',
           'servicegroups', 'services_servicegroups', 'hosts_hosts_parents',
           'hosts_hosts_dependencies', 'services_services_dependencies',
           'customvariables', 'comments', 'downtimes', 'resources', 'severities')
CONFIG = ('hostgroup', 'servicegroup')
AUTH_STORAGE = ('centreon_acl',)
AUTH_CONFIG = ('acl_groups', 'acl_group_contacts_relations',
               'acl_group_contactgroups_relations', 'contactgroup_contact_relation')
CONTACT_COLUMNS = ('contact_id', 'contact_name', 'contact_alias', 'contact_admin',
                   'contact_oreon', 'contact_activate')
HISTORY = ('logs',)


class Repository:
    def __init__(self, host, user, password, port=3306, ttl=5,
                 engine_dir='', storage='centreon_storage', config='centreon', auth_enabled=False,
                 interval_length=60):
        if type(interval_length) is not int or interval_length <= 0:
            raise ValueError('CENTREON_INTERVAL_LENGTH must be a positive number of seconds')
        self.options = dict(host=host, user=user, password=password, port=port,
                            charset='utf8mb4', connect_timeout=5, read_timeout=15,
                            write_timeout=5, autocommit=False)
        self.ttl, self.engine_dir, self.storage, self.config = ttl, engine_dir, storage, config
        self.auth_enabled = auth_enabled
        self.interval_length = interval_length
        self.lock, self.cached, self.expires = threading.Lock(), None, 0
        self.command_generation = 0
        for name in (storage, config):
            if not name.replace('_', '').isalnum():
                raise ValueError('Invalid database name')

    @classmethod
    def from_environment(cls):
        return cls(os.getenv('CENTREON_DB_HOST', 'centreon'),
                   os.getenv('CENTREON_DB_USER', 'nagvis_bridge'),
                   os.environ['CENTREON_DB_PASSWORD'],
                   port=int(os.getenv('CENTREON_DB_PORT', '3306')),
                   ttl=float(os.getenv('CENTREON_CACHE_TTL', '5')),
                   engine_dir=os.getenv('CENTREON_ENGINE_CONFIG', ''),
                   storage=os.getenv('CENTREON_STORAGE_DB', 'centreon_storage'),
                   config=os.getenv('CENTREON_CONFIG_DB', 'centreon'),
                   interval_length=int(os.getenv('CENTREON_INTERVAL_LENGTH', '60')),
                   auth_enabled=os.getenv('CENTREON_AUTH_ENABLED', '0') == '1')

    def invalidate(self):
        with self.lock:
            self.expires = 0

    def snapshot(self):
        with self.lock:
            if self.cached is not None and time.monotonic() < self.expires:
                return self.cached
            try:
                import pymysql
                connection = pymysql.connect(**self.options, cursorclass=pymysql.cursors.DictCursor)
                try:
                    with connection.cursor() as cursor:
                        cursor.execute('SET TRANSACTION READ ONLY')
                        cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
                        raw = {table: [] for table in AUTH_STORAGE + AUTH_CONFIG + ('users',)}
                        schema = {}
                        storage = STORAGE + (AUTH_STORAGE if self.auth_enabled else ())
                        config = CONFIG + (AUTH_CONFIG if self.auth_enabled else ())
                        for db, tables in ((self.storage, storage), (self.config, config)):
                            for table in tables:
                                cursor.execute(f'SHOW COLUMNS FROM `{db}`.`{table}`')
                                schema[table] = {col['Field']: col['Type'] for col in cursor.fetchall()}
                                where = ''
                                if table in ('hosts', 'services', 'resources'):
                                    where = ' WHERE enabled=1'
                                elif table == 'comments':
                                    where = ' WHERE deletion_time IS NULL OR deletion_time=0'
                                elif table == 'downtimes':
                                    where = ' WHERE (deletion_time IS NULL OR deletion_time=0) AND '
                                    where += '(cancelled IS NULL OR cancelled=0) AND end_time>=UNIX_TIMESTAMP()'
                                cursor.execute(f'SELECT * FROM `{db}`.`{table}`{where}')
                                raw[table] = cursor.fetchall()
                        if self.auth_enabled:
                            columns = ', '.join(CONTACT_COLUMNS)
                            cursor.execute(f'SELECT {columns} FROM `{self.config}`.`contact`')
                            raw['users'] = cursor.fetchall()
                        cursor.execute(f'SELECT MAX(log_id) AS latest_id FROM `{self.storage}`.`logs`')
                        raw['log_cursor'] = cursor.fetchone()['latest_id'] or 0
                    connection.rollback()
                finally:
                    connection.close()
                config = objects(self.engine_dir) if self.engine_dir else None
                snapshot = CentreonSnapshot(raw, schema, config, auth_enabled=self.auth_enabled,
                                            interval_length=self.interval_length)
            except Exception as error:
                logging.warning('Database snapshot failed (%s)', type(error).__name__)
                raise SourceError('Centreon database/config unavailable or incompatible') from error
            self.cached, self.expires = snapshot, time.monotonic() + self.ttl
            return snapshot

    def history(self, parsed, snapshot):
        import pymysql
        from .history import bounds, load
        from livestatus.errors import QueryError
        lower, upper = bounds(parsed, snapshot.now)
        predicates, parameters = [], []
        if parsed.table == 'log' and parsed.simple_filters:
            for expression in parsed.filter_expressions:
                fields = expression.split(maxsplit=2)
                if len(fields) == 3 and fields[0] in ('time', 'host_name', 'service_description') and fields[1] in ('=', '>=', '>', '<=', '<'):
                    field, op, value = fields
                    if field == 'time':
                        field, value = 'ctime', float(value) - parsed.time_offset
                    predicates.append('`' + field + '` ' + op + ' %s')
                    parameters.append(value)
        elif parsed.table == 'statehist':
            predicates.append('ctime<=%s')
            parameters.append(upper)
        where = ' WHERE ' + ' AND '.join(predicates) if predicates else ''
        maximum = int(os.getenv('CENTREON_HISTORY_MAX_ROWS', '200000'))
        connection = None
        try:
            connection = pymysql.connect(**self.options, cursorclass=pymysql.cursors.DictCursor)
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION READ ONLY')
                cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
                # Client text never becomes an identifier/operator here. A row
                # cap fails explicitly; it never returns truncated history.
                cursor.execute(f'SELECT * FROM `{self.storage}`.`logs`{where} ORDER BY ctime,log_id LIMIT %s',
                               parameters + [maximum + 1])
                items = cursor.fetchall()
            if len(items) > maximum:
                raise QueryError('History exceeds row budget; narrow the time window or raise CENTREON_HISTORY_MAX_ROWS', 413)
            return load(snapshot, items, parsed)
        except QueryError:
            raise
        except Exception as error:
            logging.warning('History query failed (%s)', type(error).__name__)
            raise SourceError('Centreon history unavailable') from error
        finally:
            if connection is not None:
                connection.rollback()
                connection.close()
