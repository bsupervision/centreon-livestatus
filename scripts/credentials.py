"""Validate existing SQL credentials; generate credentials only for the lab."""
import pathlib
import secrets
import sys

from settings import read_env

root = pathlib.Path(__file__).resolve().parents[1]
target = root / '.env'
values = read_env(target) if target.exists() else {}
if '--lab' in sys.argv:
    defaults = dict(CENTREON_DB_HOST='centreon', CENTREON_DB_USER='nagvis_bridge',
                    COMPOSE_PROJECT_NAME='supervision-centreon-livestatus',
                    BRIDGE_CONTAINER_NAME='supervision-centreon-livestatus',
                    COMPOSE_FILE='compose.yml:compose.lab.yml',
                    CENTREON_AUTH_ENABLED='0', CENTREON_COMMANDS_ENABLED='0')
    defaults['CENTREON_DB_PASSWORD'] = 'Bridge1!' + secrets.token_hex(16)
    additions = {key: value for key, value in defaults.items() if key not in values}
    if additions:
        target.touch(mode=0o600)
        with target.open('a') as stream:
            stream.write('\n' + ''.join(f'{key}={value}\n' for key, value in additions.items()))
        values.update(additions)
        print('Credentials updated')
required = ('CENTREON_DB_HOST', 'CENTREON_DB_USER', 'CENTREON_DB_PASSWORD')
if any(not values.get(key) for key in required):
    raise SystemExit('Copy .env.example to .env and configure the existing SQL reader credentials')
target.chmod(0o600)
print('Credentials validated')
