"""Internal bridge client used by live verification and operational queries."""
import json
import os
import socket
import ssl


def connect(timeout=30):
    path = os.getenv('LIVESTATUS_SOCKET')
    if path:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(path)
        except OSError:
            sock.close()
            raise
        return sock
    host = os.getenv('LIVESTATUS_BIND_ADDRESS', '127.0.0.1')
    if host == '0.0.0.0':
        host = '127.0.0.1'
    sock = socket.create_connection((host, int(os.getenv('LIVESTATUS_PORT', '6557'))), timeout)
    try:
        if os.getenv('LIVESTATUS_TLS_CERT'):
            context = ssl.create_default_context(cafile=os.environ['LIVESTATUS_TLS_CA'])
            sock = context.wrap_socket(sock, server_hostname=os.getenv('LIVESTATUS_TLS_SERVER_NAME', 'localhost'))
    except Exception:
        sock.close()
        raise
    return sock


def request(text):
    with connect() as sock:
        sock.sendall((text.rstrip() + '\nOutputFormat: json\nResponseHeader: fixed16\n\n').encode())
        with sock.makefile('rb') as stream:
            header = stream.read(16)
            if len(header) != 16:
                raise RuntimeError('Incomplete Livestatus response')
            body = stream.read(int(header[4:15]))
            if header[:3] != b'200':
                raise RuntimeError(body.decode())
            return json.loads(body)
