"""Parse effective generated Centreon Engine configuration."""
import pathlib
import re

from livestatus.errors import SourceError


def objects(directory):
    result = {}
    paths = sorted(pathlib.Path(directory).rglob('*.cfg'))
    if not paths:
        raise SourceError('Generated Engine config is missing')
    for path in paths:
        kind, item = None, None
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith(('#', ';')):
                continue
            match = re.fullmatch(r'define\s+(\w+)\s*\{', line)
            if match:
                kind, item = match[1], {}
            elif item is not None and line == '}':
                result.setdefault(kind, []).append(item)
                kind, item = None, None
            elif item is not None:
                parts = line.split(None, 1)
                if len(parts) == 2:
                    item[parts[0]] = parts[1].strip()
    # Resolve generated templates too; cycles/missing parents fail explicitly.
    for kind, items in list(result.items()):
        templates = {item['name']: item for item in items if 'name' in item}

        def resolve(item, visited=()):
            merged = {}
            for parent in split(item.get('use', '')):
                if parent in visited or parent not in templates:
                    raise SourceError('Invalid Engine template inheritance')
                for key, value in resolve(templates[parent], visited + (parent,)).items():
                    merged.setdefault(key, value)
            for key, value in item.items():
                if value.startswith('+'):
                    value = ','.join(filter(None, [merged.get(key, ''), value[1:]]))
                merged[key] = value
            return merged
        result[kind] = [resolve(item) for item in items if item.get('register', '1') != '0']
    return result


def split(value):
    return [part.strip() for part in value.split(',') if part.strip()]
