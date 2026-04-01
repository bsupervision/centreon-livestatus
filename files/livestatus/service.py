"""Shared request lifecycle, independent of a monitoring product or transport."""
import time
from dataclasses import dataclass

from .contracts import ExternalCommand, Provider
from .errors import QueryError
from .lql import Query
from .waiting import wait


@dataclass(frozen=True)
class QueryResult:
    rows: list
    body: bytes


class QueryService:
    def __init__(self, provider: Provider):
        self.provider = provider

    def execute(self, request: str) -> QueryResult:
        snapshot = self.provider.snapshot()
        parsed = Query(request, snapshot.catalog)
        snapshot = wait(self.provider, parsed, snapshot)
        started = time.monotonic()
        snapshot = self.provider.materialize(parsed.spec, snapshot)
        rows = parsed.evaluate(snapshot)
        body = parsed.encode(rows)
        if time.monotonic() - started > parsed.timelimit:
            raise QueryError('Query time limit exceeded', 413)
        return QueryResult(rows, body)

    def command(self, line: str) -> None:
        self.provider.command(ExternalCommand.parse(line))


def query(provider: Provider, request: str):
    return QueryService(provider).execute(request).rows
