#!/usr/bin/env python3
"""Serve Livestatus over TCP, TLS or Unix sockets; providers supply the data."""
import logging
import os
import pathlib
import socket
import socketserver
import ssl
import threading

from .errors import QueryError, SourceError
from .service import QueryService


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(30)
        while True:
            lines, size = [], 0
            try:
                while True:
                    raw = self.rfile.readline(65537)
                    if not raw:
                        if lines:
                            break  # Livestatus also supports a write-side shutdown.
                        return
                    size += len(raw)
                    if size > 65536:
                        raise QueryError('Query too large')
                    if raw in (b'\n', b'\r\n'):
                        break
                    line = raw.decode('utf-8').rstrip('\r\n')
                    if not lines and line.startswith('COMMAND '):
                        self.server.service.command(line)
                        # NagVis commands have one newline and expect no response.
                        break
                    lines.append(line)
                if not lines:
                    continue
                result = self.server.service.execute('\n'.join(lines))
                status, body = 200, result.body
            except SourceError as error:
                status, body = 503, str(error).encode()
            except (QueryError, ValueError) as error:
                status = error.code if isinstance(error, QueryError) else 400
                body = str(error).encode()
            except TimeoutError:
                if not lines:
                    return
                status, body = 451, b'Query transfer timed out before the terminating newline'
            except (OSError, UnicodeError):
                return
            except Exception as error:
                logging.warning('Query failed (%s)', type(error).__name__)
                status, body = 500, b'Bridge query failed'
            if not lines:
                logging.warning('External command rejected: %s', body.decode())
                return
            framed = any(line.strip() == 'ResponseHeader: fixed16' for line in lines)
            keepalive = any(line.strip() == 'KeepAlive: on' for line in lines)
            try:
                if framed:
                    self.wfile.write(f'{status:03d} {len(body):11d}\n'.encode())
                self.wfile.write(body)
                self.wfile.flush()
            except OSError:
                return
            if not framed or not keepalive or status != 200:
                return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, provider, tls=None):
        self.service = QueryService(provider)
        self.tls = tls
        self.slots = threading.BoundedSemaphore(64)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            if self.tls:
                request.settimeout(5)
                request = self.tls.wrap_socket(request, server_side=True)
            super().process_request_thread(request, address)
        except (ssl.SSLError, OSError):
            request.close()
        finally:
            self.slots.release()


class UnixServer(Server):
    address_family = socket.AF_UNIX


def configured_server(provider):
    """Select the configured transport without selecting a data provider."""
    path = os.getenv('LIVESTATUS_SOCKET')
    if path:
        address = pathlib.Path(path)
        if address.exists() and not address.is_socket():
            raise ValueError('Livestatus socket path already contains a different file')
        address.unlink(missing_ok=True)
        server = UnixServer(path, provider)
        os.chmod(path, 0o660)
        return server
    context = None
    if os.getenv('LIVESTATUS_TLS_CERT'):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(os.environ['LIVESTATUS_TLS_CERT'], os.environ['LIVESTATUS_TLS_KEY'])
    address = os.getenv('LIVESTATUS_BIND_ADDRESS', '0.0.0.0')
    port = int(os.getenv('LIVESTATUS_PORT', '6557'))
    return Server((address, port), provider, tls=context)
