"""Publish only sanitized container rows. The retry queue never contains desktop files."""
import hashlib
import http.client
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

import evidence
from map_export import export
from tools.lab.surface_map import automated, evidence_results as schema


class TransportError(RuntimeError):
    pass


class CheckedResults(dict):
    """Keep the checks-by-file API. Facts are never checks or gallery candidates."""
    def __init__(self, found):
        super().__init__(found)
        self.unexplained = []


def record_id(attachments):
    digest = hashlib.sha256()
    for name, data in sorted(attachments.items()):
        digest.update(hashlib.sha256(name.encode() + b'\0' + data).digest())
    return digest.hexdigest()[:10]


def checked_record(record):
    day = record.name[:10]
    if record.is_symlink() or not re.fullmatch(r'\d{4}-\d\d-\d\d-map-results-[a-f0-9]{10}', record.name):
        raise ValueError('Invalid map record')
    if any(p.is_symlink() or not p.is_file() or p.stat().st_size > schema.MAX_BYTES for p in record.iterdir()):
        raise ValueError('Invalid map attachment')
    found = CheckedResults(schema.check_record(record, record.name))
    if not 0 < len(found) <= schema.MAX_FILES:
        raise ValueError('Invalid map file count')
    attachments = {}
    for name in sorted(found):
        if not re.fullmatch(day + r'-k8s-\d{3}\.json', name):
            raise ValueError('Invalid map filename')
        data = (record / name).read_bytes()
        doc = json.loads(data)
        held = doc.get('unexplained', [])
        if (doc['campaign'] != 'k8s' or any(row['placement'] != 'container' or row.get('red')
                                            for row in [*found[name], *held])):
            raise ValueError('Expected only ordinary container attempts')
        found.unexplained.extend(held)
        attachments[name] = data
    text = schema.readme(found, day, len(found.unexplained))
    if record.name[-10:] != record_id(attachments) or (record / 'README.md').read_bytes() != text.encode():
        raise ValueError('Map record changed in queue')
    return found, text, attachments


def send(record):
    found, text, attachments = checked_record(record)
    try:
        url = evidence.publish_record('records/' + record.name + '/README.md', text, attachments)
    except (OSError, http.client.HTTPException, subprocess.SubprocessError) as error:
        raise TransportError('Map transport failed') from error
    print(url, flush=True)
    return url, found


def flush(queue, current=None):
    # Only this run has local frames. Never sample a retry from another run.
    verified = None
    # If a retry fails, the current record must still be available for the next job.
    for record in sorted(queue.glob('*-map-results-*'), key=lambda path: (path == current, path)):
        published = send(record)
        if record == current:
            verified = published
        shutil.rmtree(record)
    return verified


class ProvenanceError(ValueError):
    pass


def receipt_bytes(path):
    if (path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1
            or path.stat().st_size > 16 * 1024**2):
        raise ProvenanceError('Unsafe map receipt')
    return path.read_bytes()


def proof(run):
    paths = (run / 'run.json', run / 'results.json', *run.glob('recipes/*/terminal.json'))
    return {path.relative_to(run): hashlib.sha256(receipt_bytes(path)).hexdigest() for path in paths}


class Delivery:
    """One controller-owned receipt per dispatch. Never load this from desktop files."""
    announced = False
    archive_sha256 = None
    run = None
    hashes = None
    target = None
    rejection = None
    termination = None
    audited = frozenset()

    def __init__(self, names):
        self.requested = tuple(names)
        if (not self.requested or any(not isinstance(name, str) or not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', name)
                                      for name in self.requested)
                or len(set(self.requested)) != len(self.requested)):
            raise ProvenanceError('Expected distinct scheduled recipes')

    def bind(self, run, commit, bundle):
        if self.run is not None:
            raise ProvenanceError('Duplicate map delivery')
        self.commit = commit
        self.bundle_sha256 = hashlib.sha256(bundle).hexdigest()
        # The collector already moved this run under LOGS. Keep ownership even
        # if a damaged file prevents us from completing the proof.
        self.run = run
        self.hashes = proof(run)


def dispatch(config, desktop, package, names, tag):
    """Keep the scheduled target independent of the worker and its receipts."""
    from tools.lab.surface_driver import run

    kind = {'archlinux': 'arch', 'appimage': 'appimage'}.get(package)
    if kind is None:
        kind = config['packages'][package]['format'].lower()
    item = Delivery(names)
    # The checked-out harness is the scheduled pin. Keep its exact driver
    # declarations, not the expanded action list used to plan coverage.
    item.declarations = {r.name: dict(interactions=list(r.interactions), checks=list(r.checks))
                         for r in run.discover('*') if r.name in item.requested}
    if set(item.declarations) != set(item.requested):
        raise ProvenanceError('Unknown scheduled recipe')
    item.target = dict(desktop=config['desktops'][desktop]['checks'], package=kind, tag=tag)
    item.folder = f'{desktop}-{package}-'
    return item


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
                raise automated.ResultError('Unexpected legacy harness identity')
    return export(runs, queue)


def public_document(path, error):
    # The decoder calls this for every object, including those inside lists.
    # Even a null inventory pin marks a private trial.
    def public_fields(pairs):
        fields = dict(pairs)
        if 'inventorySha256' in fields:
            raise ProvenanceError('Private inventory in map receipt')
        if len(fields) != len(pairs):
            raise ValueError('Duplicate receipt field')
        return fields

    try:
        document = json.loads(receipt_bytes(path), object_pairs_hook=public_fields)
        if isinstance(document, dict):
            return document
    except ProvenanceError:
        raise
    except (OSError, ValueError, RuntimeError):
        pass
    raise ProvenanceError(error)


def receipt(path, collection, key):
    document = public_document(path, 'Invalid map recipe list')
    rows = document.get(collection)
    if isinstance(rows, list) and all(isinstance(row, dict) and isinstance(row.get(key), str) for row in rows):
        return document, [row[key] for row in rows]
    raise ProvenanceError('Invalid map recipe list')


def check_driver_files(run):
    # Check partial and renamed attempts too. This must work with older
    # pinned exporters that do not recognize private inventory receipts.
    def check_folder(folder):
        for filename in ('result.json', 'terminal.json', 'receipt.json', 'coverage.json'):
            path = folder / filename
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            public_document(path, 'Invalid map driver receipt')

    def check_children(parent):
        for path in parent.iterdir():
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise ProvenanceError('Unsafe map receipt')
            if path == run / 'recipes':
                check_children(path)
            elif parent != run and path.name.endswith('-coverage.json'):
                public_document(path, 'Invalid map driver receipt')
            elif stat.S_ISDIR(mode):
                check_folder(path)

    check_folder(run)
    check_children(run)


def validate(work, item):
    run = item.run
    if (not item.announced or not isinstance(item.archive_sha256, str)
            or not re.fullmatch('[0-9a-f]{64}', item.archive_sha256)
            or item.hashes is None or proof(run) != item.hashes):
        raise ProvenanceError('Missing or changed map delivery')
    # Discovery follows registry order, not rotation order. The plan and
    # attempts must still agree in order, including failures and blockers.
    plan, planned = receipt(run / 'run.json', 'recipes', 'name')
    results, attempted = receipt(run / 'results.json', 'results', 'recipe')
    if sorted(planned) != sorted(item.requested) or planned != attempted:
        raise ProvenanceError('Map recipes disagree with dispatch')
    check_driver_files(run)
    if item.target is not None and (
            run.parent.parent != work or not re.fullmatch(re.escape(item.folder) + '[a-f0-9]{4}', run.parent.name)
            or any(plan.get(k) != v for k, v in item.target.items())
            or plan.get('mode') != 'container' or plan.get('host') != 'container'
            or plan.get('red') is not False or 'privateSource' in plan or 'break' in plan):
        raise ProvenanceError('Map target disagrees with dispatch')
    if item.target is not None:
        # Snapshot the attempt identities from the checked receipts. Never
        # reopen worker files to decide which attempts the publisher delivered.
        item.expected = {}
        for recipe, done in zip(plan['recipes'], results['results'], strict=True):
            for field, expected in item.declarations[done['recipe']].items():
                if recipe.get(field) != expected or done.get(field) != expected:
                    raise ProvenanceError('Map declarations disagree with dispatch')
            source = done.get('source')
            if (done.get('red') or done.get('older') or done.get('breaks')
                    or done.get('result') not in ('passed', 'failed', 'couldnt-run')
                    or not isinstance(source, dict) or source.get('commit') != item.commit
                    or source.get('changed') != []):
                raise ProvenanceError('Invalid scheduled attempt identity')
            if done['result'] == 'couldnt-run':
                continue  # A blocked attempt may have no terminal receipt to export.
            item.expected[done['recipe']] = dict(
                desktop=plan['desktop'], package=plan['package'], placement='container',
                build=plan['tag'], commit=plan.get('commit'), scale=plan.get('scale', 100),
                recipe=done['recipe'], at=done.get('at'), code=done.get('code'),
                source=dict(source, changed=False), result=done['result'])
            if done['result'] == 'failed' and 'issue' in done:
                item.expected[done['recipe']]['issue'] = done['issue']


def reconcile(deliveries, found, *, filtered=False):
    """Only the current record may account for a scheduled pass or failure."""
    public = {}
    for group in found.values():
        for row in group:
            if not row.get('red'):
                public.setdefault(row.get('recipe'), []).append(dict(row, scale=row.get('scale', 100)))
    # These are all the fields retained by proven.fact. A fact can never
    # stand in for a pass, or for a check on a different package or scale.
    fields = ('recipe', 'desktop', 'package', 'placement', 'scale', 'build', 'at')
    facts = [dict(row, scale=row.get('scale', 100)) for row in getattr(found, 'unexplained', ())]
    for item in deliveries:
        if item.target is None or item.rejection:
            continue
        # A recipe may produce several public check rows, but a different
        # attempt of the same recipe cannot stand in for a missing one.
        passes = set()
        for name, expected in item.expected.items():
            # Check the full exporter output first. Only the queue and its
            # read-back intentionally omit passes the matrix did not verify.
            if filtered and expected['result'] == 'passed' and name not in item.audited:
                continue
            if any(expected.items() <= row.items() for row in public.get(name, ())):
                if expected['result'] == 'passed':
                    passes.add(name)
            elif expected['result'] != 'failed' or {k: expected[k] for k in fields} not in facts:
                item.rejection = 'evidence'
                break
        if not item.audited <= passes:
            item.rejection = 'evidence'


def export_batch(items, queue):
    pins = {item.run: item.commit for item in items}
    parameters = inspect.signature(export).parameters
    if 'harness_commits' in parameters:
        return export(list(pins), queue, harness_commits=pins)
    if tuple(parameters) == ('runs', 'output'):
        return legacy_export(list(pins), queue, pins)
    raise ProvenanceError('Unknown map exporter interface')


def inventory(work, deliveries, scoped):
    """Reject ambiguous ownership before isolating any bad receipt."""
    owners, subjects = set(), set()
    for item in deliveries:
        item.rejection = None
        if scoped:
            # Never allow a refused failure to uncover a pass for the same check.
            for name in item.requested:
                subject = item.target['desktop'], item.target['package'], name
                if subject in subjects:
                    raise ProvenanceError('Overlapping map dispatches')
                subjects.add(subject)
        run = item.run
        if run is not None:
            if (run in owners or not run.is_relative_to(work) or run.resolve() != run
                    or not isinstance(item.commit, str) or not re.fullmatch(evidence.SHA, item.commit)):
                raise ProvenanceError('Invalid map run ownership')
            owners.add(run)
    found = {p.parent for p in work.rglob('run.json')}
    if found - owners or (not scoped and found != owners):
        raise ProvenanceError('Unexpected or missing map run')
    return found


def without_unverified_passes(record, found, attachments, items):
    # A dispatch can contain an eligible pass alongside a silently omitted
    # failure. Only subtract passes from the jointly judged record. Never
    # drop a failure, rerun a proof gate on a smaller input, or reopen a run.
    allowed = {(item.target['desktop'], item.target['package'], name): expected
               for item in items if not item.rejection
               for name, expected in item.expected.items()
               if expected['result'] == 'passed' and name in item.audited}

    def keep(row):
        if row['result'] != 'passed':
            return True
        expected = allowed.get((row.get('desktop'), row.get('package'), row.get('recipe')))
        return expected is not None and expected.items() <= dict(row, scale=row.get('scale', 100)).items()

    checks = {name: [row for row in rows if keep(row)] for name, rows in found.items()}
    if checks == found:
        return record
    # Keep the original file boundaries so no attachment can gain rows.
    day = max((row['at'][:10] for rows in [*checks.values(), found.unexplained] for row in rows), default=None)
    if day is None:
        return None
    files, groups = {}, {}
    for name, rows in checks.items():
        doc = json.loads(attachments[name])
        if rows or doc.get('unexplained'):
            doc['checks'] = rows
            filename = f'{day}-k8s-{len(files) + 1:03}.json'
            groups[filename] = rows
            files[filename] = (json.dumps(doc, indent=1, ensure_ascii=False) + '\n').encode()
    filtered = record.parent / f'{day}-map-results-{record_id(files)}'
    filtered.mkdir()
    for name, data in files.items():
        (filtered / name).write_bytes(data)
    text = schema.readme(groups, day, len(found.unexplained))
    (filtered / 'README.md').write_text(text, encoding='utf-8')
    return filtered


def enqueue(record, queue, items):
    if record is None:
        return None
    checked = checked_record(record)
    found, _, attachments = checked
    reconcile(items, found)
    candidate = without_unverified_passes(record, found, attachments, items)
    if candidate is None:
        return None
    if candidate != record:
        checked = checked_record(candidate)
    queue.mkdir(parents=True, exist_ok=True)
    target = queue / candidate.name
    if target.exists() or target.is_symlink():
        if checked_record(target) != checked:
            raise ProvenanceError('Existing map record differs')
    else:
        candidate.rename(target)
    return target


def stage(work, deliveries, queue):
    """Only independent controller dispatches can be isolated. Replay stays atomic."""
    work = work.resolve(strict=True)
    scoped = all(item.target is not None for item in deliveries)
    found = inventory(work, deliveries, scoped)
    ready = []
    for item in deliveries:
        if item.run not in found:
            if item.announced and not scoped:
                raise ProvenanceError('Missing map delivery')
            item.rejection = 'missing'
            continue
        try:
            validate(work, item)
        except (ProvenanceError, OSError):
            if not scoped:
                raise
            item.rejection = 'receipt'
            continue
        ready.append(item)
    if not ready:
        return None

    if not scoped:
        try:
            return export_batch(ready, queue)
        except automated.ResultError as error:
            raise ProvenanceError('Map exporter rejected the evidence') from error

    # A crashed controller must not leave provisional passes for flush().
    queue.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=queue.parent) as tmp:
        record = scheduled_export(work, ready, Path(tmp))
        try:
            return enqueue(record, queue, ready)
        except ValueError as error:
            raise ProvenanceError('Map staging validation failed') from error


def scheduled_export(work, ready, queue):
    try:
        return export_batch(ready, queue)
    except automated.ResultError:
        pass

    # A bad driver receipt or frame may only be detected by the harness.
    # Probe in disposable directories. Never publish probes or split a
    # combined-only refusal into separate records to get around a proof gate.
    survivors = []
    for item in ready:
        with tempfile.TemporaryDirectory() as probe:
            try:
                export_batch([item], Path(probe))
            except automated.ResultError:
                item.rejection = 'evidence'
            else:
                survivors.append(item)
    if not survivors or len(survivors) == len(ready):
        raise ProvenanceError('Map exporter rejected the evidence')
    # The probes took time. Require the same controller proofs for the final batch.
    for item in survivors:
        validate(work, item)
    try:
        return export_batch(survivors, queue)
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
        reconcile(deliveries, {})
        raise ValueError('No eligible map results')
    try:
        try:
            verified = flush(queue, record)
        except TransportError:
            # A backlog retry can fail before this record reaches send().
            if all(item.target is not None for item in deliveries):
                found, _, _ = checked_record(record)
                reconcile(deliveries, found, filtered=True)
            raise
    except ValueError as error:
        raise ProvenanceError('Map queue or read-back validation failed') from error
    if verified is None:
        raise ProvenanceError('Missing published map record')
    reconcile(deliveries, verified[1], filtered=True)
    return verified
