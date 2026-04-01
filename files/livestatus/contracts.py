"""Provider boundary: normalized tables, demand loading, events and commands."""
import re
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from .errors import QueryError


@dataclass(frozen=True)
class QuerySpec:
    """Safe demand-loading hints; the core still evaluates every predicate."""
    table: str
    filter_expressions: tuple[str, ...]
    simple_filters: bool
    time_offset: int


@dataclass(frozen=True)
class ExternalCommand:
    body: str
    name: str

    @classmethod
    def parse(cls, line: str):
        match = re.fullmatch(r'COMMAND (\[\d+\] ([A-Z][A-Z0-9_]*)(?:;[^\r\n\x00]*)?)', line)
        if not match:
            raise QueryError('Invalid external command')
        return cls(*match.groups())


class Snapshot(Protocol):
    catalog: Mapping[str, Mapping[str, str]]

    def view(self, user: str | None = None) -> Mapping[str, Sequence[Mapping[str, Any]]]: ...


class Provider(Protocol):
    def snapshot(self) -> Snapshot: ...
    def refresh(self) -> Snapshot: ...
    def materialize(self, spec: QuerySpec, snapshot: Snapshot) -> Snapshot: ...
    def event_token(self, trigger: str, snapshot: Snapshot) -> object: ...
    def command(self, command: ExternalCommand) -> None: ...
