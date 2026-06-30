"""Read deployment values without evaluating shell expressions."""
import pathlib
import shlex


def read_env(path):
    values = {}
    for line in pathlib.Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, value = line.split('=', 1)
        value = value.strip()
        if value.startswith(('"', "'")):
            parts = shlex.split(value, comments=True)
            if len(parts) != 1:
                raise ValueError(f'Invalid value for {key}')
            value = parts[0]
        else:
            value = value.split(' #', 1)[0].rstrip()
        values[key.strip()] = value
    return values


if __name__ == '__main__':
    import json
    import sys
    print(json.dumps(read_env(sys.argv[1])))
