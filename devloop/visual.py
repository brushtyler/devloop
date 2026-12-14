"""The visual reference of the implementer and of the fixer (#1061).

A project declares its reference images in the overlay (``[visual_references]``: ``directory``
and ``index``, ``config.VisualReferences``); off without the table. The index is a JSON object
``{"views": [{"id", "route", "image", "viewport": {"width", "height"}}]}``: ``image`` relative to
``directory``, ``width`` and ``height`` positive integers. An issue lists the ids of the views
it touches, one per item of a bullet list, in a single section "Viste visive"
(:func:`declared_views`); devloop never infers them from the diff or from the text.

The index and the images are read in the commit the branch of the first turn of the
implementation starts from, recorded with the configured paths and the ids (:func:`record`): in
``state_dir`` until the PR is opened (:class:`Snapshots`), then in the PR marker (``visual``).
Implementation, its retries (a new base, a restart, an overlay changed in between) and the fixes
use that index and those images only, whatever a sync or a later change of the overlay does. A reference changed in a PR holds for the PRs after
it, never for that one. A PR opened before #1061, without the record, gets no reference.

The images of a turn are written in its worktree (:data:`TURN_DIR`), for that turn only, and
removed after it: claude reads them with its tool for files, codex gets them attached
(``--image``); a CLI without images (agy) gets none, with a line in the log, and its turn runs as
before (:data:`IMAGE_INPUT`).
"""

import json
import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .acceptance import _FENCE, _closes, _opens
from .config import repository_path

# The title of the section of the issue, compared without case.
SECTION = 'viste visive'
# The field of the PR marker that records the reference of the PR.
MARKER_FIELD = 'visual'
# The directory of the worktree where a turn finds the images, removed after it.
TURN_DIR = '.devloop-visual'
# The image formats both CLIs read.
IMAGE_TYPES = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
# How the CLI of each kind of agent looks at an image: claude reads the file with its tool,
# codex gets it attached to the prompt (``--image``). Any other kind (agy) takes no images.
READ, ATTACH = 'read', 'attach'
IMAGE_INPUT = {'claude': READ, 'codex': ATTACH}
# The steps whose turns get the reference.
IMPLEMENT, FIX = 'implement', 'fix'

_HEADING = re.compile(r'(#{1,6})\s+(.*?)\s*#*\s*')
_BULLET = re.compile(r' {0,3}[-*+]\s+(.*?)\s*')
_COMMIT = re.compile(r'[0-9a-f]{40}([0-9a-f]{24})?')
_SAFE = re.compile(r'[^A-Za-z0-9._-]')
_LINK_MODE = '120000'


class VisualError(ValueError):
    """The visual reference cannot be used: a section of the issue, an index, a record."""


@dataclass(frozen=True)
class View:
    """A view of the index: its ``id``, its ``route``, its ``image`` (relative to the directory
    of the images) and its viewport."""
    id: str
    route: str
    image: str
    width: int
    height: int


@dataclass(frozen=True)
class Reference:
    """What the turns of a step get: the ``base`` commit, the ``directory`` of the images and
    the selected ``views``, each ``(View, bytes)``, in the order of the issue."""
    base: str
    directory: str
    views: tuple


def _view_id(value):
    return (isinstance(value, str) and bool(value)
            and not any(c.isspace() or c == '`' for c in value))


def _indented_code(line, columns=4):
    """Whether ``line`` is indented as a Markdown code block: ``columns`` columns or more
    before its first character, four outside a list, a tab reaching the next stop of four
    columns (CommonMark)."""
    column = 0
    for char in line:
        if column >= columns:
            return True
        if char == ' ':
            column += 1
        elif char == '\t':
            column += 4 - column % 4
        else:
            break
    return column >= columns


def declared_views(body):
    """The ids of the section "Viste visive" of the issue ``body``, in order and without
    repeats, or None when it has no such section. Headings inside code blocks do not count.
    Raises VisualError for a section that is repeated, empty, or holds anything but a bullet
    list of ids, one per item, each maybe between backticks."""
    ids, found, level, fence = [], 0, None, None
    for line in (body or '').splitlines():
        fenced = _FENCE.match(line)
        if fence is None and _opens(fenced):
            if level is not None:
                raise VisualError('the section "Viste visive" holds a code block: it takes a '
                                  'bullet list of ids only')
            fence = _opens(fenced)
            continue
        if fence is not None:
            if _closes(fenced, fence):
                fence = None
            continue
        heading = _HEADING.fullmatch(line.strip()) if not _indented_code(line) else None
        if heading:
            depth = len(heading.group(1))
            if level is not None and depth > level:
                raise VisualError('the section "Viste visive" holds a heading: it takes a '
                                  'bullet list of ids only')
            level = None
            if heading.group(2).strip().rstrip(':').strip().lower() == SECTION:
                found += 1
                if found > 1:
                    raise VisualError('the issue has more than one section "Viste visive"')
                level = depth
            continue
        if level is None or not line.strip():
            continue
        item = _BULLET.fullmatch(line)
        value = item.group(1) if item else ''
        if len(value) > 2 and value[0] == value[-1] == '`':
            value = value[1:-1]
        if not _view_id(value):
            raise VisualError(f'the section "Viste visive" has a line that is not an item with '
                              f'one id: {line.strip()[:80]!r}')
        if value not in ids:
            ids.append(value)
    if not found:
        return None
    if not ids:
        raise VisualError('the section "Viste visive" lists no view')
    return tuple(ids)


def has_section(body):
    """Whether the issue ``body`` has a section "Viste visive", well formed or not."""
    try:
        return declared_views(body) is not None
    except VisualError:
        return True


def _check_path(entry, base, path, kind, what):
    """Refuse ``path`` unless each of its components is in the tree of commit ``base``, none a
    symbolic link, each but the last a directory and the last of type ``kind`` (``tree`` or
    ``blob``)."""
    parts = path.split('/')
    for n in range(1, len(parts) + 1):
        prefix = '/'.join(parts[:n])
        found = entry(base, prefix)
        if found is None:
            raise VisualError(f'{what} `{path}` is not in the commit {base[:12]}')
        mode, type_ = found
        if mode == _LINK_MODE:
            raise VisualError(f'{what} `{path}`: `{prefix}` is a symbolic link')
        expected = kind if n == len(parts) else 'tree'
        if type_ != expected:
            raise VisualError(f'{what} `{path}`: `{prefix}` is not a '
                              f'{"directory" if expected == "tree" else "file"}')


def _positive(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def load_index(entry, blob, base, directory, index):
    """``{id: View}`` of the whole ``index`` in commit ``base``, every view checked.
    ``entry(base, path)``: ``(mode, type)`` of an entry of its tree, or None; ``blob(base,
    path)``: the bytes of a file, or None. Raises VisualError for an index that is missing, not
    JSON or not of the form of the index, a view with a missing or invalid field, an id
    repeated, an image outside the directory, of another format or missing, or any symbolic
    link among the components of the paths."""
    _check_path(entry, base, directory, 'tree', 'the directory of the images')
    _check_path(entry, base, index, 'blob', 'the index')
    data = blob(base, index)
    if data is None:
        raise VisualError(f'the index `{index}` cannot be read in the commit {base[:12]}')
    try:
        parsed = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise VisualError(f'the index `{index}` is not JSON: {exc}') from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get('views'), list):
        raise VisualError(f'the index `{index}` is not an object with the list `views`')
    views = {}
    for n, raw in enumerate(parsed['views'], 1):
        where = f'the index `{index}`, view {n}'
        if not isinstance(raw, dict):
            raise VisualError(f'{where}: not an object')
        missing = [k for k in ('id', 'route', 'image', 'viewport') if k not in raw]
        if missing:
            raise VisualError(f'{where}: missing {", ".join(missing)}')
        view_id, route, image, viewport = raw['id'], raw['route'], raw['image'], raw['viewport']
        if not _view_id(view_id):
            raise VisualError(f'{where}: `id` is not a word without spaces nor backticks')
        if view_id in views:
            raise VisualError(f'{where}: the id `{view_id}` is repeated')
        if not isinstance(route, str) or not route.strip():
            raise VisualError(f'{where} (`{view_id}`): `route` is not a text')
        if not repository_path(image):
            raise VisualError(f'{where} (`{view_id}`): `image` is not a path inside '
                              f'`{directory}`')
        if PurePosixPath(image).suffix.lower() not in IMAGE_TYPES:
            raise VisualError(f'{where} (`{view_id}`): `image` is not one of '
                              f'{", ".join(IMAGE_TYPES)}')
        if (not isinstance(viewport, dict)
                or not all(_positive(viewport.get(k)) for k in ('width', 'height'))):
            raise VisualError(f'{where} (`{view_id}`): `viewport` needs `width` and `height`, '
                              'positive integers')
        _check_path(entry, base, f'{directory}/{image}', 'blob', f'the image of `{view_id}`')
        views[view_id] = View(view_id, route, image, viewport['width'], viewport['height'])
    return views


def record(base, references, ids):
    """The record of the PR marker (``MARKER_FIELD``): the commit the branch started from, the
    paths of ``references`` (``config.VisualReferences``) and the ids of the issue."""
    return {'base': base, 'directory': references.directory, 'index': references.index,
            'views': list(ids)}


def valid_record(value):
    """Whether ``value`` has the form of :func:`record`."""
    return (isinstance(value, dict) and isinstance(value.get('base'), str)
            and _COMMIT.fullmatch(value['base']) is not None
            and repository_path(value.get('directory')) and repository_path(value.get('index'))
            and isinstance(value.get('views'), list) and bool(value['views'])
            and all(_view_id(v) for v in value['views']))


class Snapshots:
    """The record (:func:`record`) of the implementation of each issue that has no PR yet, kept
    from before its first turn until its PR is opened, so that a retry of it (after a timeout,
    a failure, a restart) gets the same index and images whatever the base of its new worktree
    and the overlay say then. Bound to the request of the issue (its text and its comments, the
    ``request`` of the key of the step): a new text takes a new record. In ``state_dir``
    (``FILE``), so that a restart does not lose it; without ``state_dir``, in this process only.
    A record that cannot be written in ``state_dir`` is not kept at all (:meth:`put`), and the
    caller starts no turn with it. A file that cannot be read counts as empty, and an entry
    that is not valid as missing. Parallel actions share it under a lock."""

    FILE = 'visual-references.json'

    def __init__(self, state_dir=None):
        self._path = Path(state_dir) / self.FILE if state_dir is not None else None
        self._memory = {}
        self._dropped = set()  # dropped in this process, still in a file that was not written
        self._lock = threading.Lock()

    def _load(self):
        if self._path is None:
            return {}
        try:
            data = json.loads(self._path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if k not in self._dropped}

    def _store(self, data):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, self._path)

    def get(self, number, request):
        """The record kept for issue ``number`` with ``request``, or None."""
        with self._lock:
            entry = self._memory.get(str(number)) or self._load().get(str(number))
        if (not isinstance(entry, dict) or entry.get('request') != request
                or not valid_record(entry.get('record'))):
            return None
        return entry['record']

    def put(self, number, request, recorded):
        """Keep ``recorded`` for issue ``number`` with ``request``, in place of any record
        before. False when it could not be written in ``state_dir``: then it is not kept, not
        even in this process, so that no turn runs on a reference a restart would lose
        (#1061)."""
        key, entry = str(number), {'request': request, 'record': recorded}
        with self._lock:
            if self._path is None:
                self._dropped.discard(key)
                self._memory[key] = entry
                return True
            self._memory.pop(key, None)
            try:
                data = self._load()
                data[key] = entry
                self._store(data)
            except (OSError, TypeError, ValueError):
                return False
            self._dropped.discard(key)
            return True

    def drop(self, number):
        """Forget the record of issue ``number``. False when the file could not be written:
        it is forgotten in this process only."""
        key = str(number)
        with self._lock:
            self._memory.pop(key, None)
            if self._path is None:
                return True
            data = self._load()
            if key not in data:
                return True
            del data[key]
            try:
                self._store(data)
            except OSError:
                self._dropped.add(key)
                return False
            return True


def resolve(entry, blob, recorded):
    """The ``Reference`` of the record ``recorded`` (:func:`record`): its index read and checked
    whole in its commit, its views selected, their images read. Raises VisualError for an
    invalid index or an id it does not have."""
    base, directory = recorded['base'], recorded['directory']
    views = load_index(entry, blob, base, directory, recorded['index'])
    unknown = [v for v in recorded['views'] if v not in views]
    if unknown:
        raise VisualError(f'the index `{recorded["index"]}` has no view '
                          f'{", ".join(f"`{v}`" for v in unknown)}')
    selected = []
    for view_id in recorded['views']:
        view = views[view_id]
        data = blob(base, f'{directory}/{view.image}')
        if data is None:
            raise VisualError(f'the image of `{view_id}` cannot be read in the commit '
                              f'{base[:12]}')
        selected.append((view, data))
    return Reference(base, directory, tuple(selected))


def materialize(reference, workdir):
    """Write the images of ``reference`` in ``TURN_DIR`` of the worktree ``workdir``, which must
    not exist; return their paths relative to ``workdir``, in order."""
    target = Path(workdir) / TURN_DIR
    if os.path.lexists(target):
        raise VisualError(f'`{TURN_DIR}` already exists in the worktree: devloop writes the '
                          'reference images of a turn there')
    target.mkdir(mode=0o755)
    paths = []
    for n, (view, data) in enumerate(reference.views, 1):
        name = f'{n:02d}-{_SAFE.sub("_", view.id)}{PurePosixPath(view.image).suffix.lower()}'
        (target / name).write_bytes(data)
        paths.append(f'{TURN_DIR}/{name}')
    return paths


def clear(workdir):
    """Remove ``TURN_DIR`` from the worktree ``workdir``, whatever the turn left there: never
    what a link leads to."""
    target = Path(workdir) / TURN_DIR
    if os.path.islink(target) or os.path.isfile(target):
        os.unlink(target)
    elif os.path.isdir(target):
        shutil.rmtree(target)


def prompt_section(how, reference, paths, step):
    """The section of the prompt of a turn of ``step`` (``IMPLEMENT`` or ``FIX``) whose CLI
    looks at the images as ``how`` (``READ`` or ``ATTACH``), with their ``paths``."""
    look = ('Look at each image with your tool for reading files before you change the '
            'interface.' if how == READ else
            'The images are attached to this prompt, in the order of the list; the files are '
            'at the paths below too.')
    items = '\n'.join(
        f'- `{view.id}`: route `{view.route}`, viewport {view.width}x{view.height}, image '
        f'`{path}` (`{reference.directory}/{view.image}` in the base)'
        for (view, _), path in zip(reference.views, paths))
    where = '`pr_body`' if step == IMPLEMENT else '`summary`'
    return ('\n\n## Visual references\n\n'
            'The issue declares the views below in its section "Viste visive". Their reference '
            f'images are those of the base commit `{reference.base[:12]}`, not of this branch. '
            f'{look}\n\n{items}\n\n'
            f'The files under `{TURN_DIR}/` are for this turn only: do not change, move or '
            'commit them; the dispatcher removes them after your turn. Follow the structure of '
            'the references (layout, order and hierarchy of the elements) in the views you '
            f'change. In the {where}, list the structural differences that remain between the '
            'result and these references, each with its reason, or say that none remains.\n')
