# Centreon Livestatus bridge

Centreon SQL → Python bridge → stock NagVis `mklivestatus` backend.

Tested with Centreon 24.10.12 and NagVis 1.10.6. No application patches or Centreon API credentials. Default monitoring reads states, groups, topology, custom variables, comments, downtime and history through SQL. Commands and contact-based filtering are disabled; Engine files are not required.

## Native deployment

On the bridge host: Linux with systemd, Python 3.11+ with venv/pip support, and OpenSSL. On your workstation: Ansible and SSH/sudo access to that host. The playbook uses sudo to install the service; the running bridge uses a dedicated unprivileged account.

```bash
cp .env.native.example .env.native
# Fill in SQL credentials, listener address and certificate hostname.
python3 scripts/grants.py --host BRIDGE_SOURCE_IP > grants.sql
# Have the DBA create the account and apply grants.sql first.
ansible-playbook -i 'bridge.example.net,' -u deploy ansible/native.yml
```

Add `-K` if sudo requires a password. For a local installation, use `-i localhost, -c local`. If the default Python is older than 3.11, install a supported interpreter and pass `-e bridge_python=/usr/bin/python3.11`.

The playbook installs code and a virtualenv under `/opt/centreon-livestatus`, the private environment at `/etc/centreon-livestatus/bridge.env`, TLS files under `/etc/centreon-livestatus/tls`, and the `centreon-livestatus` systemd service. It enables the service on boot, restarts it when configuration/code changes, and checks the TLS listener against live Centreon data. Rerunning also renews a server certificate with fewer than 30 days remaining, preserving the CA.

| Native variable | Meaning |
|---|---|
| `CENTREON_DB_HOST`, `CENTREON_DB_PORT` | MariaDB endpoint, reachable from the bridge |
| `CENTREON_DB_USER`, `CENTREON_DB_PASSWORD` | Existing SELECT-only account |
| `CENTREON_STORAGE_DB`, `CENTREON_CONFIG_DB` | Database names; defaults `centreon_storage` and `centreon` |
| `LIVESTATUS_BIND_ADDRESS`, `LIVESTATUS_PORT` | Local IPv4 listener; use the host's private address for remote NagVis |
| `LIVESTATUS_TLS_SERVER_NAME` | Hostname/IP NagVis uses, included in the certificate |
| `LIVESTATUS_TLS_CERT`, `LIVESTATUS_TLS_KEY`, `LIVESTATUS_TLS_CA` | Native TLS paths from `.env.native.example` |
| `CENTREON_CACHE_TTL`, `CENTREON_HISTORY_MAX_ROWS` | Cache seconds and history row limit; keep the defaults initially |
| `CENTREON_INTERVAL_LENGTH` | Engine time unit in seconds, matching Centreon's Interval Length setting; default `60`, local fast demo `5` |

`COMPOSE_FILE`, Docker network/volume variables and container mount paths do not apply to native deployment.

```bash
sudo systemctl status centreon-livestatus
sudo journalctl -u centreon-livestatus -n 50
```

Edit `.env.native` and rerun Ansible for configuration changes. For manual deployments, `files/bridge.py` also runs directly in a virtualenv with the same exported environment.

## Database and network access

Create a dedicated MariaDB account restricted to the bridge's source address. `scripts/grants.py` prints only the required SELECT grants, with no password or account creation. Pass `--user`, `--storage` and `--config` for nondefault names. The bridge never receives database administration credentials.

Allow bridge → MariaDB on TCP 3306 and NagVis → bridge on TCP 6557, or your configured ports. Restrict the listener to trusted NagVis clients; TLS verifies the server, not client identities.

## Connect NagVis

Copy `/etc/centreon-livestatus/tls/ca.crt` to the NagVis host, then configure its normal backend:

```ini
[backend_centreon]
backendtype="mklivestatus"
socket="tcp-tls:bridge.example.net:6557"
verify_tls_peer=1
verify_tls_ca_path="/etc/nagvis/bridge-ca.crt"
timeout=30
```

The hostname must match `LIVESTATUS_TLS_SERVER_NAME`. Select this backend for your maps and keep NagVis's existing user/map permissions. No NagVis rebuild is needed. Certificate renewal preserves the CA; CA replacement requires updating NagVis's trust file.

## Optional native features

| Feature | Configuration | Additional access |
|---|---|---|
| Centreon `AuthUser` filtering | `CENTREON_AUTH_ENABLED=1`; apply grants generated with `--auth` | SELECT on ACL tables and six contact columns |
| Engine metadata: contacts/groups, command/time-period definitions, macro fallback | `CENTREON_ENGINE_CONFIG=/etc/centreon-engine` | Read generated Engine configuration |
| Acknowledgments, downtime and other commands | `CENTREON_COMMANDS_ENABLED=1` and `CENTREON_COMMAND_PIPES='{"1":"/var/lib/centreon-engine/rw/centengine.cmd"}'` | Write the local poller's FIFO |

These features are independent. For filesystem permissions, pass the Engine group through the Ansible variable `bridge_supplementary_groups`, e.g. `-e '{"bridge_supplementary_groups":["centreon-engine"]}'`. For commands, also set `bridge_write_paths` to the FIFO directories allowed by the systemd sandbox. Use the actual group, paths and poller IDs. Keeping `CENTREON_COMMANDS_ENABLED=0` rejects commands before any FIFO access.

SQL ACLs do not need Engine files. Monitoring-contact filtering additionally needs Engine metadata. Disabled authorization rejects `AuthUser` requests. Metadata tables are absent from `GET columns` until enabled; direct requests for them fail. An explicitly configured metadata directory must exist and be readable.

Multiple pollers require locally accessible FIFOs for commands; remote FIFO transport is not implemented. Reading remote pollers through SQL does not provide command access to them.

## Container deployment

Retained for the local supervision lab. Use `.env.example` and `ansible/deploy.yml` with Docker Compose. Certificates live in `.state/tls`; the image runs as UID/GID 65534. Optional overlays `compose.metadata.yml` and `compose.commands.yml` supply mounts; their settings are documented in `.env.example` and require Compose with `!override`/`!reset` support.

The lab uses `COMPOSE_FILE=compose.yml:compose.lab.yml` to join `supervision-local` without publishing a port. Only its root playbook passes `bridge_provision_lab_reader=true`; native deployment never runs that database helper.

## Code and tests

`files/livestatus/` owns protocol/transports; `files/providers/centreon/` owns SQL, mappings and optional features. `files/bridge.py` wires them together. Deployment lives under `ansible/` and `scripts/`.

```bash
sh tests/run.sh
# Include stock NagVis PHP interoperability tests using the optional test image:
BRIDGE_NAGVIS_TEST_IMAGE=centreon-livestatus-nagvis-tests:1.10.6 sh tests/run.sh
```

Build that optional image with `tests/Dockerfile.nagvis`. Docker-specific tests are skipped when their tools/image are unavailable. Native tests exercise configurable listeners, TLS, health checks and certificate permissions. Compatibility is verified for the versions above, not every Livestatus extension or future NagVis release.
