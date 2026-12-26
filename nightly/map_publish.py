"""Publish only sanitized container rows. The retry queue never contains desktop files."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil

import evidence
from map_export import export
from tools.lab.surface_map import evidence_results as schema


def send(record):
    day = record.name[:10]
    if record.is_symlink() or not re.fullmatch(r'\d{4}-\d\d-\d\d-map-results-[a-f0-9]{10}', record.name):
        raise ValueError('Invalid map record')
    if any(p.is_symlink() or not p.is_file() or p.stat().st_size > schema.MAX_BYTES for p in record.iterdir()):
        raise ValueError('Invalid map attachment')
    found = schema.check_record(record, record.name)
    if not 0 < len(found) <= schema.MAX_FILES:
        raise ValueError('Invalid map file count')
    attachments, facts, digest = {}, 0, hashlib.sha256()
    for name in sorted(found):
        if not re.fullmatch(day + r'-k8s-\d{3}\.json', name):
            raise ValueError('Invalid map filename')
        data = (record / name).read_bytes()
        doc = json.loads(data)
        held = doc.get('unexplained', [])
        if (doc['campaign'] != 'k8s' or any(row['placement'] != 'container' or row.get('red')
                                            for row in [*found[name], *held])):
            raise ValueError('Expected only ordinary container attempts')
        facts += len(held)
        digest.update(hashlib.sha256(name.encode() + b'\0' + data).digest())
        attachments[name] = data
    text = schema.readme(found, day, facts)
    if record.name[-10:] != digest.hexdigest()[:10] or (record / 'README.md').read_bytes() != text.encode():
        raise ValueError('Map record changed in queue')
    url = evidence.publish_record('records/' + record.name + '/README.md', text, attachments)
    print(url, flush=True)
    return url, found


def flush(queue, current=None):
    # Only this run has local frames. Never sample a retry from another run.
    verified = None
    for record in sorted(queue.glob('*-map-results-*')):
        published = send(record)
        if record == current:
            verified = published
        shutil.rmtree(record)
    return verified


def publish(work: Path):
    queue = Path(os.environ['NIGHTLY']) / 'pending-map'
    runs = [p.parent for p in work.rglob('run.json') if (p.parent / 'results.json').is_file()]
    record = export(runs, queue) if runs else None
    if record is None:
        raise ValueError('No eligible map results')
    return flush(queue, record)
