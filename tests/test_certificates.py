import os
import pathlib
import subprocess
import tempfile
import unittest


class CertificateTests(unittest.TestCase):
    def test_certificate_renewal_preserves_ca_and_handles_readonly_existing_files(self):
        import shutil
        source = pathlib.Path(__file__).resolve().parents[1]/'scripts/certificates.py'
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root/'scripts').mkdir()
            script = root/'scripts/certificates.py'
            shutil.copyfile(source,script)
            shutil.copyfile(source.with_name('settings.py'), root/'scripts/settings.py')
            first = subprocess.check_output(['python3',str(script)],text=True)
            self.assertIn('Certificates updated',first)
            certs = root/'.state/tls'
            ca = (certs/'ca.crt').read_bytes()
            self.assertIn('Certificates unchanged',subprocess.check_output(['python3',str(script)],text=True))
            for hostname, option in [('bridge.example.net', '-verify_hostname'), ('192.0.2.10', '-verify_ip')]:
                (root/'.env').write_text('LIVESTATUS_TLS_SERVER_NAME=' + hostname + '\n')
                self.assertIn('Certificates updated', subprocess.check_output(['python3',str(script)],text=True))
                subprocess.run(['openssl', 'verify', '-CAfile', str(certs/'ca.crt'),
                                option, hostname, str(certs/'server.crt')], check=True, capture_output=True)
                self.assertEqual((certs/'ca.crt').read_bytes(), ca)
            # Simulate an expired/invalid server certificate and files from the
            # previous deployment, whose permissions were read-only on the host.
            (certs/'server.crt').write_bytes(ca)
            for target in ('server.crt','server.key'):
                os.chmod(certs/target,0o444)
            self.assertIn('Certificates updated',subprocess.check_output(['python3',str(script)],text=True))
            self.assertEqual((certs/'ca.crt').read_bytes(),ca)
            self.assertIn('Certificates unchanged',subprocess.check_output(['python3',str(script)],text=True))
