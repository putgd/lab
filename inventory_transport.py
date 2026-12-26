"""Inspect an already sanitized private inventory. No extraction or cache access."""
from hashlib import sha256
import json
import os
import re

import baseline

KIND = 'synthetic-ui-inventory'
LIMIT = 16 * 1024**2
CATALOG_LIMIT = 256 * 1024**2
CHILDREN = {'widths': 'widths-captures.json', 'widths-large-text': 'widths-captures.json',
            'large-text': 'large-text-captures.json'}
DIRECTORIES = {'catalog', 'putgd', *('catalog/' + folder for folder in CHILDREN)}
TRAY = '00-tray-upload-status'
COUNTDOWN = '46a-capture-countdown'
# Keep these writer exceptions aligned with the product's check_catalog_inventory.py.
MENUS = set("""
    00-tray-menu-idle 00-tray-other-captures-submenu 00-tray-edit-submenu
    00-tray-copy-submenu 00-tray-files-albums-submenu 00-tray-output-submenu
    00-tray-menu-uploading 00-tray-menu-proton-busy 84-capture-region-menu
    84b-capture-edit-menu 84c-copy-text-menu 84d-upload-clipboard-menu
    84e-album-menu 86-capture-delay-menu
""".split())
NO_SIDECARS = set("""
    50b-history-failure-compact 50c-history-failure-compact-inspector history-remote-groups
    49-history-delete-details 57-history-management-menu 68-history-expanded-preview
    settings-uploader-import-dialog history-edit-sources-no-output main-mixed-outputs
    57-output-summary-full-text 58-diagnostics-package 28b-editor-save-path-popup
    29a-editor-saving 30n-editor-quick-redact-menu-list-off 30o-editor-quick-redact-menu
    69-history-qr-code 26l-editor-dark-content settings-proton-signed-out
    settings-proton-browser-retry settings-config-editor-failure
    large-text/70e-sensitive-prompt-large-text large-text/page-composer-large-text
""".split()) | {f'large-text/page-composer-items-{n}{suffix}-large-text'
                for n in (1, 6, 20) for suffix in ('', '-narrow')}
REQUIRED = MENUS | set("""
    01-history-list 05-settings-advanced settings-b2-stepper-1060 history-pages
    20-editor-redact 46a-capture-countdown about settings-add-credentials-focus
    06c-settings-shortcuts-recording 46-region-entire-display 47-record-entire-display
""".split())


def require(ok):
    if not ok:
        raise ValueError('Invalid private inventory.')


def valid_hash(value, digits=64):
    return (isinstance(value, str) and len(value) == digits and value != '0' * digits
            and re.fullmatch('[a-f0-9]+', value) is not None)


def inventory_digest(files):
    # GNU sha256sum on each ./path in LC_ALL=C order, piped to sha256sum.
    # Only safe ASCII names reach here. No escaping or locale conversion.
    result = sha256()
    for path in sorted(files):
        result.update(f'{files[path]}  ./{path}\n'.encode('ascii'))
    return result.hexdigest()


def parse(data):
    def invalid(_):
        raise ValueError('Unexpected numeric value.')

    # The producer emits only integers and booleans as numeric metadata.
    return json.loads(data.decode('utf-8'), object_pairs_hook=baseline.unique,
                      parse_constant=invalid, parse_float=invalid)


def native_file(lab, inputs):
    package, build = inputs['package'], inputs['build']
    fmt = inputs['settings']['format']
    require(fmt in ('DEB', 'RPM')
            and baseline.encode(inputs['settings']) == baseline.encode(lab.CONFIG['packages'][package])
            and baseline.encode(inputs['schema']) == b'1'
            and valid_hash(inputs['controllerAndChartSha256'])
            and re.fullmatch(r'\S+@sha256:[0-9a-f]{64}', inputs['image'])
            and valid_hash(inputs['image'].rsplit(':', 1)[-1]))
    commit, count, base = build['gitCommit'], build['commitCount'], build['baseVersion']
    require(valid_hash(commit, 40) and valid_hash(build['gitTree'], 40)
            and type(count) is int and count > 0 and re.fullmatch(r'[0-9]{2}\.[1-9][0-9]{2,3}\.' + str(count), base))
    suffix = 'dev+g' + commit[:12]
    expected = dict(schemaVersion=1, gitCommit=commit, gitTree=build['gitTree'], commitCount=count,
                    dirty=False, sourceProvenance='git', baseVersion=base,
                    version=base + '-' + suffix, packageVersion=base + '~' + suffix)
    require(baseline.encode(build) == baseline.encode(expected))
    if fmt == 'DEB':
        return f"putgd_{expected['packageVersion']}_amd64.deb"
    require(re.fullmatch('fedora[0-9]+', package))
    return f"putgd-{expected['packageVersion']}-1.fc{package.removeprefix('fedora')}.x86_64.rpm"


def dimensions(doc):
    size = doc['width'], doc['height']
    require(all(type(n) is int and n > 0 for n in size))
    return size


def controls(stem, doc):
    require(set(doc) == {'width', 'height', 'class', 'controls', 'keys'})
    size = dimensions(doc)
    rows = doc['controls']
    require(isinstance(doc['class'], str) and doc['class'] and isinstance(rows, list)
            and isinstance(doc['keys'], list))
    for row in rows:
        require(all(isinstance(row[k], str) for k in ('class', 'name', 'text', 'kind'))
                and row['class'] and row['kind'] and type(row['enabled']) is bool
                and isinstance(row['rect'], list) and len(row['rect']) == 4
                and all(type(n) is int for n in row['rect']))
        if 'sensitive' in row:
            require(row['sensitive'] is True and row['kind'] in ('field', 'text-area'))
        if row['kind'] == 'field':
            require(type(row['readOnly']) is bool and type(row['echo']) is int
                    and row['echo'] in range(4) and (not row['echo'] or row.get('sensitive') is True))
        else:
            require('echo' not in row)
        if row['kind'] == 'menu-item':
            require(type(row['submenu']) is bool)
    for key in doc['keys']:
        require(set(key) == {'keys', 'enabled', 'context', 'name', 'text'}
                and isinstance(key['keys'], list) and key['keys'] and all(isinstance(k, str) for k in key['keys'])
                and type(key['enabled']) is bool and type(key['context']) is int
                and isinstance(key['name'], str) and isinstance(key['text'], str))
    if stem in MENUS:
        require(doc['class'] == 'QMenu' and not doc['keys'] and rows
                and all(row['kind'] == 'menu-item' for row in rows))
    if stem == COUNTDOWN:
        require(any(row['name'] == 'captureCountdown' and row['kind'] == 'button'
                    and row['enabled'] and row['rect'] == [0, 0, *size] for row in rows))
    return size, doc['class']


TEXT_FIELDS = {'text', 'title', 'placeholderText', 'windowTitle', 'toolTip', 'statusTip', 'whatsThis',
               'accessibleName', 'accessibleDescription', 'iconText'}


def texts(doc):
    require(set(doc) == {'class', 'widgets'} and isinstance(doc['widgets'], list))
    for widget in doc['widgets']:
        require(isinstance(widget['path'], str) and isinstance(widget['class'], str)
                and type(widget['visible']) is bool and len(widget) > 3)
        for key in widget.keys() - {'path', 'class', 'visible'}:
            value = widget[key]
            if key == 'items':
                require(isinstance(value, list) and value and all(isinstance(item, str) for item in value))
            elif key == 'tabs':
                require(isinstance(value, list) and value)
                for tab in value:
                    require(isinstance(tab, dict) and tab.keys() <= {'text', 'toolTip'}
                            and all(isinstance(item, str) for item in tab.values()))
            else:
                require(key in TEXT_FIELDS and isinstance(value, str))
    return doc['class']


def check_catalog(build, doc, ledgers, inventories, strings):
    captures, qt = doc['captures'], doc['qtVersion']
    require(isinstance(captures, list) and re.fullmatch(r'6\.[0-9]+\.[0-9]+', qt))
    header = dict(kind=KIND, build=build, qtVersion=qt, desktopAcceptance=False, platform='offscreen',
                  networkActions=0, credentialFixture='synthetic session only', sourceReads=0,
                  skippedCaptures=[], scope=baseline.SCOPE, images=[])
    require(baseline.encode({k: v for k, v in doc.items() if k != 'captures'}) == baseline.encode(header))

    # Reconstruct the local declarations removed by the parent, including order.
    expected = {folder: [] for folder in CHILDREN}
    stems = set()
    for capture in captures:
        folder, separator, name = capture['file'].rpartition('/')
        require(not separator or folder in CHILDREN)
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*\.png', name))
        stem = capture['file'][:-4]
        require(stem not in stems and stem != TRAY)
        stems.add(stem)
        width, height = dimensions(capture)
        local = dict(file=name, width=width, height=height)
        if stem not in NO_SIDECARS:
            local['controls'] = name[:-4] + '.controls.json'
            require(inventories[stem][0] == (width, height))
        if folder:
            expected[folder].append(local)
            require(capture == dict(file=folder + '/' + name, width=width, height=height))
        else:
            require(capture == local)
    nested = [folder + '/' + row['file'] for folder, rows in expected.items() for row in rows]
    require(nested and [row['file'] for row in captures[-len(nested):]] == nested)
    require(REQUIRED <= stems and baseline.encode(ledgers) == baseline.encode(expected))
    widths = [row['file'] for row in expected['widths']]
    require(len(widths) == 52 and widths == [row['file'] for row in expected['widths-large-text']]
            and len(expected['large-text']) == 19)
    require({s for s in NO_SIDECARS if s.startswith('large-text/')} <= stems)
    require(set(inventories) == (stems - NO_SIDECARS) | {TRAY})
    require(strings == {s: cls for s, (_, cls) in inventories.items() if s not in MENUS})


def _inspect_sanitized(lab, stream, inputs, filename):
    """Consume only the controller's fresh take_private_build output, without extraction."""
    require(0 < stream.seek(0, os.SEEK_END) <= lab.BUILD_BYTES)
    stream.seek(0)
    seen, directories = set(), set()
    catalog_bytes = 0
    files, ledgers, inventories, strings = {}, {}, {}, {}
    sums = info = manifest = package_hash = None
    for member in lab.private_members(stream, build=True):
        name = member.name
        require(name not in seen)
        seen.add(name)
        if member.isdir():
            require(name in DIRECTORIES)
            directories.add(name)
            continue
        require(member.size > 0)
        if name == 'putgd/' + filename:
            package_hash = baseline.digest(stream, member.size)
            continue
        require(member.size <= LIMIT)
        data = stream.read(member.size)
        require(len(data) == member.size)
        if name == 'putgd/SHA256SUMS':
            sums = data
        elif name == 'putgd/build-info.json':
            info = parse(data)
        else:
            require(name.startswith('catalog/') and len(files) < 10000)
            path = name[len('catalog/'):]
            folder, separator, base = path.rpartition('/')
            require((not separator or folder in CHILDREN)
                    and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*(?:\.(?:controls|text))?\.json', base))
            catalog_bytes += len(data)
            require(catalog_bytes <= CATALOG_LIMIT)
            files[path] = sha256(data).hexdigest()
            if path == 'manifest.json':
                manifest = parse(data)
            elif folder in CHILDREN and base == CHILDREN[folder]:
                ledgers[folder] = parse(data)
            elif path.endswith('.controls.json'):
                stem = path.removesuffix('.controls.json')
                inventories[stem] = controls(stem, parse(data))
            elif path.endswith('.text.json'):
                strings[path.removesuffix('.text.json')] = texts(parse(data))
            else:
                raise ValueError('Unexpected inventory file.')

    # Plain file-only tars have implicit directories. Reject partial directory sets.
    require(not directories or directories == DIRECTORIES)
    require(package_hash and sums == f'{package_hash}  {filename}\n'.encode()
            and baseline.encode(info) == baseline.encode(inputs['build']))
    check_catalog(inputs['build'], manifest, ledgers, inventories, strings)
    stream.seek(0)
    return dict(build=inputs['build'], file=filename, packageSha256=package_hash,
                archiveSha256=baseline.digest(stream), catalogManifestSha256=files['manifest.json'],
                inventoryTreeSha256=inventory_digest(files), files=files)


def inspect_inventory(lab, archive, inputs):
    """Check a fresh private build and return the raw catalog hashes for desktop verification."""
    try:
        filename = native_file(lab, inputs)
        with archive.open('rb') as stream:
            return _inspect_sanitized(lab, stream, inputs, filename)
    except (ValueError, TypeError, LookupError, AttributeError, RecursionError, OverflowError):
        raise ValueError('Invalid private inventory.') from None
