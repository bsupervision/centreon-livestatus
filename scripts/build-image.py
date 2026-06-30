#!/usr/bin/env python3
"""Build only when sources or the local image change; avoid Compose rebuild restarts."""
import hashlib
import json
import pathlib
import subprocess
import sys

project = pathlib.Path(sys.argv[1]).resolve()
compose = ['docker', 'compose', '--project-directory', str(project), '-f', str(project / 'compose.yml')]
# Capture configuration privately: it can contain expanded environment secrets.
config = json.loads(subprocess.check_output(compose + ['config', '--format', 'json']))
def image_id(image):
    result = subprocess.run(['docker', 'image', 'inspect', image, '--format', '{{.Id}}'],
                            capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None
state = project / '.state'
stamp = state / 'build.json'
previous = json.loads(stamp.read_text()) if stamp.exists() else {}
records, built = {}, False
for name, service in config['services'].items():
    if 'build' not in service:
        continue
    context = pathlib.Path(service['build']['context'])
    sources = [context / service['build'].get('dockerfile', 'Dockerfile'), context / '.dockerignore']
    sources += sorted(p for p in (context / 'files').rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    digest = hashlib.sha256()
    for path in sources:
        digest.update(str(path.relative_to(context)).encode())
        digest.update(path.read_bytes())
    fingerprint, image = digest.hexdigest(), service['image']
    # Migrate the original single-image stamp without rebuilding unchanged Centreon.
    old = previous.get(name, previous if 'sources' in previous else {})
    current = image_id(image)
    if old.get('sources') != fingerprint or not current or old.get('image') != current:
        subprocess.run(compose + ['build', name], check=True)
        current, built = image_id(image), True
    records[name] = {'sources': fingerprint, 'image': current}
state.mkdir(mode=0o700, exist_ok=True)
stamp.write_text(json.dumps(records))
print('Image built' if built else 'Image unchanged')
