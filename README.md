# Centreon Livestatus bridge

Centreon SQL → Python bridge → stock NagVis `mklivestatus` backend.

Tested with Centreon 24.10.12 and NagVis 1.10.6. No application patches or Centreon API credentials. The default reads states, groups, topology, custom variables, comments, downtime and retained history through SQL. Commands and contact-based filtering are disabled; Engine files are not required.

## Deploy

Requires Docker Compose, Python 3, Ansible and OpenSSL on the bridge host. Optional Compose overlays use `!override`/`!reset` tags and need a Compose version supporting them. Centreon and NagVis can run elsewhere.

1. Create a dedicated MariaDB account restricted to the bridge's source address. Have the DBA apply the SELECT grants generated below. The bridge never needs database administration credentials.
2. Copy `.env.example` to `.env`; set the existing SQL credentials and database names. For remote NagVis, set `LIVESTATUS_BIND_ADDRESS` to the bridge host's private interface address and `LIVESTATUS_TLS_SERVER_NAME` to the hostname/IP NagVis will use. The default port binds to loopback.
3. Deploy:

```bash
python3 scripts/grants.py --host BRIDGE_SOURCE_IP > grants.sql
ansible-playbook -i localhost, ansible/deploy.yml
```

`grants.sql` contains no password or account creation. Pass `--user`, `--storage` and `--config` when using nondefault names. Allow bridge → MariaDB on 3306 and NagVis → bridge on 6557 (or your configured ports). Restrict the Livestatus listener to trusted NagVis clients; TLS verifies the server, not client identities.

The playbook validates credentials, builds the image, maintains TLS and starts/checks only the bridge. It creates no database accounts unless the explicit local-lab option is selected. No existing Docker network or Engine volume is needed.

## Connect NagVis

Copy `.state/tls/ca.crt` to the NagVis host, then configure its normal backend:

```ini
[backend_centreon]
backendtype="mklivestatus"
socket="tcp-tls:bridge.example.net:6557"
verify_tls_peer=1
verify_tls_ca_path="/etc/nagvis/bridge-ca.crt"
timeout=30
```

Use the hostname matching `LIVESTATUS_TLS_SERVER_NAME`, select this backend for your maps and keep NagVis's existing user/map permissions. No NagVis rebuild or redeployment is needed. Certificate renewal preserves the CA; CA replacement requires updating NagVis's trust file.

## Optional features

| Feature | Enable | Additional access |
|---|---|---|
| Centreon `AuthUser` filtering | `CENTREON_AUTH_ENABLED=1`; apply grants generated with `--auth` | SELECT on ACL tables and six contact columns |
| Engine metadata: contacts/groups, command/time-period definitions, macro fallback | Append `:compose.metadata.yml` to `COMPOSE_FILE`; set `CENTREON_ENGINE_DIRECTORY` | Read generated Engine configuration |
| Acknowledgments, downtime and other external commands | Configure the command mount below; set `CENTREON_COMMANDS_ENABLED=1` | Write the appropriate Engine FIFO |

These switches are independent. SQL ACLs do not need Engine files. Monitoring-contact filtering additionally needs Engine metadata. When filtering is disabled, requests carrying `AuthUser` fail explicitly. Metadata tables are absent from `GET columns` until enabled; direct requests for them fail. An explicitly configured metadata directory must exist and be readable by UID 65534; set `CENTREON_ENGINE_GID` if group access is required.

For command support, append `:compose.commands.yml` to `COMPOSE_FILE` and configure:

```dotenv
CENTREON_COMMAND_DIRECTORY=/var/lib/centreon-engine/rw
CENTREON_ENGINE_GID=996
CENTREON_COMMAND_PIPES='{"1":"/run/centreon-engine/centengine.cmd"}'
CENTREON_COMMANDS_ENABLED=0
```

Use the actual FIFO directory/group ID and poller ID. Once access is configured, toggle the last value and run `docker compose up -d`. Keeping it at `0` rejects commands before any FIFO access. No metadata mount, SQL write grants or NagVis redeploy is required. The container runs as UID/GID 65534 with the specified supplementary group.

Multiple pollers require a locally accessible FIFO for each mapped poller. Remote FIFO transport is not implemented; reading remote pollers through SQL does not provide command access to them.

## Native Python

Python 3.11+ and PyMySQL:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Configure SQL credentials; quote values containing shell metacharacters.
set -a
. ./.env
set +a
.venv/bin/python files/bridge.py
```

Native mode listens on TCP 6557. Set `LIVESTATUS_TLS_CERT`, `LIVESTATUS_TLS_KEY`, `LIVESTATUS_TLS_CA` and `LIVESTATUS_TLS_SERVER_NAME` for TLS, or `LIVESTATUS_SOCKET` for a Unix socket. Native mode uses `CENTREON_ENGINE_CONFIG` for optional metadata and direct local paths in `CENTREON_COMMAND_PIPES`; Compose mount settings do not apply.

## Code and verification

| Path | Responsibility |
|---|---|
| `files/livestatus/` | Protocol, transports, waits and provider contract |
| `files/providers/centreon/` | SQL, mappings, optional authorization/configuration and FIFO commands |
| `files/bridge.py` | Wire the provider to the server |
| `ansible/`, `compose*.yml`, `scripts/` | Bridge deployment and access setup |
| `tests/` | Schema fixtures, SQL-only reads, optional features, deployment and stock PHP interoperability |

```bash
sh tests/run.sh
# Include tests against the actual stock PHP backend:
docker build -f tests/Dockerfile.nagvis -t centreon-livestatus-nagvis-tests:1.10.6 .
BRIDGE_NAGVIS_TEST_IMAGE=centreon-livestatus-nagvis-tests:1.10.6 sh tests/run.sh
```

Tests need Docker Compose and OpenSSL for deployment/TLS coverage. Compatibility is verified for the versions above, not every Livestatus extension or future NagVis release.

For the existing supervision lab only, `compose.lab.yml` joins `supervision-local` without publishing a port. Its `.env` sets `COMPOSE_FILE=compose.yml:compose.lab.yml`. The root supervision playbook passes `bridge_provision_lab_reader=true` to provision the lab's dedicated reader; normal standalone deployment never runs that helper.
