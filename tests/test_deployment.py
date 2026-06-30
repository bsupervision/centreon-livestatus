"""Exercise clean-install settings without starting or modifying services."""
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class DeploymentTests(unittest.TestCase):
    def compose(self, files, settings=''):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for name in files:
                shutil.copyfile(ROOT/name, root/name)
            (root/'.env').write_text('CENTREON_DB_HOST=database.example.net\n'
                                    'CENTREON_DB_PASSWORD=existing-password\n'
                                    'COMPOSE_FILE=' + ':'.join(files) + '\n' + settings)
            result = subprocess.run(['docker', 'compose', '--project-directory', directory,
                                     'config', '--format', 'json'], cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    @unittest.skipUnless(shutil.which('docker'), 'Docker Compose is required')
    def test_standalone_needs_no_existing_network_or_engine_volumes(self):
        config = self.compose(['compose.yml'])
        service = config['services']['centreon-livestatus']
        self.assertFalse(any(n.get('external') for n in config['networks'].values()))
        self.assertFalse(config.get('volumes'))
        self.assertEqual({v['target'] for v in service['volumes']},
                         {'/run/tls/ca.crt', '/run/tls/server.crt', '/run/tls/server.key'})
        self.assertEqual(service['environment']['CENTREON_COMMANDS_ENABLED'], '0')
        self.assertEqual(service['environment']['CENTREON_AUTH_ENABLED'], '0')
        self.assertEqual(service['environment']['CENTREON_INTERVAL_LENGTH'], '60')
        self.assertNotIn('CENTREON_ENGINE_CONFIG', service['environment'])
        self.assertEqual(json.loads(service['environment']['CENTREON_COMMAND_PIPES']), {})
        self.assertEqual(service['ports'][0]['host_ip'], '127.0.0.1')

    @unittest.skipUnless(shutil.which('docker'), 'Docker Compose is required')
    def test_lab_matches_five_second_engine_units(self):
        config = self.compose(['compose.yml', 'compose.lab.yml'])
        service = config['services']['centreon-livestatus']
        self.assertEqual(service['environment']['CENTREON_INTERVAL_LENGTH'], '5')
        self.assertEqual(service['environment']['CENTREON_CACHE_TTL'], '1')
        self.assertFalse(service.get('ports'))

    @unittest.skipUnless(shutil.which('docker'), 'Docker Compose is required')
    def test_metadata_and_command_mounts_are_independent(self):
        metadata = self.compose(['compose.yml', 'compose.metadata.yml'],
                                'CENTREON_ENGINE_DIRECTORY=/srv/engine-config\n')
        service = metadata['services']['centreon-livestatus']
        self.assertEqual(service['environment']['CENTREON_COMMANDS_ENABLED'], '0')
        mounts = {v['target']: v for v in service['volumes']}
        self.assertTrue(mounts['/etc/centreon-engine']['read_only'])
        self.assertNotIn('/run/centreon-engine', mounts)
        commands = self.compose(['compose.yml', 'compose.commands.yml'],
                                'CENTREON_COMMAND_DIRECTORY=/srv/engine-rw\nCENTREON_ENGINE_GID=123\n'
                                'CENTREON_COMMANDS_ENABLED=1\n'
                                'CENTREON_COMMAND_PIPES=\'{"1":"/run/centreon-engine/centengine.cmd"}\'\n')
        service = commands['services']['centreon-livestatus']
        self.assertEqual(service['environment']['CENTREON_COMMANDS_ENABLED'], '1')
        self.assertNotIn('CENTREON_ENGINE_CONFIG', service['environment'])
        self.assertEqual(json.loads(service['environment']['CENTREON_COMMAND_PIPES']),
                         {'1': '/run/centreon-engine/centengine.cmd'})
        combined = self.compose(['compose.yml', 'compose.metadata.yml', 'compose.commands.yml'],
                                'CENTREON_ENGINE_DIRECTORY=/srv/engine-config\n'
                                'CENTREON_COMMAND_DIRECTORY=/srv/engine-rw\nCENTREON_ENGINE_GID=123\n')
        service = combined['services']['centreon-livestatus']
        self.assertEqual(service['group_add'], ['123'])
        self.assertTrue({'/etc/centreon-engine', '/run/centreon-engine'} <=
                        {v['target'] for v in service['volumes']})

    def test_credentials_require_an_existing_account_outside_the_lab(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root/'scripts').mkdir()
            for name in ('credentials.py', 'settings.py'):
                shutil.copyfile(ROOT/'scripts'/name, root/'scripts'/name)
            script = ['python3', str(root/'scripts/credentials.py')]
            result = subprocess.run(script, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root/'.env').exists())
            text = "CENTREON_DB_HOST=db\nCENTREON_DB_USER=reader\nCENTREON_DB_PASSWORD='existing $password'\n"
            (root/'.env').write_text(text)
            result = subprocess.run(script, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root/'.env').read_text(), text)
            self.assertNotIn('password', result.stdout)

    def test_default_grants_exclude_contacts_and_writes(self):
        script = ['python3', str(ROOT/'scripts/grants.py'), '--host', '192.0.2.20']
        sql = subprocess.check_output(script, text=True)
        self.assertTrue(all(line.startswith('GRANT SELECT ON ') for line in sql.splitlines()))
        self.assertNotIn('contact', sql)
        self.assertNotIn('acl', sql)
        self.assertIn('`centreon_storage`.`customvariables`', sql)
        extended = subprocess.check_output(script + ['--auth'], text=True)
        self.assertIn('`contact_alias`', extended)
        self.assertNotIn('`contact_passwd`', extended)
