"""Idempotently provision only SELECT privileges; never print SQL or credentials."""
import hashlib
import pathlib
import subprocess
import sys

from settings import read_env

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'files'))
from providers.centreon.repository import (CONFIG, STORAGE, HISTORY, AUTH_CONFIG,
                                          AUTH_STORAGE, CONTACT_COLUMNS)

values = read_env(root / '.env')
user, password = values['CENTREON_DB_USER'], values['CENTREON_DB_PASSWORD']
if not user.replace('_', '').isalnum():
    raise SystemExit('Invalid bridge database user')
def quote(value):
    return "'" + value.replace('\\', '\\\\').replace("'", "''") + "'"
def sql(statement):
    result = subprocess.run(['docker', 'exec', '-i', 'supervision-centreon',
                             'mysql', '-uroot', '-prootpass', '-NB'],
                            input=statement, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit('Bridge database account provisioning failed')
    return result.stdout.strip().splitlines()
account = quote(user) + "@'%'"
grantor = quote("'" + user + "'@'%'")
current = sql(f'SELECT plugin,authentication_string FROM mysql.user WHERE user={quote(user)} AND host="%";')
auth = values.get('CENTREON_AUTH_ENABLED', '0') == '1'
storage, config = values.get('CENTREON_STORAGE_DB', 'centreon_storage'), values.get('CENTREON_CONFIG_DB', 'centreon')
if any(not name.replace('_', '').isalnum() for name in (storage, config)):
    raise SystemExit('Invalid database name')
tables = {(db, table, 'SELECT') for db, names in
          [(storage, STORAGE + HISTORY + (AUTH_STORAGE if auth else ())),
           (config, CONFIG + (AUTH_CONFIG if auth else ()))] for table in names}
columns = {(config, 'contact', col, 'SELECT') for col in CONTACT_COLUMNS} if auth else set()
actual_tables = {tuple(line.split('\t')) for line in sql(f'SELECT TABLE_SCHEMA,TABLE_NAME,PRIVILEGE_TYPE FROM information_schema.TABLE_PRIVILEGES WHERE GRANTEE={grantor};')}
actual_columns = {tuple(line.split('\t')) for line in sql(f'SELECT TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,PRIVILEGE_TYPE FROM information_schema.COLUMN_PRIVILEGES WHERE GRANTEE={grantor};')}
broad = sql(f'SELECT PRIVILEGE_TYPE FROM information_schema.SCHEMA_PRIVILEGES WHERE GRANTEE={grantor};')
broad += sql(f'SELECT PRIVILEGE_TYPE FROM information_schema.USER_PRIVILEGES WHERE GRANTEE={grantor} AND PRIVILEGE_TYPE != "USAGE";')
expected = '*' + hashlib.sha1(hashlib.sha1(password.encode()).digest()).hexdigest().upper()
if current == ['mysql_native_password\t' + expected] and actual_tables == tables and actual_columns == columns and not broad:
    print('Database user unchanged')
else:
    statements = [f'CREATE USER IF NOT EXISTS {account} IDENTIFIED BY {quote(password)};',
                  f'ALTER USER {account} IDENTIFIED BY {quote(password)};',
                  f'REVOKE ALL PRIVILEGES, GRANT OPTION FROM {account};']
    statements += [f'GRANT SELECT ON `{db}`.`{table}` TO {account};' for db, table, _ in sorted(tables)]
    if columns:
        names = ','.join('`' + row[2] + '`' for row in sorted(columns))
        statements.append(f'GRANT SELECT ({names}) ON `{config}`.contact TO {account};')
    sql('\n'.join(statements))
    print('Database user updated')
