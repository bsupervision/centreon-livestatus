import os
import pathlib
import tempfile
import unittest

from fixture import Fixture
from livestatus.contracts import ExternalCommand
from livestatus.errors import QueryError
from livestatus.service import query
from providers.centreon.commands import EngineCommands


class CommandTests(unittest.TestCase):
    def test_commands_are_forwarded_atomically_and_read_only_toggle(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(pathlib.Path(directory,'commands'))
            os.mkfifo(path)
            reader = os.open(path,os.O_RDONLY|os.O_NONBLOCK)
            try:
                source = Fixture()
                commands = EngineCommands(source.repository,{'1':path},True)
                commands.submit(ExternalCommand.parse('COMMAND [1000] ACKNOWLEDGE_SVC_PROBLEM;lab;critical;2;0;0;admin;Investigating'))
                self.assertEqual(os.read(reader,4096),b'[1000] ACKNOWLEDGE_SVC_PROBLEM;lab;critical;2;0;0;admin;Investigating\n')
                self.assertEqual(source.repository.invalidations,1)
                with self.assertRaises(QueryError):
                    commands.submit(ExternalCommand.parse('COMMAND [1000] ENABLE_NOTIFICATIONS\nInjected'))
                with self.assertRaises(QueryError):
                    EngineCommands(source.repository,{'1':path},False).submit(ExternalCommand.parse('COMMAND [1000] ENABLE_NOTIFICATIONS'))
            finally:
                os.close(reader)

    def test_multipoller_ids_and_delete_command_translation(self):
        source = Fixture()
        source.repository.raw['hosts'][1]['instance_id'] = 2
        source.repository.raw['instances'].append(dict(instance_id=2,name='Remote',running=1,start_time=900))
        source.repository.raw['comments'].append(dict(comment_id=999,internal_id=8,host_id=2,service_id=0,author='monitor',data='Other poller'))
        identifier = (2 << 32) | 8
        self.assertEqual(query(source, 'GET comments\nColumns: id'), [[8],[identifier]])
        with tempfile.TemporaryDirectory() as directory:
            path = str(pathlib.Path(directory)/'fifo')
            os.mkfifo(path)
            reader = os.open(path,os.O_RDONLY|os.O_NONBLOCK)
            try:
                EngineCommands(source.repository,{'2':path}).submit(ExternalCommand.parse(f'COMMAND [1000] DEL_HOST_COMMENT;{identifier}'))
                self.assertEqual(os.read(reader,4096),b'[1000] DEL_HOST_COMMENT;8\n')
            finally:
                os.close(reader)

    def test_multipoller_downtime_trigger_translation_and_cross_poller_rejection(self):
        source = Fixture()
        source.repository.raw['hosts'][1]['instance_id'] = 2
        source.repository.raw['instances'].append(dict(instance_id=2,name='Remote',running=1,start_time=900))
        source.repository.raw['downtimes'].append(dict(downtime_id=999,internal_id=7,host_id=2,service_id=0,
                                          start_time=900,end_time=2000,author='monitor',comment_data='Remote'))
        identifier = (2 << 32) | 7
        with tempfile.TemporaryDirectory() as directory:
            path = str(pathlib.Path(directory)/'fifo')
            os.mkfifo(path)
            reader = os.open(path,os.O_RDONLY|os.O_NONBLOCK)
            try:
                commands = EngineCommands(source.repository,{'2':path})
                commands.submit(ExternalCommand.parse(f'COMMAND [1000] SCHEDULE_HOST_DOWNTIME;router;1000;1100;1;{identifier};100;admin;Test'))
                self.assertEqual(os.read(reader,4096),b'[1000] SCHEDULE_HOST_DOWNTIME;router;1000;1100;1;7;100;admin;Test\n')
                with self.assertRaises(QueryError):
                    commands.submit(ExternalCommand.parse('COMMAND [1000] SCHEDULE_HOST_DOWNTIME;router;1000;1100;1;7;100;admin;Test'))
            finally:
                os.close(reader)
