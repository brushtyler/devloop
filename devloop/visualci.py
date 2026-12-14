"""The screenshots of the head of a PR, from its CI, for the reviewers (#1062).

With ``ci_workflow`` and ``ci_artifact`` in ``[visual_references]`` (``config.VisualReferences``)
the reviewers of a PR whose marker records a visual reference (``visual.MARKER_FIELD``, #1061)
compare, view by view, the reference image (read as the implementer and the fixer read it,
from the recorded base) with the screenshot of the head that the CI of the project took. The
project takes the screenshots: devloop only defines their format, starts no application and
gives the agents no network.

**The run** (:func:`choose_run`): the latest run of the workflow ``ci_workflow`` that completed
with success on the exact head of the PR, whatever its event; a run of another commit is never
taken, nor are the screenshots of the merge GitHub synthesises for a ``pull_request`` run: the
manifest names the commit it photographed, and it must be the head. Each review acquires them
again for the head it reviews, so a fix or a sync, which move the head, take new ones.

**The artifact** (:func:`choose_artifact`): the newest artifact named ``ci_artifact`` of that
run, not expired, at most :data:`MAX_ARTIFACT` bytes. It is a zip archive with
:data:`MANIFEST` at its root, ``{"screenshots": [{"sha", "view", "viewport": {"width",
"height"}, "path"}]}``: the commit photographed, the id of the view (of the index of the
references), its viewport and the path of the image inside the archive.

**The extraction** (:func:`read_artifact`) is in memory: an archive with an absolute path, a
``..`` component, a backslash or a symbolic link among its entries is refused whole, and so is
one larger than :data:`MAX_TOTAL` once extracted. The images reach the disk only in
``visual.TURN_DIR`` of the copy of the reviewer, under names devloop gives them, for that turn
only (:func:`materialize`).

What cannot be compared (no run, a run still in progress, an artifact missing, invalid or whose
data does not decompress, a manifest of another commit, a view without a screenshot or with
another viewport, references that cannot be read, an image that is not whole in its format,
:func:`_image_problem`, or that the CLI of the reviewer refuses once attached) never fails the
review nor holds the PR: the reviewer compares what it can, and devloop adds to its review a
non-blocking note (:func:`note`) that says what it skipped and why.
"""

import io
import json
import re
import stat
import struct
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .config import repository_path
from .i18n import Catalog
from .visual import IMAGE_TYPES, READ, TURN_DIR, VisualError, _view_id

try:
    import lzma
except ImportError:  # a Python built without it: zipfile cannot read LZMA entries either
    lzma = None

# The step of the reviewers' turns, beside ``visual.IMPLEMENT`` and ``visual.FIX``.
REVIEW = 'review'
# The file of the archive that describes the screenshots.
MANIFEST = 'manifest.json'
# The most bytes of an archive devloop downloads, of the files it holds once extracted, and
# of each of them.
MAX_ARTIFACT = 50 * 1024 * 1024
MAX_TOTAL = 200 * 1024 * 1024
MAX_FILE = 25 * 1024 * 1024

_COMMIT = re.compile(r'[0-9a-f]{40}([0-9a-f]{24})?')
_SAFE = re.compile(r'[^A-Za-z0-9._-]')
# What reading a damaged archive raises: zipfile itself, and its decompressors (zlib, bz2
# with OSError and EOFError, lzma), an unsupported method too (NotImplementedError).
_EXTRACTION_ERRORS = (zipfile.BadZipFile, OSError, ValueError, RuntimeError, EOFError,
                      NotImplementedError, zlib.error,
                      *((lzma.LZMAError,) if lzma is not None else ()))

TEXTS = Catalog(
    en={
        'title': 'Visual comparison skipped',
        'detail': ('devloop did not give the reviewer the comparison of {what} with the '
                   'screenshots of the head {head}: {reason}. The note does not block the PR: '
                   'the next review acquires the screenshots of its head again.'),
        'all': 'the views of the issue',
        'some': 'some views of the issue',
    },
    it={
        'title': 'Confronto visivo saltato',
        'detail': ('devloop non ha dato al reviewer il confronto di {what} con le schermate '
                   'dell\'head {head}: {reason}. La nota non blocca la PR: la prossima review '
                   'acquisisce di nuovo le schermate del suo head.'),
        'all': 'le viste dell\'issue',
        'some': 'alcune viste dell\'issue',
    },
)


class Unavailable(Exception):
    """The screenshots of the head cannot be compared: the reason, for the note."""


@dataclass(frozen=True)
class Shot:
    """A screenshot of the manifest: the ``view`` it shows, the commit ``sha`` it photographed,
    its viewport and the bytes of its image, of type ``suffix``."""
    view: str
    sha: str
    width: int
    height: int
    suffix: str
    data: bytes


@dataclass(frozen=True)
class Comparison:
    """What the reviewers of a head get: the ``reference`` (``visual.Reference``), the ``head``
    and the ``run`` the screenshots come from, ``pairs``, each ``(View, reference bytes,
    Shot)`` in the order of the issue, and ``skipped``, the views left out, each with its
    reason."""
    reference: object
    head: str
    run: int
    workflow: str
    pairs: tuple
    skipped: tuple


def _positive(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def choose_run(runs, head, workflow):
    """The run of ``runs`` (``CI.workflow_head_runs``) whose screenshots the reviewers get: the
    latest one completed with success on ``head`` exactly, a re-run counting at the time it
    started last. Raises Unavailable when there is none: still in progress, failed, or none at
    all."""
    mine = [r for r in runs if isinstance(r, dict) and r.get('head_sha') == head
            and isinstance(r.get('id'), int)]
    done = [r for r in mine if r.get('status') == 'completed' and r.get('conclusion') == 'success']
    if done:
        return max(done, key=lambda r: (str(r.get('run_started_at') or r.get('created_at') or ''),
                                        r.get('run_attempt') or 0, r['id']))
    if any(r.get('status') != 'completed' for r in mine):
        raise Unavailable(f'the run of `{workflow}` on the head is still in progress: the '
                          'screenshots are not ready yet')
    if mine:
        raise Unavailable(f'no run of `{workflow}` on the head completed with success')
    raise Unavailable(f'no run of `{workflow}` on the head')


def choose_artifact(artifacts, name, run, head):
    """The artifact of ``artifacts`` (``CI.run_artifacts``) named ``name``, of run ``run`` on
    ``head``, not expired: the newest when a re-run uploaded it again. Raises Unavailable when
    there is none, or when it is larger than :data:`MAX_ARTIFACT`."""
    found = [a for a in artifacts if isinstance(a, dict) and a.get('name') == name
             and a.get('expired') is False and a.get('run_id') == run
             and a.get('head_sha') == head and isinstance(a.get('id'), int)]
    if not found:
        raise Unavailable(f'the run {run} has no artifact `{name}` of the head, or it expired')
    chosen = max(found, key=lambda a: (str(a.get('created_at') or ''), a['id']))
    size = chosen.get('size_in_bytes')
    if not isinstance(size, int) or size > MAX_ARTIFACT:
        raise Unavailable(f'the artifact `{name}` is larger than {MAX_ARTIFACT} bytes')
    return chosen


def _entry_name(name):
    """Whether ``name``, of an entry of an archive, stays inside the directory it is extracted
    in: relative, without a backslash, a drive, or an empty, ``.`` or ``..`` component (a
    trailing ``/`` marks a directory)."""
    return repository_path(name[:-1] if name.endswith('/') else name) and ':' not in name


def _members(data):
    """``{name: bytes}`` of the files of the zip archive ``data``. Raises Unavailable for an
    archive that cannot be read, holds an entry outside its directory or a symbolic link, a
    name twice, or more than the limits once extracted."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except _EXTRACTION_ERRORS as exc:
        raise Unavailable(f'the artifact is not a zip archive: {exc}') from None
    total, files = 0, {}
    for info in infos:
        name = info.filename
        if not _entry_name(name):
            raise Unavailable(f'the artifact has an entry outside its directory: {name[:80]!r}')
        if stat.S_ISLNK(info.external_attr >> 16):
            raise Unavailable(f'the artifact has a symbolic link: {name[:80]!r}')
        if name.endswith('/'):
            continue
        if name in files:
            raise Unavailable(f'the artifact has the entry {name[:80]!r} twice')
        total += info.file_size
        if info.file_size > MAX_FILE or total > MAX_TOTAL:
            raise Unavailable('the artifact is too large once extracted')
        files[name] = info
    try:
        return {name: archive.read(info) for name, info in files.items()}
    except _EXTRACTION_ERRORS as exc:
        raise Unavailable(f'the artifact cannot be extracted: {exc}') from None


def read_artifact(data, head):
    """``{view: Shot}`` of the zip archive ``data`` of the screenshots of ``head``, its
    manifest checked whole. Raises Unavailable for an archive refused by its entries
    (``_members``), a manifest missing, not JSON or not of its form, an entry with a field
    missing or invalid, a view twice, an image missing or of another format, or a commit other
    than ``head``: then nothing of it is used."""
    files = _members(data)
    if MANIFEST not in files:
        raise Unavailable(f'the artifact has no `{MANIFEST}` at its root')
    try:
        manifest = json.loads(files[MANIFEST].decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise Unavailable(f'`{MANIFEST}` is not JSON: {exc}') from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get('screenshots'), list):
        raise Unavailable(f'`{MANIFEST}` is not an object with the list `screenshots`')
    shots = {}
    for n, entry in enumerate(manifest['screenshots'], 1):
        where = f'`{MANIFEST}`, screenshot {n}'
        if not isinstance(entry, dict):
            raise Unavailable(f'{where}: not an object')
        missing = [k for k in ('sha', 'view', 'viewport', 'path') if k not in entry]
        if missing:
            raise Unavailable(f'{where}: missing {", ".join(missing)}')
        sha, view, viewport, path = (entry['sha'], entry['view'], entry['viewport'],
                                     entry['path'])
        if not isinstance(sha, str) or not _COMMIT.fullmatch(sha):
            raise Unavailable(f'{where}: `sha` is not a commit')
        if sha != head:
            raise Unavailable(f'the screenshots are of the commit {sha[:12]}, not of the head '
                              f'{head[:12]}')
        if not _view_id(view):
            raise Unavailable(f'{where}: `view` is not a word without spaces nor backticks')
        if view in shots:
            raise Unavailable(f'{where}: the view `{view}` is repeated')
        if (not isinstance(viewport, dict)
                or not all(_positive(viewport.get(k)) for k in ('width', 'height'))):
            raise Unavailable(f'{where} (`{view}`): `viewport` needs `width` and `height`, '
                              'positive integers')
        if not isinstance(path, str) or not _entry_name(path) or path.endswith('/'):
            raise Unavailable(f'{where} (`{view}`): `path` is not a path inside the artifact')
        suffix = PurePosixPath(path).suffix.lower()
        if suffix not in IMAGE_TYPES:
            raise Unavailable(f'{where} (`{view}`): `path` is not one of '
                              f'{", ".join(IMAGE_TYPES)}')
        if path not in files:
            raise Unavailable(f'{where} (`{view}`): the artifact has no file {path[:80]!r}')
        shots[view] = Shot(view, sha, viewport['width'], viewport['height'], suffix,
                           files[path])
    return shots


_FORMATS = {'.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG', '.gif': 'GIF', '.webp': 'WebP'}
_PNG = b'\x89PNG\r\n\x1a\n'


# The channels of each colour type of PNG, and the bit depths it admits.
_PNG_COLOURS = {0: (1, (1, 2, 4, 8, 16)), 2: (3, (8, 16)), 3: (1, (1, 2, 4, 8)),
                4: (2, (8, 16)), 6: (4, (8, 16))}
# The seven passes of Adam7, an interlaced PNG: ``(x0, y0, dx, dy)``.
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2),
          (0, 1, 1, 2))
# The most bytes the pixels of an image may take once decompressed: more is no screenshot.
MAX_PIXELS = 512 * 1024 * 1024


def _scanlines(header):
    """The size of each scanline, its filter byte included, of the PNG of ``header``, the body
    of its ``IHDR``, in the order of its data; None for a header no decoder reads."""
    width, height, depth, colour, method, filtering, interlace = struct.unpack('>IIBBBBB',
                                                                               header)
    channels, depths = _PNG_COLOURS.get(colour, (0, ()))
    if (0 in (width, height) or depth not in depths or method or filtering
            or interlace not in (0, 1)):
        return None
    passes = _ADAM7 if interlace else ((0, 0, 1, 1),)
    sizes = []
    for x0, y0, dx, dy in passes:
        columns = (width - x0 + dx - 1) // dx if width > x0 else 0
        rows = (height - y0 + dy - 1) // dy if height > y0 else 0
        if columns and rows:
            sizes.append((rows, 1 + (columns * channels * depth + 7) // 8))
    if sum(rows * size for rows, size in sizes) > MAX_PIXELS:
        return None
    return (size for rows, size in sizes for _ in range(rows))


def _png(data):
    """Whether ``data`` is a whole PNG: its signature, its chunks each with its CRC, ``IHDR``
    first with a size, a bit depth and a colour type a decoder reads, ``PLTE`` before the
    pixels of a palette image, ``IDAT`` whose zlib stream decompresses to its end into
    exactly the scanlines ``IHDR`` declares, each with a known filter, ``IEND`` last."""
    if not data.startswith(_PNG):
        return False
    at, kinds, stream = len(_PNG), [], zlib.decompressobj()
    # The scanlines still to come, the bytes left of the current one, a palette image.
    lines, left, palette = None, 0, False

    def pixels(chunk):
        nonlocal left
        at = 0
        while at < len(chunk):
            if not left:
                size = next(lines, None)
                if size is None or chunk[at] > 4:  # more than the pixels, an unknown filter
                    return False
                left = size
            taken = min(left, len(chunk) - at)
            left, at = left - taken, at + taken
        return True

    while at + 12 <= len(data):
        length, kind = struct.unpack('>I4s', data[at:at + 8])
        body = data[at + 8:at + 8 + length]
        if len(body) != length or data[at + 8 + length:at + 12 + length] != struct.pack(
                '>I', zlib.crc32(kind + body)):
            return False
        kinds.append(kind)
        if kind == b'IHDR':
            if length != 13 or len(kinds) != 1:
                return False
            lines, palette = _scanlines(body), body[9] == 3
            if lines is None:
                return False
        if kind == b'IDAT':
            if lines is None or (palette and b'PLTE' not in kinds):
                return False
            try:  # in bounded steps: the size of the pixels is not that of the file
                chunk = stream.decompress(body, 1 << 20)
                if not pixels(chunk):
                    return False
                while stream.unconsumed_tail and chunk:
                    chunk = stream.decompress(stream.unconsumed_tail, 1 << 20)
                    if not pixels(chunk):
                        return False
            except zlib.error:
                return False
        at += 12 + length
        if kind == b'IEND':
            break
    return (kinds[:1] == [b'IHDR'] and kinds[-1:] == [b'IEND'] and b'IDAT' in kinds
            and stream.eof and not left and lines is not None and next(lines, None) is None)


def _image_problem(data, suffix):
    """Why ``data``, an image of type ``suffix`` (one of ``visual.IMAGE_TYPES``), cannot be
    given to a reviewer's CLI, which would refuse it and fail the turn: '' when it has the
    structure of its format whole, for a PNG its pixels too (``_png``). Not a full decoder:
    a turn whose CLI still refuses an image it got attached runs again without them
    (``ActionsMixin._without_images``)."""
    kind = _FORMATS[suffix]
    if kind == 'PNG':
        whole = _png(data)
    elif kind == 'JPEG':
        whole = data.startswith(b'\xff\xd8\xff') and data.rfind(b'\xff\xd9') > 2
    elif kind == 'GIF':
        whole = (data[:6] in (b'GIF87a', b'GIF89a') and len(data) > 13
                 and 0 not in struct.unpack('<HH', data[6:10])
                 and data.rstrip(b'\0').endswith(b';'))
    else:
        whole = (len(data) >= 16 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'
                 and 12 <= struct.unpack('<I', data[4:8])[0] <= len(data) - 8
                 and data[12:16] in (b'VP8 ', b'VP8L', b'VP8X'))
    return '' if whole else f'not a valid {kind} image ({len(data)} bytes)'


def compare(reference, shots, head, run, workflow):
    """The ``Comparison`` of ``reference`` (``visual.Reference``) with ``shots``
    (:func:`read_artifact`): a pair for each view of the reference whose screenshot has its
    viewport, and whose two images have the structure of their format (``_image_problem``),
    the others skipped with their reason. Raises Unavailable when no view is left."""
    pairs, skipped = [], []
    for view, data in reference.views:
        shot = shots.get(view.id)
        if shot is None:
            skipped.append((view.id, 'the artifact has no screenshot of it'))
        elif (shot.width, shot.height) != (view.width, view.height):
            skipped.append((view.id, f'its screenshot is {shot.width}x{shot.height}, its '
                                     f'reference {view.width}x{view.height}'))
        elif problem := _image_problem(data, PurePosixPath(view.image).suffix.lower()):
            skipped.append((view.id, f'its reference image is {problem}'))
        elif problem := _image_problem(shot.data, shot.suffix):
            skipped.append((view.id, f'its screenshot is {problem}'))
        else:
            pairs.append((view, data, shot))
    if not pairs:
        raise Unavailable('; '.join(f'`{v}`: {why}' for v, why in skipped))
    return Comparison(reference, head, run, workflow, tuple(pairs), tuple(skipped))


def skipped_reason(comparison):
    """The reason of the views ``comparison`` left out, or '' when it has none."""
    return '; '.join(f'`{v}`: {why}' for v, why in comparison.skipped)


def note(reason, head, language, partial=False):
    """The non-blocking finding devloop adds to a review whose comparison was skipped for
    ``reason`` (``partial``: for some views only), in the schema of the review."""
    t = TEXTS.texts(language)
    return {'file': '', 'line': 0, 'title': t('title'),
            'detail': t('detail', what=t('some' if partial else 'all'), head=head[:12],
                        reason=reason),
            'suggested_fix': '', 'security': False}


def materialize(comparison, workdir):
    """Write the images of ``comparison`` in ``visual.TURN_DIR`` of the copy ``workdir``,
    which must not exist, under names devloop gives them: ``(reference, head)`` paths relative
    to ``workdir`` for each pair, in order."""
    target = Path(workdir) / TURN_DIR
    if target.exists() or target.is_symlink():
        raise VisualError(f'`{TURN_DIR}` already exists in the worktree: devloop writes the '
                          'images of the visual comparison there')
    target.mkdir(mode=0o755)
    paths = []
    for n, (view, data, shot) in enumerate(comparison.pairs, 1):
        stem = f'{n:02d}-{_SAFE.sub("_", view.id)}'
        reference = f'{stem}-reference{PurePosixPath(view.image).suffix.lower()}'
        head = f'{stem}-head{shot.suffix}'
        (target / reference).write_bytes(data)
        (target / head).write_bytes(shot.data)
        paths.append((f'{TURN_DIR}/{reference}', f'{TURN_DIR}/{head}'))
    return paths


def prompt_section(how, comparison, paths):
    """The section "Visual comparison" of the prompt of a reviewer whose CLI looks at the
    images as ``how`` (``visual.READ`` or ``visual.ATTACH``), with their ``paths``
    (:func:`materialize`)."""
    look = ('Look at each image with your tool for reading files.' if how == READ else
            'The images are attached to this prompt, in the order of the list, the reference '
            'of each view before its screenshot; the files are at the paths below too.')
    reference = comparison.reference
    items = '\n'.join(
        f'- `{view.id}`: route `{view.route}`, viewport {view.width}x{view.height}; reference '
        f'`{ref}` (`{reference.directory}/{view.image}` in the base), screenshot of the head '
        f'`{head}`'
        for (view, _, _), (ref, head) in zip(comparison.pairs, paths))
    skipped = ''
    if comparison.skipped:
        skipped = ('\n\ndevloop could not compare these views, and records a non-blocking note '
                   f'for them: {skipped_reason(comparison)}. Do not report their missing '
                   'comparison.')
    return ('\n\n## Visual comparison\n\n'
            'The issue declares the views below in its section "Viste visive" (item 12 of '
            '"What to check"). For each, the reference image of the base commit '
            f'`{reference.base[:12]}` recorded for this PR, and the screenshot of the head '
            f'`{comparison.head[:12]}` that the CI of the project took (run {comparison.run} of '
            f'`{comparison.workflow}`). {look}\n\n{items}{skipped}\n\n'
            'Compare the structure of each pair, not its pixels: the judgement is yours. A '
            '**structural visual difference** is a block, a filter, a button, a table or a part '
            'of the layout that the head lacks, adds, or has of another kind or in another '
            'place or order than the reference. Report each one as a blocking finding, titled '
            '`Visual structural difference: <view>`, with `file` empty and `line` 0, naming in '
            '`evidence` the view, the element and what each of the two images shows. The real '
            'content is never a difference: texts, numbers, dates, data, pictures, the number '
            'of rows of a table. A difference the description of the PR declares with a reason '
            'is still yours to judge. In the next rounds these findings follow the cycle of the '
            'others: judge them on the screenshots of the new head.\n\n'
            f'The files under `{TURN_DIR}/` are for this turn only: do not change or move '
            'them; devloop removes them after your turn.\n')


def skipped_section(reason):
    """The section "Visual comparison" of the prompt of a reviewer that gets no images,
    because they could not be compared for ``reason``."""
    return ('\n\n## Visual comparison\n\n'
            'The issue declares views in its section "Viste visive", but devloop could not give '
            f'you their comparison: {reason}. Skip item 12 of "What to check": do not report '
            'the structure of the views nor the missing comparison; devloop records a '
            'non-blocking note for it.\n')
