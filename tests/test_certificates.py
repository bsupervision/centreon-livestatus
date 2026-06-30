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
            first = subprocess.check_output(['python3',str(script)],text=True)
            self.assertIn('Certificates updated',first)
            certs = root/'.state/tls'
            ca = (certs/'ca.crt').read_bytes()
            self.assertIn('Certificates unchanged',subprocess.check_output(['python3',str(script)],text=True))
            # Simulate an expired/invalid server certificate and files from the
            # previous deployment, whose permissions were read-only on the host.
            (certs/'server.crt').write_bytes(ca)
            for target in ('server.crt','server.key'):
                os.chmod(certs/target,0o444)
            self.assertIn('Certificates updated',subprocess.check_output(['python3',str(script)],text=True))
            self.assertEqual((certs/'ca.crt').read_bytes(),ca)
            self.assertIn('Certificates unchanged',subprocess.check_output(['python3',str(script)],text=True))
