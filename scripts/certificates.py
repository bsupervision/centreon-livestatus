"""Preserve a local CA; renew the bridge certificate when fewer than 30 days remain."""
import argparse
import os
import ipaddress
import pathlib
import re
import subprocess
import tempfile

from settings import read_env

root = pathlib.Path(__file__).resolve().parents[1]
values = read_env(root / '.env') if (root / '.env').exists() else {}
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--directory', type=pathlib.Path, default=root / '.state/tls')
parser.add_argument('--hostname', default=values.get('LIVESTATUS_TLS_SERVER_NAME', 'centreon-livestatus'))
parser.add_argument('--group-readable', action='store_true', help='Use service-group permissions for a native installation')
args = parser.parse_args()
hostname = args.hostname
try:
    ipaddress.ip_address(hostname)
    identity, verify_option = 'IP:' + hostname, '-verify_ip'
except ValueError:
    if not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?', hostname):
        raise SystemExit('Invalid LIVESTATUS_TLS_SERVER_NAME')
    identity, verify_option = 'DNS:' + hostname, '-verify_hostname'
directory = args.directory
directory.mkdir(parents=True, exist_ok=True)
os.chmod(directory, 0o750 if args.group_readable else 0o700)

def openssl(*arguments):
    subprocess.run(['openssl', *map(str, arguments)], check=True, capture_output=True)

ca, ca_key = directory / 'ca.crt', directory / 'ca.key'
certificate, key = directory / 'server.crt', directory / 'server.key'
changed = False
ca_valid = ca.exists() and ca_key.exists() and subprocess.run(
    ['openssl', 'x509', '-in', str(ca), '-checkend', str(825*86400), '-noout'],
    capture_output=True).returncode == 0
if not ca_valid:
    if ca.exists():
        os.chmod(ca, 0o644)
    openssl('req', '-x509', '-newkey', 'rsa:3072', '-nodes', '-sha256', '-days', '3650',
            '-subj', '/CN=Centreon Livestatus CA', '-keyout', ca_key, '-out', ca,
            '-addext', 'basicConstraints=critical,CA:TRUE',
            '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
    changed = True
valid = certificate.exists() and key.exists() and subprocess.run(
    ['openssl', 'x509', '-in', str(certificate), '-checkend', '2592000', '-noout'],
    capture_output=True).returncode == 0
if valid:
    valid = subprocess.run(['openssl', 'verify', '-CAfile', str(ca), '-purpose', 'sslserver',
                            verify_option, hostname, str(certificate)],
                           capture_output=True).returncode == 0
if changed or not valid:
    for target in (certificate, key):
        if target.exists():
            os.chmod(target, 0o644)
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        csr, extensions = pathlib.Path(scratch)/'server.csr', pathlib.Path(scratch)/'extensions'
        extensions.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n'
                              'extendedKeyUsage=serverAuth\nsubjectAltName=DNS:centreon-livestatus,DNS:localhost,IP:127.0.0.1,' + identity + '\n')
        openssl('req', '-new', '-newkey', 'rsa:3072', '-nodes', '-sha256',
                '-subj', '/CN=' + hostname, '-keyout', key, '-out', csr)
        openssl('x509', '-req', '-in', csr, '-CA', ca, '-CAkey', ca_key, '-CAcreateserial',
                '-days', '825', '-sha256', '-extfile', extensions, '-out', certificate)
    changed = True
os.chmod(ca_key, 0o600)
# Native installations use the service group. Containers receive an individual
# readable key mount from an otherwise private host directory.
os.chmod(key, 0o640 if args.group_readable else 0o644)
os.chmod(ca, 0o644)
os.chmod(certificate, 0o644)
print('Certificates updated' if changed else 'Certificates unchanged')
