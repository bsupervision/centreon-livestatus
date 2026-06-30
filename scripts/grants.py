"""Print SELECT grants for an existing database account; execute nothing."""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'files'))
from providers.centreon.repository import (CONFIG, STORAGE, HISTORY, AUTH_CONFIG,
                                          AUTH_STORAGE, CONTACT_COLUMNS)


def grants(user, host, storage='centreon_storage', config='centreon', auth=False):
    if any(not name.replace('_', '').isalnum() for name in (user, storage, config)):
        raise ValueError('Use letters, digits and underscores for account/database names')
    if not host or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.:%_/-' for c in host):
        raise ValueError('Invalid database account host')
    account = f"'{user}'@'{host}'"
    for db, tables in ((storage, STORAGE + HISTORY + (AUTH_STORAGE if auth else ())),
                       (config, CONFIG + (AUTH_CONFIG if auth else ()))):
        for table in tables:
            yield f'GRANT SELECT ON `{db}`.`{table}` TO {account};'
    if auth:
        columns = ', '.join('`' + column + '`' for column in CONTACT_COLUMNS)
        yield f'GRANT SELECT ({columns}) ON `{config}`.`contact` TO {account};'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user', default='nagvis_bridge')
    parser.add_argument('--host', required=True, help='Bridge source address as seen by MariaDB')
    parser.add_argument('--storage', default='centreon_storage')
    parser.add_argument('--config', default='centreon')
    parser.add_argument('--auth', action='store_true', help='Include optional AuthUser privileges')
    args = parser.parse_args()
    print('\n'.join(grants(args.user, args.host, args.storage, args.config, args.auth)))
