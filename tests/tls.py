"""Temporary certificates for socket tests."""
import pathlib
import subprocess


def make_certificates(directory: pathlib.Path):
    def openssl(*arguments):
        subprocess.run(['openssl', *map(str, arguments)], check=True, capture_output=True)

    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-sha256', '-days', '1',
            '-subj', '/CN=Bridge test CA', '-keyout', directory/'ca.key', '-out', directory/'ca.crt',
            '-addext', 'basicConstraints=critical,CA:TRUE',
            '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
    openssl('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-sha256',
            '-subj', '/CN=localhost', '-keyout', directory/'server.key', '-out', directory/'server.csr')
    extensions = directory/'extensions'
    extensions.write_text('basicConstraints=critical,CA:FALSE\n'
                          'keyUsage=critical,digitalSignature,keyEncipherment\n'
                          'extendedKeyUsage=serverAuth\n'
                          'subjectAltName=DNS:localhost,DNS:centreon-livestatus,IP:127.0.0.1\n')
    openssl('x509', '-req', '-in', directory/'server.csr', '-CA', directory/'ca.crt',
            '-CAkey', directory/'ca.key', '-CAcreateserial', '-days', '1', '-sha256',
            '-extfile', extensions, '-out', directory/'server.crt')
    return directory
