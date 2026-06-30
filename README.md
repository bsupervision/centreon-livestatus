# Centreon Livestatus bridge

Expose Centreon data through a Livestatus socket. Tested with Centreon 24.10.12 and stock NagVis 1.10.6. No application source patches.

Reads use Centreon's storage/configuration databases and generated Engine files. External commands go to native Engine FIFOs; SQL stays read-only. Supports current states, groups, topology, ACLs, comments/downtimes, retained history, waits and TCP/TLS/Unix sockets. Unsupported tables or columns fail explicitly.

## Code

| Path | Responsibility |
|---|---|
| `files/bridge.py` | Wire the Centreon provider to the server |
| `files/livestatus/` | Transport, queries, waits and provider contract |
| `files/providers/centreon/` | SQL, mapping, authorization, history, Engine config and commands |
| `tests/` | Fixtures, layer checks and stock NagVis interoperability |

The core imports only the standard library and its own package. Providers expose `snapshot`, `refresh`, `materialize`, `event_token` and `command`; snapshots expose `catalog` and `view(user)`. See [contracts.py](files/livestatus/contracts.py). Centreon schema changes belong in its provider.

## Run

Python 3.11+ and PyMySQL:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Fill in the SQL account and Engine paths.
set -a
. ./.env
set +a
.venv/bin/python files/bridge.py
```

When enabling commands, quote `CENTREON_COMMAND_PIPES` in `.env`:

```bash
CENTREON_COMMAND_PIPES='{"1":"/run/centreon-engine/centengine.cmd"}'
```

The SQL account needs SELECT on the tables listed in `repository.py` and only the six contact columns selected there. Mount generated Engine config read-only. Enable commands with `CENTREON_COMMANDS_ENABLED=1` and grant the process access to each poller's FIFO.

Container build:

```bash
docker build -t centreon-livestatus:local .
```

The container runs as UID/GID 65534. Pass the environment, join the Centreon network, and mount the configured Engine/TLS paths. Its health check is `python3 /app/bridge.py --healthcheck`. The supervision lab's Ansible deployment supplies these settings through Compose.

## Test

```bash
sh tests/run.sh
```

Tests use recorded schemas and in-memory data. Two stock PHP tests are skipped unless a NagVis test image is supplied:

```bash
docker build -f tests/Dockerfile.nagvis -t centreon-livestatus-nagvis-tests:1.10.6 .
BRIDGE_NAGVIS_TEST_IMAGE=centreon-livestatus-nagvis-tests:1.10.6 sh tests/run.sh
```

The full suite also needs Docker and OpenSSL. Live map/command checks stay in the supervision lab.
