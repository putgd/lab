"""Sample only known synthetic scenes from successful local desktop checks."""
import base64
import hashlib
import io
import json
from pathlib import Path
import random
import re

from PIL import Image, ImageChops

COUNT = 3
LIMIT = 64 * 1024
# Never select an arbitrary PNG, a before/after frame, or a publication result.
SCENES = {
    'edit_upload': ('four-marks-before-upload',),
    'recording_upload': ('recording-private-review',),
    'window_recording': ('window-recording-reviewed',),
    'copy_text': ('text-pattern',),
    'tray_menu': ('tray-menu-by-pixels', 'tray-menu-agreed-layout'),
}
PROFILES = json.loads((Path(__file__).resolve().parents[1] / 'lab.json').read_text())['desktops']


def require(condition):
    if not condition:
        raise ValueError('Unverified screenshot')


def bounds(image, color, width, height):
    """Find a single window by its full-width solid rows. Reject unknown layouts."""
    r, g, b = ImageChops.difference(image, Image.new('RGB', image.size, color)).split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point([1] + [0] * 255)
    spans = {}
    for run in re.finditer(b'\x01{' + str(width).encode() + b',}', mask.tobytes()):
        y, x = divmod(run.start(), image.width)
        if run.end() - run.start() == width and x + width <= image.width:
            spans.setdefault(x, []).append(y)
    box, = [(x, ys[0], x + width, ys[-1] + 1) for x, ys in spans.items()
            if len(ys) >= 12 and ys[-1] + 1 - ys[0] == height]
    return box


def crop(image, flow, profile):
    """Keep the test surface. Exclude the panel, generated filename and destination bar."""
    require(image.size == (1920, 1080) and image.mode == 'RGB')
    if flow == 'copy_text':
        area = image.crop(bounds(image, (255, 255, 255), 640, 320))
        colors = area.getcolors(256)
        require(colors and all(r == g == b for _, (r, g, b) in colors))
        require(area.histogram()[0] > 1000)
        return area
    if flow == 'tray_menu':
        # Only these two panels have a verified, opaque menu layout.
        color, width, height = {
            'mint-cinnamon-x11': ((255, 255, 255), 202, 359),
            'kubuntu-kde-wayland': ((244, 245, 245), 167, 389),
        }[profile]
        box = bounds(image, color, width, height)
        require(box[0] > 1500 and box[1] > 600)
        return image.crop(box)
    if flow == 'edit_upload':
        editor = image.crop(bounds(image, (246, 246, 247), 900, 620))
        colors = {rgb: count for count, rgb in editor.getcolors(100000) or []}
        require(all(colors.get(rgb, 0) > 14000 for rgb in
                    [(220, 30, 40), (20, 180, 70), (35, 70, 220), (235, 190, 20), (0, 0, 0)]))
        return editor.crop((0, 0, 900, 528))
    require(flow in ('recording_upload', 'window_recording'))
    review = image.crop(bounds(image, (246, 246, 247), 1440, 900))
    # The synthetic colour bars have six saturated hues and a grey strip.
    require(review.getpixel((10, 96)) == review.getpixel((1430, 96)) == (229, 229, 232))
    area = review.crop((0, 96, 1440, 810))
    colors = area.getcolors(300000)
    require(colors and all(sum(n for n, c in colors if max(abs(a-b) for a, b in zip(c, rgb)) < 9) > 2000
                           for rgb in [(188, 0, 0), (0, 188, 0), (0, 0, 188), (188, 188, 0), (0, 188, 188)]))
    return area


def preview(work, desktop, flow, cell, build):
    recipe = 'outcomes.' + flow
    profile = PROFILES[desktop]['checks']
    proof = cell['terminal']
    require(cell['status'] == 'green' and cell['observedBuild'] == build and proof['exit_code'] == 0
            and proof['secret_scan'] is True and proof['coverage_export'] is True)
    receipt = Path(cell['receipt'])
    relative = receipt.resolve().relative_to(work.resolve())
    require(len(relative.parts) == 5 and relative.parts[0].startswith(desktop + '-')
            and relative.parts[2:] == ('recipes', recipe, 'receipt.json'))
    raw = receipt.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == cell['receiptSha256'] == proof['files']['receipt.json'])
    result = json.loads(raw)
    env = result['environment']
    require(result['secret_scan']['passed'] is True and env['destination'] == 'local'
            and env['desktop'] == profile and env['build'] == build and env['observed_build']['dirty'] is False
            and env['observed_build']['gitCommit'] == build)
    paths = {frame['path'] for row in result['interactions'] if row['recipe'] == recipe and row['functional'] == 'passed'
             for frame in row['frames'] if frame['label'] in SCENES[flow]}
    name, = paths
    require(any(re.fullmatch(r'frames/' + re.escape(recipe) + r'/[0-9]{2}-' + label + r'\.png', name)
                for label in SCENES[flow]))
    folder = receipt.parent.resolve()
    index = folder / 'frame-masks.json'
    source = folder / name
    require(index.resolve() == index and source.resolve() == source and source.stat().st_size <= 8 << 20)
    if 'indexSha256' in cell:
        require(index.stat().st_size <= 1 << 20)
    raw_index = index.read_bytes()
    if 'indexSha256' in cell:  # The matrix pins the index before its separate JSON publication.
        require(hashlib.sha256(raw_index).hexdigest() == cell['indexSha256'])
    info = json.loads(raw_index)['frames'][name]
    png = source.read_bytes()
    require(info['visible_pixels'] is True and hashlib.sha256(png).hexdigest() == info['sha256'])
    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        require(image.n_frames == 1 and list(image.size) == info['size'])
        area = crop(image, flow, profile)
    area.thumbnail((960, 600), Image.Resampling.LANCZOS)
    stream = io.BytesIO()
    Image.frombytes('RGB', area.size, area.tobytes()).save(stream, 'WEBP', quality=82, method=5)
    data = stream.getvalue()
    require(len(data) <= LIMIT)
    return data


def sample(work, result):
    # A stable shuffle gives different releases different choices and makes retries reproducible.
    rng = random.Random(result['release'])
    rows = list(result['desktops'])
    rng.shuffle(rows)
    flows = list(SCENES)
    rng.shuffle(flows)
    # Prefer different kinds of checks before showing both recording previews.
    recordings = [flow for flow in flows if flow in ('window_recording', 'recording_upload')]
    flows.remove(recordings[1])
    flows.append(recordings[1])
    selected = []
    for flow in flows:
        for row in rows:
            if flow not in row['cells'] or row['cells'][flow]['status'] != 'green':
                continue
            desktop = row['desktop'].split(' ')[0]
            if any(shot['desktop'] == desktop for shot in selected):
                continue
            try:
                data = preview(work, desktop, flow, row['cells'][flow], result['build'])
            except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, SyntaxError, Image.DecompressionBombError):
                continue
            selected.append(dict(desktop=desktop, flow=flow, sha256=hashlib.sha256(data).hexdigest(),
                                 data=base64.b64encode(data).decode()))
            break
        if len(selected) == COUNT:
            break
    return selected


def gallery(clean, shots, labels):
    """Revalidate the queue and derive all public names and captions from the local check list."""
    require(len(shots) <= COUNT)
    cells = {row['desktop'].split(' ')[0]: row['cells'] for row in clean['desktops'] if 'long_recording' not in row['cells']}
    lines, files = [], {}
    for shot in shots:
        desktop, flow = shot['desktop'], shot['flow']
        require(desktop in PROFILES and flow in SCENES and cells[desktop][flow]['status'] == 'green')
        data = base64.b64decode(shot['data'], validate=True)
        require(len(data) <= LIMIT and hashlib.sha256(data).hexdigest() == shot['sha256'])
        # Only a single simple WebP image chunk is generated. No extra chunks or appended metadata.
        require(data[:4] == b'RIFF' and data[8:16] == b'WEBPVP8 '
                and int.from_bytes(data[4:8], 'little') + 8 == len(data)
                and int.from_bytes(data[16:20], 'little') + 20 in (len(data), len(data) - 1))
        with Image.open(io.BytesIO(data), formats=['WEBP']) as image:
            require(image.width <= 960 and image.height <= 600 and image.n_frames == 1 and set(image.info) <= {'loop', 'background'})
            image.load()
        name = f'{desktop}-{flow}.webp'
        require(name not in files)
        files[name] = data
        caption = PROFILES[desktop]['checks'] + ' · ' + labels[flow]
        lines += [f'#### {caption}', '', f'![{caption}]({name})', '']
    if not files:
        return '', {}
    return '\n### Screenshots from passing checks\n\n' + '\n'.join(lines), files
