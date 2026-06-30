"""Idempotently provision only SELECT privileges; never print SQL or credentials."""
import hashlib
import pathlib
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'files'))
from providers.centreon.repository import CONFIG, STORAGE, HISTORY

values = dict(line.split('=', 1) for line in (root / '.env').read_text().splitlines()
              if line and not line.startswith('#'))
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
tables = {(db, table, 'SELECT') for db, names in [('centreon_storage', STORAGE + HISTORY), ('centreon', CONFIG)] for table in names}
columns = {('centreon', 'contact', col, 'SELECT') for col in
           ['contact_id', 'contact_name', 'contact_alias', 'contact_admin', 'contact_activate', 'contact_oreon']}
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
    names = ','.join('`' + row[2] + '`' for row in sorted(columns))
    statements.append(f'GRANT SELECT ({names}) ON centreon.contact TO {account};')
    sql('\n'.join(statements))
    print('Database user updated')
