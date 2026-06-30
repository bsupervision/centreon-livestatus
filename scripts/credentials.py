"""Preserve bridge settings; generate a SQL reader password for the local lab."""
import pathlib
import secrets

root = pathlib.Path(__file__).resolve().parents[1]
target = root / '.env'
values = dict(line.split('=', 1) for line in target.read_text().splitlines()
              if line and not line.startswith('#')) if target.exists() else {}
previous = values.copy()
defaults = dict(CENTREON_DB_HOST='centreon', CENTREON_DB_USER='nagvis_bridge',
                CENTREON_COMMANDS_ENABLED='0', CENTREON_ENGINE_GID='996',
                CENTREON_COMMAND_PIPES='{"1":"/run/centreon-engine/centengine.cmd"}',
                CENTREON_NETWORK='supervision-local',
                CENTREON_ENGINE_VOLUME='supervision-centreon_engine',
                CENTREON_ENGINE_DATA_VOLUME='supervision-centreon_engine-data')
for key, value in defaults.items():
    values.setdefault(key, value)
values.setdefault('CENTREON_DB_PASSWORD', 'Bridge1!' + secrets.token_hex(16))
if values != previous:
    target.touch(mode=0o600)
    target.chmod(0o600)
    target.write_text(''.join(f'{key}={value}\n' for key, value in values.items()))
    print('Credentials updated')
else:
    print('Credentials unchanged')
