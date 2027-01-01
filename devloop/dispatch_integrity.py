"""The integrity check of the dispatcher (#820): ``IntegrityMixin`` of ``Dispatcher``.

Before the reviewers of a new round, and before a promotion of level 0, the dispatcher runs the
deterministic check of :mod:`.integrity` on the diff of the PR against its base (no turn, no
token). On that head:

- an open integrity finding the head no longer has is closed ``resolved`` by ``integrity``;
- a hit that no integrity finding covers yet (open, withdrawn, or closed by the operator) opens a
  round of its own: a review record of the dispatcher, owner ``integrity``, that sends the PR to
  the fix as a CI failure does (``review.integrity_review``). At level 0 its findings stay open,
  and the promotion goes to the operator.
- a hit that counts lines (assertions removed, Java tests removed) is first reduced to the lines
  of the base it removes beyond those its withdrawn findings, or those the operator closed,
  already cover (#986, ``uncovered``): another balance of the other lines of the diff is no new
  hit, and opens no round; one more line removed, even with the text of one already covered, is
  a new finding of that line only. Each line is named by its text, its rank among the lines of
  its file at the merge base with that text, and the digest of that file
  (``integrity.identify``): a merge base whose file changed has none of the lines covered,
  but those a withdrawal with a citation still found in its source covers on the former base
  and the alignment of the two files names uniquely (#1215, ``integrity.carry``); a closed
  finding without its lines covers by its fingerprint only on the merge base of its round
  (``_rebased_without_lines``).

A reviewer who marks an integrity finding ``withdrawn``, or the supervisor with ``/devloop
finding <key> withdrawn <reason>``, closes it only with a citation devloop finds literally in
its source (``integrity.parse_citation``, ``integrity.verify_citation``): the text of the issue
as devloop took it on, a ``/devloop approve`` of the operator on the issue, an ADR on the base
branch. Without one it stays open. The operator closes it with ``/devloop finding``, with a
reason and no citation; the coordinator never does.
"""

from collections import Counter

from .apps import DISPATCHER
from .integrity import (TEXTS, base_digest, beyond, carry, check, identify, parse_citation,
                        rename_records, verify_citation)
from .ledger import collect as ledger_collect
from .ledger import request_hash
from .markdown import dispatcher_header, marker_room, publishable, render_review
from .review import (INTEGRITY, OPERATOR, closes, integrity_findings, integrity_review,
                     open_findings, owner_of)
from .supervision import ADR_DIR
from .workspace import WorkspaceError


def _kept(closures):
    """The keys of the integrity findings withdrawn, or closed by the operator."""
    return {c['key'] for c in closures if closes(c, INTEGRITY)
            and (c.get('status') == 'withdrawn' or c.get('by') == OPERATOR)}


def withdrawn_citations(closures):
    """``{key: reason}`` of the integrity findings withdrawn with a verified citation (a
    reviewer, the supervisor), the text that holds it: the only ones whose lines a new merge
    base can carry, once the citation is found again (#1215)."""
    return {c['key']: c.get('reason') or '' for c in closures
            if c.get('by') == INTEGRITY and c.get('status') == 'withdrawn'
            and isinstance(c.get('citation'), dict)}


def integrity_rounds(reviews):
    """``(receipt, finding)`` of each finding of the rounds of the integrity check in
    ``reviews``: ``receipt`` the ``base`` and ``head`` its round was checked on, None when its
    record has none it can read."""
    for record in reviews:
        if owner_of(record) != INTEGRITY:
            continue
        receipt = record.get('receipt')
        if not isinstance(receipt, dict) \
                or not all(isinstance(receipt.get(k), str) for k in ('base', 'head')):
            receipt = None
        for f in record['blocking_findings']:
            yield receipt, f


def covered_fingerprints(reviews, closures, reduced=False, rebased=()):
    """The fingerprints of the hits the integrity findings of ``reviews`` already cover: those
    still open, those withdrawn, and those the operator closed. One closed ``resolved`` by the
    check covers nothing: when the hit comes back, it is a new finding. One withdrawn, or
    closed by the operator, with the lines it removes covers those lines (``covered_removals``),
    not its fingerprint, which does not tell them apart (#986). Of a hit ``reduced`` to the
    lines left beyond them (``uncovered``), only those still open: its count is the number of
    those lines, not the balance of its file, and the balance a closed finding without lines
    recorded would cover it by chance. Nor one closed without lines whose key is in
    ``rebased`` (``IntegrityMixin._rebased_without_lines``, #1215): its file changed at the
    merge base since its round, and the balance it covered may now be of other lines."""
    opened = integrity_findings(reviews)
    still_open = {f['key'] for f in open_findings(reviews, closures)}
    kept = set() if reduced else _kept(closures) - set(rebased)
    return {f.get('fingerprint') for key, f in opened.items()
            if key in still_open or key in kept and not isinstance(f.get('removed'), list)}


def covered_removals(reviews, closures):
    """``{(rule, file): Counter}`` (#986): the identities (``integrity.identify``) of the lines
    of the base that the integrity findings withdrawn, or closed by the operator, of a hit that
    counts already cover, by their rule and file. A finding written before #986 has none, and
    covers its hit by its fingerprint only."""
    kept, covered = _kept(closures), {}
    for key, f in integrity_findings(reviews).items():
        removed = f.get('removed')
        if key in kept and isinstance(removed, list):
            covered.setdefault((f.get('rule'), f.get('file')), Counter()).update(
                d for d in removed if isinstance(d, str))
    return covered


def uncovered(hits, covered):
    """``hits`` without the lines of the base ``covered`` (``covered_removals``) already covers
    (#986): a hit that counts whose lines are all covered is gone, one with more lines is a hit
    of those lines only (``integrity.beyond``). Returns ``(hit, reduced)`` pairs, ``reduced``
    True for a hit of the lines left only (``covered_fingerprints``)."""
    pairs = ((hit, beyond(hit, covered.get((hit.rule, hit.path), ()))) for hit in hits)
    return [(left, left is not hit) for hit, left in pairs if left is not None]


def open_integrity(reviews, closures):
    """The integrity findings of ``reviews`` still open, oldest first (#820)."""
    return [f for f in open_findings(reviews, closures) if f['owner'] == INTEGRITY]


def status_lines(reviews, closures, language):
    """The lines ``devloop status`` shows under a PR: one per open integrity finding, with its
    key, its rule, its file and its line."""
    t = TEXTS.texts(language)
    return [t('status_line', finding=f['key'], rule=f.get('rule', '?'), path=f.get('file', ''),
              line=f.get('line', 0)) for f in open_integrity(reviews, closures)]


class IntegrityMixin:
    """The integrity check of the dispatcher (#820)."""

    def _integrity_check(self, pr, receipt, round_no, max_rounds, ci):
        """Run the integrity check on the head of ``receipt`` against its base: record
        ``resolved`` the open integrity findings the head no longer has, then publish a round of
        the check, ``round_no``, with the hits no finding covers yet. Returns that record, or
        None when there is no new hit. A diff that cannot be read raises, as any other step:
        the check never passes by default."""
        cfg = self.cfg
        t = TEXTS.texts(cfg.language)
        hits, renames = check(self.ws.integrity_diff(receipt['base'], receipt['head']),
                              cfg.integrity)
        self._log_renames(renames, pr.head_sha)
        # #986: a withdrawn finding of a hit that counts covers the lines of the base it
        # removes, each by its identity in the file at the merge base, not its balance, and on
        # that same base only; the lines removed beyond them are a hit.
        bases = {path: self.ws.diff_texts(receipt['base'], receipt['head'], path)[0]
                 for path in {hit.path for hit in hits if hit.removed}}
        counting = {hit.fingerprint for hit in hits if hit.removed}
        hits = [identify(hit, bases[hit.path]) if hit.removed else hit for hit in hits]
        removals = covered_removals(pr.reviews, pr.closures)
        self._carry_withdrawals(pr, receipt, hits, bases, removals)
        rebased = self._rebased_without_lines(pr, receipt, counting, bases)
        pairs = uncovered(hits, removals)
        hits = [hit for hit, _ in pairs]
        present = {hit.fingerprint for hit in hits}
        author = self._app_login(DISPATCHER) or 'devloop dispatcher'
        resolved = [{'key': f['key'], 'status': 'resolved', 'by': INTEGRITY, 'author': author,
                     'reason': t('resolved', head=pr.head_sha[:12]), 'head_sha': pr.head_sha}
                    for f in open_integrity(pr.reviews, pr.closures)
                    if f.get('fingerprint') not in present]
        if resolved:
            self._publish_closures(pr, resolved)
            self.log(f'  integrity: {len(resolved)} findings resolved on {pr.head_sha[:12]}')
        covered = {reduced: covered_fingerprints(pr.reviews, pr.closures, reduced, rebased)
                   for reduced in (False, True)}
        new = [hit for hit, reduced in pairs if hit.fingerprint not in covered[reduced]]
        if not new:
            return None
        record = integrity_review(hits=new, previous_open=open_findings(pr.reviews, pr.closures),
                                  round_no=round_no, max_rounds=max_rounds,
                                  head_sha=pr.head_sha, ci=ci, language=cfg.language)
        record['receipt'] = receipt
        if renames:
            record['renamed_tests'] = rename_records(renames)
        # The identities of the removed lines (#986) never make the record too long for GitHub:
        # ``render_review`` would raise ``BodyTooLong`` when its marker does not fit
        # (``marker_room``), so the longest lists go first, before rendering, and their findings
        # are covered by their fingerprint only.
        for f in sorted(record['blocking_findings'], key=lambda f: -len(f.get('removed', ()))):
            if not f.get('removed') or marker_room(dispatcher_header(), 'review', record,
                                                   language=cfg.language) >= 0:
                break
            del f['removed']
        self.gh.comment(pr.number, render_review(record, dispatcher_header(),
                                                 language=cfg.language))
        self.log(f'  integrity: {len(new)} new findings on {pr.head_sha[:12]} ('
                 + ', '.join(sorted({hit.rule for hit in new})) + ')')
        return record

    def _carry_withdrawals(self, pr, receipt, hits, bases, removals):
        """Add to ``removals`` (``covered_removals``) the lines a finding withdrawn with a
        citation covers on a former merge base of the PR and that the merge base of ``receipt``
        keeps (#1215): the base branch merged into the PR changed the file (``bases``, its text
        now), and the identities of its lines with it. A line is carried only when the alignment
        of the two texts names it uniquely (``integrity.carry``), the file at the former base
        is the one the identities were taken in (the receipt of the round of the finding), and
        the citation of the withdrawal is still found in its source. Otherwise, as before, its
        removal is a new hit. The log names the finding and both bases."""
        wanted = {(hit.rule, hit.path) for hit in hits if hit.removed and bases.get(hit.path)}
        cited = withdrawn_citations(pr.closures)
        if not wanted or not cited:
            return
        sources = []
        for old, f in integrity_rounds(pr.reviews):
            where, removed = (f.get('rule'), f.get('file')), f.get('removed')
            if old is None or f.get('key') not in cited or where not in wanted \
                    or not isinstance(removed, list):
                continue
            new = bases[where[1]]
            tag = '@' + base_digest(new)
            former = [d for d in removed if isinstance(d, str) and not d.endswith(tag)]
            if not former:
                continue
            text = self._former_text(old, where[1])
            carried = carry(former, text, new) if text is not None else {}
            if not carried:
                continue
            if not sources:
                sources.append(self._citation_sources(pr.issue))
            if self._cited(sources[0], cited[f['key']]) is None:
                self.log(f'  integrity: {f["key"]} not carried to base '
                         f'{receipt["base"][:12]}: its citation is no longer found')
                continue
            removals.setdefault(where, Counter()).update(carried.values())
            self.log(f'  integrity: {f["key"]}, withdrawn on base {old["base"][:12]} '
                     f'({where[1]} {base_digest(text)}), covers {len(carried)} lines on '
                     f'base {receipt["base"][:12]} ({tag[1:]})')

    def _former_text(self, old, path):
        """The text of ``path`` at the merge base of ``old``, the receipt of a former round of
        the check; None when it cannot be read there."""
        try:
            return self.ws.diff_texts(old['base'], old['head'], path)[0]
        except WorkspaceError:
            return None

    def _rebased_without_lines(self, pr, receipt, counting, bases):
        """The keys of the findings withdrawn, or closed by the operator, without the lines of
        the base they cover (written before #986, or whose identities a record too long for
        GitHub dropped) of a hit that counts lines (``counting``, its fingerprint) whose file
        at the merge base of ``receipt`` (``bases``) is no longer the one of their round, or
        whose file there cannot be read (#1215). Their fingerprint, the balance of the file,
        then no longer tells which lines they covered, so it covers nothing
        (``covered_fingerprints``): the hit is a new finding, to close again."""
        kept, rebased = _kept(pr.closures), set()
        for old, f in integrity_rounds(pr.reviews):
            path = f.get('file')
            if f.get('key') not in kept or isinstance(f.get('removed'), list) \
                    or f.get('fingerprint') not in counting or path not in bases:
                continue
            if old is not None and bases[path] is not None \
                    and self._former_text(old, path) == bases[path]:
                continue
            rebased.add(f['key'])
            self.log(f'  integrity: {f["key"]}, closed without its lines, does not cover '
                     f'{path} on base {receipt["base"][:12]}: the file is not the one of its '
                     f'round')
        return rebased

    def _log_renames(self, renames, head):
        if renames:
            self.log(f'  integrity: tests renamed in place on {head[:12]}: '
                     + ', '.join(f'{r.path} {r.old} -> {r.new}' for r in renames))

    def _integrity_renames(self, receipt):
        """The ``renamed_tests`` of a review record of the round on the head of ``receipt``
        (#857): the tests the integrity check took as renamed in place, not removed, so that a
        reviewer can look at them; empty when there are none."""
        _, renames = check(self.ws.integrity_diff(receipt['base'], receipt['head']),
                           self.cfg.integrity)
        return rename_records(renames)

    def _citation_sources(self, number):
        """``(issue_text, decisions)`` the citations of issue ``number`` are checked against:
        its title and body, None when they changed since the takeover the ledger recorded, and
        the ``/devloop approve`` of the operator on it."""
        issue, _ = self._issue_context(number)
        request = ledger_collect(issue.get('thread') or [], self._signed)['request']
        text = None
        if request is None or request.get('hash') == request_hash(issue['title'],
                                                                   issue.get('body')):
            text = f'{issue["title"]}\n\n{issue.get("body") or ""}'
        return text, [c.get('body') or '' for c in issue.get('decisions') or []]

    def _cited(self, sources, text):
        """The citation of ``text`` as a record, when devloop finds its quote in its source;
        None otherwise."""
        citation = parse_citation(text)
        if citation is None:
            return None
        issue_text, decisions = sources
        if not verify_citation(citation, issue_text, decisions, self.ws.base_text,
                               self.cfg.prompts.adr_dir or ADR_DIR):
            return None
        source, path, quote = citation
        return {'source': source, 'path': path, 'quote': quote}

    def _integrity_withdrawals(self, pr, records):
        """Close the integrity findings the reviewers of ``records`` mark ``withdrawn`` with a
        citation devloop finds in its source; one without stays open, and the comment says
        so. The closures join ``pr.closures`` at once, for the round that follows."""
        still_open = {f['key'] for f in open_integrity(pr.reviews, pr.closures)}
        asked = []
        for record in records:
            if record.get('source') != 'agent':
                continue
            for p in record['previous_findings']:
                if p.get('key') in still_open and p.get('status') == 'withdrawn':
                    asked.append((p['key'], record['reviewer'], p.get('note') or ''))
        if not asked:
            return
        sources = self._citation_sources(pr.issue)
        closed, refused, done = [], [], set()
        for key, who, note in asked:
            if key in done:
                continue
            citation = self._cited(sources, note)
            if citation is None:
                refused.append((key, who))
                continue
            done.add(key)
            closed.append({'key': key, 'status': 'withdrawn', 'by': INTEGRITY, 'author': who,
                           'reason': note, 'head_sha': pr.head_sha, 'citation': citation})
        refused = [(key, who) for key, who in refused if key not in done]
        self._publish_closures(pr, closed, refused)

    def _supervisor_withdrawal(self, pr, key, reason, login, sources):
        """The closure of the supervisor's ``/devloop finding <key> withdrawn <reason>`` of an
        integrity finding, when ``reason`` holds a citation devloop finds in its source; None
        otherwise. ``sources`` is called once, and only here, to read them."""
        citation = self._cited(sources(), reason)
        if citation is None:
            return None
        return {'key': key, 'status': 'withdrawn', 'by': INTEGRITY, 'author': login,
                'reason': reason, 'head_sha': pr.head_sha, 'citation': citation}

    def _publish_closures(self, pr, closed, refused=()):
        """Publish the dispatcher's ``finding`` record of ``closed``, with a line per closure,
        and a line per integrity finding of ``refused`` (``(key, who)``) left open; only those
        lines when nothing is closed. ``closed`` joins ``pr.closures``."""
        t = self._findings_texts()
        it = TEXTS.texts(self.cfg.language)
        lines = []
        for c in closed:
            if c['by'] == INTEGRITY and c['status'] == 'resolved':
                who = t('closed_by_integrity')
            elif c['by'] == INTEGRITY:
                who = it('withdrawn', who=f'`{c["author"]}`', source=c['citation']['source'])
            elif c['by'] == 'ci':
                who = t('closed_by_ci')
            else:
                who = t('closed_by_operator', author=c['author'])
            lines.append(t('closed_line', finding=c['key'], status=t(f'closed_{c["status"]}'),
                           who=who, reason=' '.join(c['reason'].split())))
        lines += ['- ' + it('refused', finding=key, who=f'`{who}`') for key, who in refused]
        if not lines:
            return
        title = t('findings_title') if closed else it('closures_title')
        head = dispatcher_header() + f'\n## {title}\n\n' + '\n'.join(lines)
        if closed:
            self.gh.comment(pr.number, publishable(head + '\n\n' + t('findings_text'), 'finding',
                                                   {'closed': closed}))
            pr.closures = pr.closures + closed
        else:
            self.gh.comment(pr.number, publishable(head))
