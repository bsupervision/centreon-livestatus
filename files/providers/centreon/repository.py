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
           'customvariables', 'comments', 'downtimes', 'centreon_acl', 'resources', 'severities')
CONFIG = ('hostgroup', 'servicegroup', 'acl_groups', 'acl_resources',
          'acl_res_group_relations', 'acl_group_contacts_relations',
          'acl_group_contactgroups_relations', 'contactgroup_contact_relation')
HISTORY = ('logs',)


class Repository:
    def __init__(self, host, user, password, port=3306, ttl=5,
                 engine_dir='/etc/centreon-engine', storage='centreon_storage', config='centreon'):
        self.options = dict(host=host, user=user, password=password, port=port,
                            charset='utf8mb4', connect_timeout=5, read_timeout=15,
                            write_timeout=5, autocommit=False)
        self.ttl, self.engine_dir, self.storage, self.config = ttl, engine_dir, storage, config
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
                   engine_dir=os.getenv('CENTREON_ENGINE_CONFIG', '/etc/centreon-engine'),
                   storage=os.getenv('CENTREON_STORAGE_DB', 'centreon_storage'),
                   config=os.getenv('CENTREON_CONFIG_DB', 'centreon'))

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
                        raw, schema = {}, {}
                        for db, tables in ((self.storage, STORAGE), (self.config, CONFIG)):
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
                        cursor.execute(f'SELECT contact_id, contact_name, contact_alias, contact_admin, contact_oreon, '
                                       f'contact_activate FROM `{self.config}`.`contact`')
                        raw['users'] = cursor.fetchall()
                        cursor.execute(f'SELECT MAX(log_id) AS latest_id FROM `{self.storage}`.`logs`')
                        raw['log_cursor'] = cursor.fetchone()['latest_id'] or 0
                    connection.rollback()
                finally:
                    connection.close()
                snapshot = CentreonSnapshot(raw, schema, objects(self.engine_dir))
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
