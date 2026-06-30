# Centreon Livestatus bridge

Centreon SQL → Python bridge → stock NagVis `mklivestatus` backend.

Tested with Centreon 24.10.12 and NagVis 1.10.6. No application patches or Centreon API credentials. Default monitoring reads states, groups, topology, custom variables, comments, downtime and history through SQL. Commands and contact-based filtering are disabled; Engine files are not required.

## Deployment

Guides in French:

- [Install the native server](docs/installation-native.md): prerequisites, SQL account, network access, environment and Ansible/systemd deployment.
- [Migrate NagVis from the PHP backend](docs/migration-nagvis.md): preserve backend IDs and maps, configure TLS, refresh every five seconds, verify and roll back.

The native playbook deploys the bridge only. NagVis uses its shipped `mklivestatus` backend; its configuration is managed separately. Commands and Centreon contact filtering remain disabled by default.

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
