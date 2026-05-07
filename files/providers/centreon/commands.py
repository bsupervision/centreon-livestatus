"""Route Centreon external commands to native poller FIFOs."""
import json
import os
import stat

from livestatus.errors import QueryError, SourceError


class EngineCommands:
    def __init__(self, source, paths, enabled=True):
        self.source, self.paths, self.enabled = source, paths, enabled

    @classmethod
    def from_environment(cls, source):
        return cls(source, json.loads(os.getenv('CENTREON_COMMAND_PIPES', '{}')),
                   os.getenv('CENTREON_COMMANDS_ENABLED', '0') == '1')

    def submit(self, external):
        if not self.enabled:
            raise QueryError('External commands are disabled')
        command, name = external.body, external.name
        fields = command.split(';')
        snapshot = self.source.snapshot()
        hosts = snapshot.tables['hosts']
        # Single-poller lab: all commands go to its FIFO. For multiple pollers,
        # resolve a host target; global commands are sent to every running core.
        running = {str(row['instance_id']) for row in snapshot.tables['status'] if row['running']}
        if name in ('DEL_HOST_COMMENT', 'DEL_SVC_COMMENT', 'DEL_HOST_DOWNTIME', 'DEL_SVC_DOWNTIME') and len(fields) > 1:
            table = 'comments' if name.endswith('COMMENT') else 'downtimes'
            rows = [row for row in snapshot.tables[table] if str(row['id']) == fields[1]
                    and row['is_service'] == int('SVC' in name)]
            if len(rows) != 1:
                raise QueryError('Missing or ambiguous comment/downtime command target')
            targets = {str(rows[0]['host_instance_id'])}
            fields[1] = str(rows[0]['_native_id'])
        elif 'HOSTGROUP' in name and len(fields) > 1:
            targets = {str(host['instance_id']) for host in hosts if fields[1] in host['groups']}
        elif ('SERVICEGROUP' in name or 'SVCGROUP' in name) and len(fields) > 1:
            ids = {row['host_id'] for row in snapshot.tables['services'] if fields[1] in row['groups']}
            targets = {str(host['instance_id']) for host in hosts if host['host_id'] in ids}
        elif 'CONTACT' in name or name.startswith('CHANGE_GLOBAL_'):
            targets = running
        elif any(word in name for word in ('HOST', 'SVC', 'SERVICE')) and len(fields) > 1:
            targets = {str(host['instance_id']) for host in hosts if host['name'] == fields[1]}
            if not targets:
                raise QueryError('Unknown command target; poller cannot be resolved')
        else:
            targets = running
        if not targets or any(target not in self.paths for target in targets):
            raise SourceError('Command FIFO is not configured for every target poller')
        trigger_field = 6 if name == 'SCHEDULE_SVC_DOWNTIME' else 5 if (
            name.startswith('SCHEDULE_') and name.endswith('_DOWNTIME')) else None
        if trigger_field is not None and len(fields) > trigger_field and fields[trigger_field] != '0':
            triggers = [row for row in snapshot.tables['downtimes'] if str(row['id']) == fields[trigger_field]]
            if len(triggers) != 1 or targets != {str(triggers[0]['host_instance_id'])}:
                raise QueryError('Downtime trigger must exist on the target poller')
            fields[trigger_field] = str(triggers[0]['_native_id'])
        command = ';'.join(fields)
        payload = (command + '\n').encode()
        # Validate/open every target first; never block waiting for an absent Engine.
        descriptors = []
        try:
            for target in sorted(targets):
                path = self.paths[target]
                if not stat.S_ISFIFO(os.stat(path).st_mode):
                    raise SourceError('Command path must be an Engine FIFO')
                fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                descriptors.append(fd)
                if len(payload) > os.fpathconf(fd, 'PC_PIPE_BUF'):
                    raise QueryError('Command exceeds atomic FIFO write size')
            for fd in descriptors:
                if os.write(fd, payload) != len(payload):
                    raise SourceError('Incomplete Engine command write')
            self.source.invalidate()
            self.source.command_generation += 1
        except OSError as error:
            raise SourceError('Engine command FIFO unavailable') from error
        finally:
            for fd in descriptors:
                os.close(fd)
