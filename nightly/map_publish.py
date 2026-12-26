"""Publish only sanitized container rows. The retry queue never contains desktop files."""
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil

import evidence
from map_export import export
from tools.lab.surface_map import automated, evidence_results as schema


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


class ProvenanceError(ValueError):
    pass


def proof(run):
    hashes = {}
    for path in (run / 'run.json', run / 'results.json', *run.glob('recipes/*/terminal.json')):
        if (path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1
                or path.stat().st_size > 16 * 1024**2):
            raise ProvenanceError('Unsafe map receipt')
        hashes[path.relative_to(run)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


class Delivery:
    """One controller-owned receipt per dispatch. Never load this from desktop files."""
    announced = False
    archive_sha256 = None
    run = None

    def __init__(self, names):
        self.requested = tuple(names)
        if (not self.requested or any(not isinstance(name, str) or not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', name)
                                      for name in self.requested)
                or len(set(self.requested)) != len(self.requested)):
            raise ProvenanceError('Expected distinct scheduled recipes')

    def bind(self, run, commit, bundle):
        self.commit = commit
        self.bundle_sha256 = hashlib.sha256(bundle).hexdigest()
        self.hashes = proof(run)
        self.run = run


def reviewed():
    return Path(__file__).with_name('harness.rev').read_text().strip()


def legacy_export(runs, queue, pins):
    # The two-argument exporter cannot check historical pins. Restrict it to
    # the reviewed checkout and check every attempt before it can stage files.
    from tools.lab.map_suite import api, source
    pin = reviewed()
    identity = source.now(source.ROOT)
    if set(pins.values()) != {pin} or identity.get('commit') != pin or identity.get('changed') != []:
        raise ProvenanceError('Legacy exporter requires the original reviewed checkout')
    for run in runs:
        for row in json.loads((run / 'results.json').read_bytes())['results']:
            if (row.get('source') != identity or not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', row['recipe'])
                    or row.get('code') != api.recipe_version(row['recipe'])):
                raise ProvenanceError('Unexpected legacy harness identity')
    return export(runs, queue)


def recipe_ids(path, collection, key):
    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError('Duplicate receipt field')
        return fields

    try:
        rows = json.loads(path.read_bytes(), object_pairs_hook=unique)[collection]
        if isinstance(rows, list) and all(isinstance(row, dict) and isinstance(row.get(key), str) for row in rows):
            return [row[key] for row in rows]
    except (OSError, ValueError, LookupError, TypeError, RecursionError):
        pass
    raise ProvenanceError('Invalid map recipe list')


def stage(work, deliveries, queue):
    """Replay needs the full original set of controller receipts, including failures."""
    pins = {}
    for item in deliveries:
        if not item.announced and item.run is None:
            continue
        run = item.run
        if (not item.announced or run is None or run in pins
                or not isinstance(item.commit, str) or not re.fullmatch(evidence.SHA, item.commit)
                or not re.fullmatch('[0-9a-f]{64}', item.archive_sha256 or '')
                or proof(run) != item.hashes):
            raise ProvenanceError('Missing or changed map delivery')
        # Discovery follows registry order, not rotation order. The plan and
        # attempts must still agree in order, including failures and blockers.
        planned = recipe_ids(run / 'run.json', 'recipes', 'name')
        if (sorted(planned) != sorted(item.requested)
                or planned != recipe_ids(run / 'results.json', 'results', 'recipe')):
            raise ProvenanceError('Map recipes disagree with dispatch')
        pins[run] = item.commit
    if {p.parent for p in work.resolve(strict=True).rglob('run.json')} != pins.keys():
        raise ProvenanceError('Unexpected or missing map run')
    if not pins:
        return None
    parameters = inspect.signature(export).parameters
    try:
        if 'harness_commits' in parameters:
            return export(list(pins), queue, harness_commits=pins)
        if tuple(parameters) == ('runs', 'output'):
            return legacy_export(list(pins), queue, pins)
        raise ProvenanceError('Unknown map exporter interface')
    except automated.ResultError as error:
        raise ProvenanceError('Map exporter rejected the evidence') from error


def publish(work: Path, deliveries, harness):
    queue = Path(os.environ['NIGHTLY']) / 'pending-map'
    bundle = hashlib.sha256(harness.bundle).hexdigest()
    if harness.commit != reviewed() or any(
            item.run is not None and (item.commit != harness.commit or item.bundle_sha256 != bundle)
            for item in deliveries):
        raise ProvenanceError('Unexpected scheduled harness')
    record = stage(work, deliveries, queue)
    if record is None:
        raise ValueError('No eligible map results')
    return flush(queue, record)
