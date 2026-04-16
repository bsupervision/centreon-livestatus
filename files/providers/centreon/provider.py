"""Centreon implementation of the product-independent Livestatus contract."""
from livestatus.contracts import ExternalCommand, QuerySpec
from livestatus.errors import QueryError

from .events import event_token
from .mapping import CentreonSnapshot
from .repository import Repository


class CentreonProvider:
    def __init__(self, repository: Repository):
        self.repository = repository

    @classmethod
    def from_environment(cls):
        return cls(Repository.from_environment())

    def snapshot(self) -> CentreonSnapshot:
        return self.repository.snapshot()

    def refresh(self) -> CentreonSnapshot:
        self.repository.invalidate()
        return self.repository.snapshot()

    def materialize(self, spec: QuerySpec, snapshot: CentreonSnapshot) -> CentreonSnapshot:
        if spec.table in ('log', 'statehist'):
            return self.repository.history(spec, snapshot)
        return snapshot

    def event_token(self, trigger: str, snapshot: CentreonSnapshot) -> object:
        return event_token(snapshot, trigger, self.repository)

    def command(self, command: ExternalCommand) -> None:
        raise QueryError('External commands are disabled')
