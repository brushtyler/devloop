"""The checkpoints of the paginated reads of the GitHub API: REST (#1161, part 2a of #1159) and
GraphQL (#1218, part 2b).

For a GraphQL read (``github.GitHub._graphql_pages``) the output of a page is the JSON of its
answer, the address of the next page the variables of its pagination as JSON (``$after`` or
``$before``, with the ``$first`` of a list), and the query the arguments of the `gh api graphql`
of the first page with what else tells the read from another (the most nodes of a list); the
rest is as for REST, below.

A client with the wait on the limit of the GitHub API (``apilimit``) reads a paginated REST
endpoint (a `gh api --paginate`) one page at a time, following the ``Link: <…>; rel="next"`` of
each answer, instead of leaving the pagination to `gh`. After each page that has a next one it
records a **checkpoint** of the logical read: the output of the pages read, in their order, and
the address of the next page. A read stopped by a limit, by a transient error of GitHub, by a
timeout or by a restart starts again from that page, when the same logical read is asked again,
without reading again the pages already read and without skipping one; the read that reaches
its last page returns every page, in the order GitHub gave them, and drops its checkpoint. A
read that fails never returns a partial result: its checkpoint only lets the next attempt go on.

A logical read is the project (the ``state_dir``), the repository, the identity of the client
(the key of its ``apilimit.Limit``: the slug of its app, or ``AMBIENT``) and the query (the
arguments of its `gh api`): each has its own file, ``<state_dir>/api-pages/<sha256>.json``
(version 1), written atomically under the exclusive ``flock`` of ``api-pages.lock``, as the quota
(``quota.LockedState``): ``{"version": 1, "repo", "identity", "query", "pages", "next",
"updated"}``, ``updated`` in UTC ISO 8601. Nothing is shared between projects: each
``state_dir`` has its own checkpoints, read with the credentials of its own clients.

A checkpoint older than ``MAX_AGE`` (two hours: more than the longest wait of a limit, the reset
of the hour, and than the longest pause of devloop) is stale: the read starts from the first
page, and the stale files are removed when a read records a checkpoint. A failure that a new
attempt would not change (an answer 4xx that is not a limit: the object no longer exists, a
query refused) drops the checkpoint too.

The guarantee is about the result of a paginated read: complete, in order, with no page lost or
repeated. The pages GitHub numbers by offset can still move between two pages, as without an
interruption. It is not about what is done with the result: the deliveries of ``devloop
watch`` (stdout, ``--exec``) and the stream of the events keep the guarantees of their own (the
state saved before the lines are delivered).
"""

import hashlib
import json
import time

from .quota import LockedState
from .unavailability import iso, parse_iso

DIR = 'api-pages'
LOCK = 'api-pages.lock'
VERSION = 1
# Seconds after its last page a checkpoint is no longer resumed.
MAX_AGE = 2 * 3600


def read_key(repo, identity, query):
    """The name of the file of the logical read of ``query`` (the arguments of `gh api`) by
    ``identity`` on ``repo``."""
    raw = json.dumps([repo, identity, list(query)], separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


class Pages:
    """The checkpoints of the paginated reads of the clients of ``identity`` in ``state_dir``.
    ``clock`` is the wall clock: the files are shared by processes."""

    def __init__(self, state_dir, identity, clock=time.time):
        self.state_dir = state_dir
        self.identity = identity
        self._clock = clock

    def now(self):
        return self._clock()

    def of(self, repo, query):
        """The ``Checkpoint`` of the logical read of ``query`` on ``repo``."""
        return Checkpoint(self, repo, query)

    def prune(self):
        """Remove the checkpoints older than ``MAX_AGE`` and those that cannot be read, of any
        identity of the project. A file that cannot be removed does not stop the others: the
        first such error is raised once every file has been tried, for the caller to log."""
        folder = Checkpoint(self, '', ()).path.parent
        try:
            files = sorted(folder.glob('*.json'))
        except OSError:
            return
        now = self.now()
        failure = None
        for path in files:
            try:
                raw = json.loads(path.read_text(encoding='utf-8'))
                updated = parse_iso(raw.get('updated')) if isinstance(raw, dict) else None
            except (OSError, ValueError, RecursionError):
                updated = None
            if updated is None or now - updated > MAX_AGE:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    failure = failure or exc
        if failure is not None:
            raise failure


class Checkpoint(LockedState):
    """The checkpoint of one logical read: ``load``, ``save`` after each page with a next one,
    ``drop`` once complete, or after a failure that a new attempt would not change."""

    def __init__(self, pages, repo, query):
        self.pages = pages
        self.repo = repo
        self.query = list(query)
        super().__init__(pages.state_dir, f'{DIR}/{read_key(repo, pages.identity, query)}.json',
                         LOCK)

    def _read(self):
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError):
            return {'entry': None}
        return {'entry': raw if self._valid(raw) else None}

    def _valid(self, raw):
        if not isinstance(raw, dict) or raw.get('version') != VERSION:
            return False
        if (raw.get('repo'), raw.get('identity'), raw.get('query')) != (
                self.repo, self.pages.identity, self.query):
            return False
        pages, nxt = raw.get('pages'), raw.get('next')
        if not isinstance(pages, list) or not pages or not all(isinstance(p, str) for p in pages):
            return False
        return isinstance(nxt, str) and bool(nxt) and parse_iso(raw.get('updated')) is not None

    def _write(self, data):
        entry = data['entry']
        if entry is None:
            self.path.unlink(missing_ok=True)
            return
        self._replace(entry)

    def load(self):
        """``(pages, next)`` of the read to resume: the output of the pages already read, in
        their order, and the address of the next one; None without a checkpoint, or with a
        stale one (``MAX_AGE``), which is dropped."""
        if not self.path.exists():
            return None
        with self._locked() as data:
            entry = data['entry']
            if entry is None:
                data['entry'] = None
                self.path.unlink(missing_ok=True)
                return None
            if self.pages.now() - parse_iso(entry['updated']) > MAX_AGE:
                data['entry'] = None
                return None
            return list(entry['pages']), entry['next']

    def save(self, pages, nxt):
        """Record the ``pages`` read, in their order, and the address ``nxt`` of the next."""
        with self._locked() as data:
            data['entry'] = {'version': VERSION, 'repo': self.repo,
                             'identity': self.pages.identity, 'query': self.query,
                             'pages': list(pages), 'next': nxt,
                             'updated': iso(self.pages.now())}

    def drop(self):
        """Remove the checkpoint, if any."""
        if not self.path.exists():
            return
        with self._locked() as data:
            data['entry'] = None
        self.path.unlink(missing_ok=True)
