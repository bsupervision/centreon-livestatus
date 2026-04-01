"""Livestatus query parsing/evaluation; no client text is interpolated into SQL."""
import csv
import io
import json
import operator
import re
import shlex
import statistics
import time

from .errors import QueryError
from .contracts import QuerySpec


OPS = {'=': operator.eq, '<': operator.lt, '>': operator.gt,
       '<=': operator.le, '>=': operator.ge}
AGGREGATES = {'sum', 'min', 'max', 'avg', 'std', 'suminv', 'avginv'}
TIME_COLUMNS = {'time', 'from', 'until', 'entry_time', 'expire_time', 'start_time',
                'end_time', 'program_start', 'last_alive', 'last_check', 'next_check',
                'last_notification', 'next_notification', 'last_state_change',
                'last_hard_state_change', 'last_time_up', 'last_time_down',
                'last_time_unreachable', 'last_time_ok', 'last_time_warning',
                'last_time_critical', 'last_time_unknown', 'last_command_check',
                'last_log_rotation', 'actual_start_time', 'actual_end_time'}


def is_time(name):
    return name in TIME_COLUMNS or any(name.endswith('_' + key) for key in TIME_COLUMNS)


def column(name, catalog):
    if name == 'service_description' and 'description' in catalog:
        name = 'description'
    base, _, key = name.partition('.') if '.' in name else name.partition(':')
    if base not in catalog or (key and catalog[base] not in ('dict', 'list')):
        raise QueryError(f'Unknown column: {name}')
    return name


def kind_of(name, catalog):
    base, _, key = name.partition('.') if '.' in name else name.partition(':')
    return 'string' if key else catalog[base]


def value_of(row, name):
    base, _, key = name.partition('.') if '.' in name else name.partition(':')
    value = row[base]
    if not key:
        return value
    if isinstance(value, dict):
        return value.get(key, '')
    try:
        return value[int(key)]
    except (IndexError, ValueError):
        return ''


def predicate(expression, catalog):
    parts = expression.split(maxsplit=2)
    if len(parts) < 2:
        raise QueryError('Invalid filter')
    name, op = column(parts[0], catalog), parts[1]
    expected = parts[2] if len(parts) == 3 else ''
    negate = op.startswith('!')
    op = op.lstrip('!')
    if op not in (*OPS, '~', '~~', '=~'):
        raise QueryError('Unknown filter operator')
    kind = kind_of(name, catalog)
    if kind == 'dict':
        try:
            lexer = shlex.shlex(expected, posix=True)
            lexer.whitespace_split = True
            lexer.commenters = ''
            key = next(lexer)
            expected = ' '.join(lexer)
        except (StopIteration, ValueError) as error:
            raise QueryError('Dictionary filter requires a key and value') from error
        name, kind = name + '.' + key, 'string'
    try:
        pattern = re.compile(expected, re.IGNORECASE if op == '~~' else 0) if op in ('~', '~~') and kind not in ('int', 'float') else None
    except re.error as error:
        raise QueryError('Invalid regular expression') from error
    if kind in ('int', 'float'):
        try:
            expected = float(expected)
        except ValueError as error:
            raise QueryError('Numeric filter requires a number') from error

    def compare(row):
        actual = value_of(row, name)
        if isinstance(actual, list):
            if op == '=':
                if expected != '':
                    raise QueryError('List equality tests emptiness; use >= for membership')
                result = len(actual) == 0
            elif op in ('>=', '<', '<=', '>'):
                values = [str(value) for value in actual]
                target = str(expected)
                if op in ('<=', '>'):
                    values, target = [v.casefold() for v in values], target.casefold()
                result = (target in values) if op in ('>=', '<=') else (target not in values)
            elif pattern:
                result = any(pattern.search(str(value)) is not None for value in actual)
            else:
                raise QueryError('Unsupported list operator')
        elif kind in ('int', 'float') and op in ('~', '~~', '=~'):
            actual, mask = int(actual), int(expected)
            result = ((actual & mask) == mask if op == '~' else
                      (actual & mask) == actual if op == '=~' else bool(actual & mask))
        elif pattern:
            result = pattern.search(str(actual)) is not None
        elif op == '=~':
            result = str(actual).casefold() == str(expected).casefold()
        else:
            result = OPS[op](actual, expected)
        return bool(result) != negate
    return compare


def combine(stack, count, any_match=False):
    count = int(count)
    if count < 1 or count > len(stack):
        raise QueryError('Invalid predicate combination')
    children = stack[-count:]
    del stack[-count:]
    stack.append(lambda row: (any if any_match else all)(f(row) for f in children))


def negate(stack, count=''):
    count = int(count or 1)
    if count < 1 or count > len(stack):
        raise QueryError('Invalid predicate negation')
    for index in range(len(stack) - count, len(stack)):
        child = stack[index]
        stack[index] = lambda row, child=child: not child(row)


class Query:
    @property
    def spec(self):
        return QuerySpec(self.table, tuple(self.filter_expressions), self.simple_filters, self.time_offset)

    def __init__(self, request, catalog):
        lines = request.splitlines()
        if not lines or not lines[0].startswith('GET '):
            raise QueryError('Expected GET <table>', 452)
        self.table = lines[0][4:]
        if self.table not in catalog:
            raise QueryError(f'Unknown table: {self.table}', 404)
        valid = catalog[self.table]
        self.columns, self.filters, self.stats, self.orders = [], [], [], []
        self.format, self.headers, self.separators = 'csv', None, [10, 59, 44, 124]
        self.limit, self.user, self.timelimit = None, None, 30
        self.response_header, self.keepalive = 'off', False
        self.wait_object, self.wait_trigger, self.wait_timeout = None, None, 0
        self.wait_conditions, self.wait_requested = [], False
        self.time_offset = 0
        self.filter_expressions = []
        aggregations = {}
        for line in lines[1:]:
            key, sep, value = line.partition(':')
            value = value.strip()
            if not sep:
                raise QueryError('Invalid query header')
            if key == 'Columns':
                if not value:
                    raise QueryError('Empty Columns header')
                self.columns = [column(name, valid) for name in value.split()]
            elif key == 'Filter':
                self.filters.append(predicate(value, valid))
                self.filter_expressions.append(value)
            elif key == 'Stats':
                parts = value.split()
                if len(parts) == 2 and parts[0] in AGGREGATES:
                    name = column(parts[1], valid)
                    if kind_of(name, valid) not in ('int', 'float'):
                        raise QueryError('Numeric statistic requires a numeric column')
                    marker = object()
                    self.stats.append(marker)
                    aggregations[marker] = (parts[0], name)
                else:
                    self.stats.append(predicate(value, valid))
            elif key.lower() in ('and', 'or', 'statsand', 'statsor'):
                stack = self.stats if key.lower().startswith('stats') else self.filters
                if any(not callable(item) for item in stack[-int(value):]):
                    raise QueryError('Cannot combine numeric statistics as predicates')
                combine(stack, value, key.lower().endswith('or'))
            elif key.lower() in ('negate', 'statsnegate'):
                stack = self.stats if key.lower().startswith('stats') else self.filters
                if any(not callable(item) for item in stack[-int(value or 1):]):
                    raise QueryError('Cannot negate numeric statistics')
                negate(stack, value)
            elif key == 'OrderBy':
                parts = value.split()
                natural = bool(parts and parts[-1] == 'natural')
                if natural:
                    parts.pop()
                if not parts or len(parts) > 2 or (len(parts) == 2 and parts[1] not in ('asc', 'desc')):
                    raise QueryError('Invalid sort order')
                self.orders.append((column(parts[0], valid), len(parts) == 2 and parts[1] == 'desc', natural))
            elif key == 'WaitObject' and value:
                if self.table not in ('hosts', 'services', 'hostgroups', 'servicegroups', 'contacts', 'contactgroups'):
                    raise QueryError('WaitObject is unsupported for this table', 452)
                self.wait_object, self.wait_requested = value, True
            elif key == 'WaitCondition':
                self.wait_conditions.append(predicate(value, valid))
                self.wait_requested = True
            elif key in ('WaitConditionAnd', 'WaitConditionOr'):
                combine(self.wait_conditions, value, key.endswith('Or'))
            elif key == 'WaitConditionNegate':
                negate(self.wait_conditions, value)
            elif key == 'WaitTrigger' and value in ('check', 'state', 'log', 'downtime', 'comment', 'command', 'program', 'all'):
                self.wait_trigger, self.wait_requested = value, True
            elif key == 'WaitTimeout':
                self.wait_timeout = int(value) / 1000
                if self.wait_timeout < 0:
                    raise QueryError('Negative wait timeout')
                self.wait_requested = True
            elif key == 'Localtime':
                self.time_offset = round((int(value) - time.time()) / 1800) * 1800
                if abs(self.time_offset) >= 86400:
                    raise QueryError('Timezone difference must be less than 24 hours')
            elif key == 'OutputFormat' and value in ('json', 'csv', 'CSV', 'python', 'python3'):
                self.format = value
            elif key == 'ColumnHeaders' and value in ('on', 'off'):
                self.headers = value == 'on'
            elif key == 'ResponseHeader' and value in ('fixed16', 'off'):
                self.response_header = value
            elif key == 'KeepAlive' and value in ('on', 'off'):
                self.keepalive = value == 'on'
            elif key == 'Separators':
                self.separators = [int(item) for item in value.split()]
                if len(self.separators) != 4 or any(item < 1 or item > 127 for item in self.separators):
                    raise QueryError('Separators requires four ASCII character codes')
            elif key == 'AuthUser' and value:
                self.user = value
            elif key in ('Limit', 'Timelimit'):
                number = int(value)
                if number < 0:
                    raise QueryError('Negative limit')
                if key == 'Limit':
                    self.limit = number
                else:
                    self.timelimit = number
            else:
                raise QueryError(f'Unknown or invalid header: {key}')
        self.aggregations = aggregations
        # Only conjunctions permit safe SQL preselection; arbitrary boolean
        # expressions are evaluated completely in Python.
        self.simple_filters = not any(line.partition(':')[0].lower() in ('or', 'and', 'negate') for line in lines[1:])
        if self.wait_conditions and self.wait_object is None and self.table != 'status':
            raise QueryError('WaitCondition requires WaitObject', 452)
        if self.headers is None:
            self.headers = not self.columns and not self.stats
        if not self.columns and not self.stats:
            self.columns = sorted(valid)

    def evaluate(self, snapshot):
        started = time.monotonic()
        tables = snapshot.view(self.user)
        rows = []
        for index, original in enumerate(tables[self.table]):
            if index % 100 == 0 and time.monotonic() - started > self.timelimit:
                raise QueryError('Query time limit exceeded', 413)
            row = self.adjust_times(original)
            if all(f(row) for f in self.filters):
                rows.append(row)
        for name, reverse, natural in reversed(self.orders):
            def sort_key(row):
                value = value_of(row, name)
                if natural and isinstance(value, str):
                    return [(1, int(part)) if part.isdigit() else (0, part) for part in re.split(r'(\d+)', value)]
                return value
            rows.sort(key=sort_key, reverse=reverse)
        if self.stats:
            groups = {(): ([], [])} if not self.columns else {}
            for row in rows:
                values = [value_of(row, name) for name in self.columns]
                key = json.dumps(values, sort_keys=True)
                groups.setdefault(key, (values, []))[1].append(row)
            # No grouping columns: exactly one aggregate over all matched rows.
            if not self.columns:
                groups = {(): ([], rows)}
            result = []
            for values, items in groups.values():
                result.append(values + [self.aggregate(stat, items) for stat in self.stats])
        else:
            result = [[value_of(row, name) for name in self.columns] for row in rows]
        if self.limit is not None:
            result = result[:self.limit]
        if self.headers:
            result.insert(0, self.columns + [f'stats_{i+1}' for i in range(len(self.stats))])
        return result

    def adjust_times(self, row):
        if not self.time_offset:
            return row
        return {key: value + self.time_offset if is_time(key) and isinstance(value, (int, float)) else value
                for key, value in row.items()}

    def aggregate(self, stat, rows):
        if callable(stat):
            return sum(bool(stat(row)) for row in rows)
        operation, name = self.aggregations[stat]
        values = [value_of(row, name) for row in rows]
        if not values:
            return 0
        if operation == 'sum':
            return sum(values)
        if operation == 'min':
            return min(values)
        if operation == 'max':
            return max(values)
        if operation == 'avg':
            return statistics.mean(values)
        if operation == 'std':
            return statistics.pstdev(values)
        value = sum(values) if operation == 'suminv' else statistics.mean(values)
        return 1 / value if value else 0

    def encode(self, result):
        if self.format == 'json':
            return (json.dumps(result, ensure_ascii=False, allow_nan=False) + '\n').encode()
        if self.format == 'python':
            def legacy(value):
                if isinstance(value, str):
                    return 'u' + ascii(value)
                if isinstance(value, list):
                    return '[' + ', '.join(legacy(item) for item in value) + ']'
                if isinstance(value, dict):
                    return '{' + ', '.join(legacy(key) + ': ' + legacy(item) for key, item in value.items()) + '}'
                return repr(value)
            return (legacy(result) + '\n').encode()
        if self.format == 'python3':
            return (repr(result) + '\n').encode()
        record, field, array, nested = map(chr, self.separators)
        def cell(value):
            if isinstance(value, list):
                return array.join(nested.join(str(v) for v in part) if isinstance(part, list) else str(part) for part in value)
            if isinstance(value, dict):
                return array.join(f'{key}{nested}{item}' for key, item in value.items())
            return str(value)
        if self.format == 'CSV':
            stream = io.StringIO(newline='')
            csv.writer(stream, lineterminator='\r\n').writerows([[cell(value) for value in row] for row in result])
            return stream.getvalue().encode()
        return ''.join(field.join(cell(value) for value in row) + record for row in result).encode()
