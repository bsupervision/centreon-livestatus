#!/usr/bin/env python3
"""Composition entrypoint: Centreon provider + Livestatus server."""
import logging
import sys

from livestatus.server import configured_server
from providers.centreon import CentreonProvider
from providers.centreon.health import healthcheck


def main():
    if '--healthcheck' in sys.argv:
        healthcheck()
        return
    logging.basicConfig(level=logging.INFO)
    provider = CentreonProvider.from_environment()
    with configured_server(provider) as server:
        logging.info('Centreon Livestatus bridge ready')
        server.serve_forever()


if __name__ == '__main__':
    main()
