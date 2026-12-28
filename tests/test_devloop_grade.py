"""devloop: work grade for issues and PRs (ADR 0010, sections 5.2, 5.3, 5.5, D-F, D-G, Q10-5)."""

import dataclasses
import subprocess
import tempfile
import unittest
from pathlib import Path

from devloop import (config, dispatch_preflight, grade, ledger, markdown, policy, redact, review,
                     schema, supervision)
from devloop.dispatcher import Dispatcher, ensure_labels
from devloop.i18n import ENGLISH, ITALIAN
from devloop.ledger import Ledger
from devloop.workspace import Workspace, parse_numstat
from helpers.devloop_fakes import SHA1, FakeGH, FakeIdentities
from test_devloop import (BASE, CFG, IMPL, REV, SHA2, FakeRunner, FakeWS, finding, fixed,
                          implemented, incompatible, norm, pr, raw_review)
from test_devloop_ledger import LedgerGH, TreeWS
from test_devloop_preflight import PCFG, IssueGH, checked

SUPERVISOR_LOGIN = 'brushtyler-devloop-supervisor[bot]'
COORDINATOR_LOGIN = 'brushtyler-devloop-coordinator[bot]'


def _changes(*paths, links=None):
    return [{'path': p, 'links': list((links or {}).get(p, ()))} for p in paths]


def _numstat(*items):
    """Build [(path, added, removed)] from (path, added, removed) tuples."""
    return list(items)


def _preflight_comment(record, agent_key=REV):
    full = dict({'ready': True, 'gaps': [], 'split': '', 'hash': 'h', 'agent': agent_key,
                 'blocked': False, 'labeled': 0, 'trust_policy': 'none',
                 'trust_policy_reason': '', 'grade': 'normal', 'grade_reason': 'ordinary',
                 'security': False}, **record)
    return markdown.render_preflight(full, markdown.dispatcher_header())


class GradeGH(LedgerGH):
    """FakeGH with ledger ids, customizable labels/events/comments per issue or PR."""

    def __init__(self, head=SHA1, ci='pass'):
        super().__init__(head=head, ci=ci)
        self.events_by_number = {}
        self.issue_authors = {}
        self.issue_labeled = {}
        self.issue_labels = {}
        self.thread_by_number = {}

    def issue(self, number):
        base = super().issue(number)
        if number in self.issue_labels:
            base['labels'] = [{'name': n} for n in sorted(self.issue_labels[number])]
        elif number in self.labels:
            base['labels'] = [{'name': n} for n in sorted(self.labels[number])]
        return base

    def issue_history(self, number):
        hist = super().issue_history(number)
        if number in self.issue_authors:
            hist['author'] = self.issue_authors[number]
        if number in self.issue_labeled:
            hist['labeled'] = list(self.issue_labeled[number])
        return hist

    def issue_comments(self, number):
        extra = list(self.thread_by_number.get(number, ()))
        return extra + super().issue_comments(number)

    def pr_comments(self, number):
        extra = list(self.thread_by_number.get(number, ()))
        return extra + super().pr_comments(number)

    def labeled_events(self, number):
        return list(self.events_by_number.get(number, ()))


class SupervisorIdentities(FakeIdentities):
    LOGINS = {**FakeIdentities.LOGINS, 'supervisor': SUPERVISOR_LOGIN}


class PreflightGradeTests(unittest.TestCase):
    def test_preflight_schema_requires_grade_reason_and_security_and_fits_all_clis(self):
        s = schema.load_schema('preflight')
        self.assertEqual(incompatible(s, '$'), [])
        for field in ('grade', 'grade_reason', 'security'):
            self.assertIn(field, s['required'])
            self.assertIn(field, s['properties'])
        self.assertEqual(s['properties']['grade'], {'type': 'string',
                                                    'enum': ['small', 'normal', 'large']})
        self.assertEqual(s['properties']['security'], {'type': 'boolean'})
        for valid in ('small', 'normal', 'large'):
            schema.validate(checked(grade=valid, grade_reason='ok', security=True), s)
        for bad in (checked(grade='tiny'), checked(grade=''), checked(grade_reason=123),
                    checked(security='yes'),
                    {k: v for k, v in checked().items() if k != 'grade'},
                    {k: v for k, v in checked().items() if k != 'grade_reason'},
                    {k: v for k, v in checked().items() if k != 'security'}):
            with self.subTest(bad=bad), self.assertRaises(schema.SchemaError):
                schema.validate(bad, s)

    def test_legacy_preflight_output_gets_defaults(self):
        legacy = {'ready': True, 'gaps': [], 'split': '', 'trust_policy': 'none',
                  'trust_policy_reason': ''}
        filled = schema.with_defaults('preflight', legacy)
        validated = schema.validate(filled, schema.load_schema('preflight'))
        self.assertEqual(validated['grade'], 'normal')
        self.assertEqual(validated['grade_reason'], '')
        self.assertIs(validated['security'], False)

    def test_preflight_prompt_describes_grade_and_security(self):
        text = (Path(__file__).resolve().parent.parent / 'devloop/prompts/preflight.md'
                ).read_text(encoding='utf-8')
        self.assertIn('## Work grade and security', text)
        for phrase in ('`grade`', '`grade_reason`', '`security`', '`small`', '`normal`', '`large`'):
            self.assertIn(phrase, text)

    def test_normalize_render_and_validate_preflight_grade_and_security(self):
        raw = checked(ready=True, grade='small', grade_reason='  one file fix  ', security=True)
        outcome = dispatch_preflight.normalize_preflight(raw)
        self.assertEqual(outcome['grade'], 'small')
        self.assertEqual(outcome['grade_reason'], 'one file fix')
        self.assertIs(outcome['security'], True)

        record = dict(outcome, hash='h', agent=REV, blocked=False, labeled=0)
        body_it = markdown.render_preflight(record, markdown.dispatcher_header(),
                                            language='Italian')
        body_en = markdown.render_preflight(record, markdown.dispatcher_header(),
                                            language='English')
        self.assertIn('**Grado del lavoro:** `small` — one file fix', body_it)
        self.assertIn('**Implicazioni di sicurezza:**', body_it)
        self.assertIn('**Work grade:** `small` — one file fix', body_en)
        self.assertIn('**Security implications:**', body_en)
        parsed = markdown.read_marker(body_it, 'preflight')
        self.assertEqual((parsed['grade'], parsed['grade_reason'], parsed['security']),
                         ('small', 'one file fix', True))

        # Legacy preflight record without grade/grade_reason/security stays valid.
        legacy = {'ready': True, 'gaps': [], 'split': '', 'hash': 'h', 'agent': REV,
                  'blocked': False, 'labeled': 0}
        legacy_body = markdown.render_preflight(legacy, markdown.dispatcher_header())
        self.assertIsNotNone(markdown.read_marker(legacy_body, 'preflight'))
        # Invalid grade or non-bool security is rejected.
        for broken in (dict(record, grade='huge'), dict(record, security='yes'),
                       dict(record, grade_reason=5)):
            body = markdown.publishable('x', 'preflight', broken)
            self.assertIsNone(markdown.read_marker(body, 'preflight'))

    def test_preflight_block_reuse_preserves_grade_and_security(self):
        gh = IssueGH(labels=('agent:ready',))
        runner = FakeRunner(checked(ready=False, gaps=[{
            'kind': 'operator_decision', 'description': 'Choice?', 'code_refs': [],
            'proposed_default': '', 'repository_dependent': False, 'prerequisite': '',
            'blocked_by': 0}], grade='large', grade_reason='broad change', security=True))
        d = Dispatcher(PCFG, gh, FakeWS(), runner, log=lambda m: None)
        d._do_preflight(7)
        # Remove operator label and re-block: reused record keeps grade, grade_reason, security.
        gh.labels[7].discard('agent:needs-operator')
        d._do_preflight_block(7)
        reused = markdown.read_marker(gh.comments[-1][1], 'preflight')
        self.assertEqual((reused['grade'], reused['grade_reason'], reused['security']),
                         ('large', 'broad change', True))


class DiffThresholdTests(unittest.TestCase):
    def test_pr_diff_thresholds_and_boundaries(self):
        cases = [
            # (label, file_count, lines_per_file, extra_numstat, expected_grade)
            ('small_exact_upper_bound', 3, [(10, 5), (10, 5), (5, 5)], 'small'),  # 3 files, 40 lines
            ('small_zero_lines', 1, [(0, 0)], 'small'),
            ('normal_41_lines_1_file', 1, [(41, 0)], 'normal'),
            ('normal_4_files_4_lines', 4, [(1, 0)] * 4, 'normal'),
            ('normal_400_lines_15_files', 15, [(20, 6)] * 14 + [(36, 0)], 'normal'),  # 14*26+36 = 400
            ('large_401_lines_1_file', 1, [(401, 0)], 'large'),
            ('large_16_files_16_lines', 16, [(1, 0)] * 16, 'large'),
            ('binary_1_file_is_normal', 1, [(None, None)], 'normal'),
            ('binary_plus_15_files_is_large', 16, [(None, None)] + [(1, 0)] * 15, 'large'),
        ]
        for name, n_files, stats, expected in cases:
            with self.subTest(name=name):
                paths = [f'f{i}.py' for i in range(n_files)]
                numstat = [(paths[i], stats[i][0], stats[i][1]) for i in range(n_files)]
                decision = grade.pr_grade(changes=_changes(*paths), numstat=numstat, level=1)
                self.assertEqual(decision.grade, expected)
                self.assertEqual(decision.source, grade.SOURCE_DIFF)

    def test_unknown_numstat_is_conservative(self):
        small_files = grade.pr_grade(changes=_changes('a.py'), numstat=None, level=1)
        self.assertEqual(small_files.grade, 'normal')
        many_files = grade.pr_grade(changes=_changes(*(f'f{i}.py' for i in range(16))),
                                    numstat=None, level=1)
        self.assertEqual(many_files.grade, 'large')

    def test_parse_numstat_and_workspace_diff_numstat_real_git(self):
        self.assertEqual(parse_numstat('3\t2\ta.py\0-\t-\timg.png\0'),
                         [('a.py', 3, 2), ('img.png', None, None)])

        def git(*args, cwd):
            return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True,
                                  text=True).stdout.strip()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / 'remote.git'
            repo = root / 'repo'
            git('init', '--bare', '-b', 'main', str(remote), cwd=root)
            git('clone', str(remote), str(repo), cwd=root)
            git('config', 'user.name', 'Test', cwd=repo)
            git('config', 'user.email', 'test@example.com', cwd=repo)
            (repo / 'keep.py').write_text('a\nb\nc\n')
            (repo / 'gone.py').write_text('x\ny\n')
            git('add', '-A', cwd=repo)
            git('commit', '-q', '-m', 'init', cwd=repo)
            git('push', '-q', 'origin', 'main', cwd=repo)

            git('checkout', '-q', '-b', 'agent/issue-7', cwd=repo)
            (repo / 'keep.py').write_text('a\nB\nc\nd\n')  # +2 -1
            (repo / 'gone.py').unlink()  # -2
            (repo / 'bin.dat').write_bytes(b'\x00\x01\x02\x03')  # binary
            git('add', '-A', cwd=repo)
            git('commit', '-q', '-m', 'pr', cwd=repo)
            git('push', '-q', 'origin', 'agent/issue-7', cwd=repo)

            ws = Workspace(repo, '.state', 'main')
            base, head, changes = ws.review_diff('agent/issue-7')
            stats = dict((p, (a, r)) for p, a, r in ws.diff_numstat(base, head))
            self.assertEqual(stats, {'keep.py': (2, 1), 'gone.py': (0, 2), 'bin.dat': (None, None)})
            metrics = grade.diff_metrics(changes, ws.diff_numstat(base, head))
            self.assertEqual(metrics, {'files': 3, 'lines': 5, 'binary': 1, 'known': True})
            self.assertEqual(grade.diff_grade(metrics), 'normal')


class GradeLabelTests(unittest.TestCase):
    def test_label_grade_authorization_and_dg_rules(self):
        admitters_trusted = {'brushtyler', SUPERVISOR_LOGIN}
        admitters_untrusted_issue = {'brushtyler'}  # supervisor excluded on untrusted author's item

        # Trusted user counts.
        self.assertEqual(
            grade.label_grade(['grade:large'],
                              [{'label': 'grade:large', 'by': 'brushtyler', 'at': 't1'}],
                              admitters_trusted),
            ('large', 'grade:large', 'brushtyler', ()))

        # Supervisor counts on trusted/devloop item, ignored on untrusted author's item.
        ev_sup = [{'label': 'grade:small', 'by': SUPERVISOR_LOGIN, 'at': 't1'}]
        self.assertEqual(grade.label_grade(['grade:small'], ev_sup, admitters_trusted),
                         ('small', 'grade:small', SUPERVISOR_LOGIN, ()))
        self.assertEqual(grade.label_grade(['grade:small'], ev_sup, admitters_untrusted_issue),
                         (None, '', '', ()))

        # Untrusted user and retired coordinator are ignored.
        for who in ('stranger', COORDINATOR_LOGIN):
            ev = [{'label': 'grade:large', 'by': who, 'at': 't1'}]
            self.assertEqual(grade.label_grade(['grade:large'], ev, admitters_trusted),
                             (None, '', '', ()))

        # Removed label does not count even if previously added by trusted user.
        self.assertEqual(
            grade.label_grade([], [{'label': 'grade:large', 'by': 'brushtyler', 'at': 't1'}],
                              admitters_trusted),
            (None, '', '', ()))

        # Re-added by untrusted user supersedes earlier trusted event.
        events = [('grade:large', 'brushtyler', 't1'), ('grade:large', 'stranger', 't2')]
        self.assertEqual(grade.label_grade(['grade:large'], events, admitters_trusted),
                         (None, '', '', ()))

        # Incompatible admitted labels report conflict; unauthorized second label does not.
        both_valid = [{'label': 'grade:small', 'by': 'brushtyler', 'at': 't1'},
                      {'label': 'grade:large', 'by': SUPERVISOR_LOGIN, 'at': 't2'}]
        self.assertEqual(
            grade.label_grade(['grade:small', 'grade:large'], both_valid, admitters_trusted),
            (None, '', '', ('grade:large', 'grade:small')))
        one_untrusted = [{'label': 'grade:small', 'by': 'brushtyler', 'at': 't1'},
                         {'label': 'grade:large', 'by': 'stranger', 'at': 't2'}]
        self.assertEqual(
            grade.label_grade(['grade:small', 'grade:large'], one_untrusted, admitters_trusted),
            ('small', 'grade:small', 'brushtyler', ()))

    def test_label_overrides_preflight_on_issue_and_diff_on_pr(self):
        # Issue: label overrides preflight.
        dec = grade.issue_grade(
            preflight={'grade': 'small', 'grade_reason': 'tiny', 'security': False,
                       'trust_policy': 'none'},
            labels=['grade:large'],
            labeled_events=[('grade:large', 'brushtyler', 't1')],
            admitters={'brushtyler'})
        self.assertEqual((dec.grade, dec.source), ('large', 'label'))

        # PR: label overrides diff (both raising and lowering when no prior grade or §5.3 holds).
        raised = grade.pr_grade(
            changes=_changes('x.py'), numstat=_numstat(('x.py', 2, 0)), level=1,
            labels=['grade:large'],
            labeled_events=[{'label': 'grade:large', 'by': 'brushtyler', 'at': 't1'}],
            admitters={'brushtyler'})
        self.assertEqual((raised.grade, raised.source), ('large', 'label'))

        lowered = grade.pr_grade(
            changes=_changes('big.py'), numstat=_numstat(('big.py', 500, 0)), level=1,
            labels=['grade:small'],
            labeled_events=[{'label': 'grade:small', 'by': 'brushtyler', 'at': 't1'}],
            admitters={'brushtyler'})
        self.assertEqual((lowered.grade, lowered.source), ('small', 'label'))

    def test_incompatible_grade_labels_escalate_configuration_on_issue_and_pr(self):
        # On an issue at takeover.
        gh = GradeGH()
        gh.labels[7] = {'agent:ready', 'grade:small', 'grade:large'}
        gh.issue_authors[7] = 'brushtyler'
        gh.issue_labeled[7] = [
            ('agent:ready', 'brushtyler', '2026-12-01T10:00:00Z'),
            ('grade:small', 'brushtyler', '2026-12-01T10:01:00Z'),
            ('grade:large', 'brushtyler', '2026-12-01T10:02:00Z'),
        ]
        runner = FakeRunner(implemented())
        d = Dispatcher(CFG, gh, FakeWS(), runner, log=lambda m: None)
        d._do_implement(7)
        self.assertEqual(runner.calls, [])
        self.assertIn('agent:needs-operator', gh.labels[7])
        self.assertNotIn('agent:ready', gh.labels[7])
        notice = markdown.read_marker(gh.comments[-1][1], 'notice')
        self.assertEqual(notice['class'], 'configuration')
        self.assertIn('`grade:large`, `grade:small`', gh.comments[-1][1])

        # On a PR in review, fix, requested fix, sync, ci_failed.
        for step, call in (
            ('review', lambda disp, target: disp._do_review(target)),
            ('ci_failed', lambda disp, target: disp._do_ci_failed(target)),
            ('fix', lambda disp, target: disp._do_fix(target)),
            ('requested_fix', lambda disp, target: disp._do_requested_fix(target)),
            ('sync', lambda disp, target: disp._do_sync(target)),
        ):
            with self.subTest(step=step):
                pgh = GradeGH()
                pgh.labels[100] = {'agent:review', 'agent:changes', 'grade:normal', 'grade:large'}
                pgh.events_by_number[100] = [
                    {'label': 'grade:normal', 'by': 'brushtyler', 'at': 't1'},
                    {'label': 'grade:large', 'by': 'brushtyler', 'at': 't2'},
                ]
                pr_runner = FakeRunner(raw_review(), fixed())
                disp = Dispatcher(CFG, pgh, FakeWS(), pr_runner, log=lambda m: None)
                rev_rec = norm(raw_review('request_changes', [finding()]))
                target = pr(labels=set(pgh.labels[100]), reviews=[rev_rec])
                if step == 'requested_fix':
                    target = dataclasses.replace(
                        target, fix_requests=[{'comment': 1, 'by': 'brushtyler', 'request': 'x'}])
                call(disp, target)
                self.assertEqual(pr_runner.calls, [])
                self.assertIn('agent:needs-operator', pgh.labels[100])
                notice = markdown.read_marker(pgh.comments[-1][1], 'notice')
                self.assertEqual(notice['class'], 'configuration')

    def test_supervisor_grade_label_on_pr_follows_dg_author_rule(self):
        sup_app = config.AppConfig(app_id=9, slug='brushtyler-devloop-supervisor')
        sup_cfg = dataclasses.replace(
            CFG, supervisor='claude',
            supervisor_actor=config.SupervisorActor(name='claude-supervisor', kind='claude',
                                                    provider='anthropic', model='claude-opus'),
            apps={**CFG.apps, 'supervisor': sup_app})
        for pr_author, expected_grade, expected_source in (
            ('brushtyler', 'large', 'label'),
            (FakeIdentities.LOGINS['claude'], 'large', 'label'),
            ('stranger', 'small', 'diff'),  # untrusted author: supervisor label ignored
        ):
            with self.subTest(pr_author=pr_author):
                gh = GradeGH()
                gh.labels[100] = {'agent:review', 'grade:large'}
                gh.events_by_number[100] = [
                    {'label': 'grade:large', 'by': SUPERVISOR_LOGIN, 'at': 't1'},
                ]
                d = Dispatcher(sup_cfg, gh, FakeWS(), FakeRunner(raw_review()),
                               log=lambda m: None, identities=SupervisorIdentities(gh))
                target = dataclasses.replace(pr(labels=set(gh.labels[100])), author=pr_author)
                rec = d._receipt(target)
                g = grade.receipt_grade(rec)
                self.assertEqual((g['grade'], g['source']), (expected_grade, expected_source))

    def test_ensure_labels_creates_the_three_grade_labels_idempotently(self):
        for lang in ('Italian', 'English'):
            with self.subTest(language=lang):
                gh = FakeGH()
                ensure_labels(gh, CFG.labels, CFG.review_policy, lang)
                for name, color in grade.GRADE_LABEL_COLORS.items():
                    self.assertIn(name, gh.label_styles)
                    got_color, desc = gh.label_styles[name]
                    self.assertEqual(got_color, color)
                    self.assertTrue(desc)
                    self.assertLessEqual(len(desc), 100, name)
                # Running setup again is idempotent.
                before = dict(gh.label_styles)
                ensure_labels(gh, CFG.labels, CFG.review_policy, lang)
                self.assertEqual(gh.label_styles, before)


class Section53ExceptionTests(unittest.TestCase):
    def _small_pr_with_label(self, **kwargs):
        return grade.pr_grade(
            changes=kwargs.pop('changes', _changes('x.py')),
            numstat=kwargs.pop('numstat', _numstat(('x.py', 2, 0))),
            level=kwargs.pop('level', 1),
            merge_policy=kwargs.pop('merge_policy', CFG.merge),
            extra_trust_paths=kwargs.pop('extra_trust_paths', ()),
            reviews=kwargs.pop('reviews', ()),
            preflight=kwargs.pop('preflight', None),
            labels=['grade:small'],
            labeled_events=[{'label': 'grade:small', 'by': 'brushtyler', 'at': 't1'}],
            admitters={'brushtyler'},
            **kwargs)

    def test_review_level_2_forces_minimum_normal_even_over_small_label(self):
        dec = self._small_pr_with_label(level=2)
        self.assertEqual(dec.grade, 'normal')
        self.assertIn(grade.EXC_REVIEW_LEVEL, dec.exceptions)

    def test_security_finding_in_any_round_forces_minimum_normal(self):
        # Blocking security finding in round 1.
        r1 = norm(raw_review('request_changes', [finding(security=True)]), round_no=1)
        dec = self._small_pr_with_label(reviews=[r1])
        self.assertEqual(dec.grade, 'normal')
        self.assertIn(grade.EXC_SECURITY, dec.exceptions)
        # Non-blocking security finding in round 1 also counts, even after round 2 approves.
        r1_nb = dict(norm(raw_review('approve'), round_no=1),
                     non_blocking_findings=[finding(security=True)])
        r2 = norm(raw_review('approve'), round_no=2)
        dec2 = self._small_pr_with_label(reviews=[r1_nb, r2])
        self.assertEqual(dec2.grade, 'normal')
        self.assertIn(grade.EXC_SECURITY, dec2.exceptions)

    def test_preflight_security_forces_minimum_normal_on_issue_and_pr(self):
        pf = {'grade': 'small', 'grade_reason': 'tiny', 'security': True, 'trust_policy': 'none'}
        issue_dec = grade.issue_grade(
            preflight=pf, labels=['grade:small'],
            labeled_events=[('grade:small', 'brushtyler', 't1')], admitters={'brushtyler'})
        self.assertEqual(issue_dec.grade, 'normal')
        self.assertIn(grade.EXC_SECURITY, issue_dec.exceptions)

        pr_dec = self._small_pr_with_label(preflight=pf)
        self.assertEqual(pr_dec.grade, 'normal')
        self.assertIn(grade.EXC_SECURITY, pr_dec.exceptions)

    def test_operator_only_instruction_and_cli_config_paths_force_minimum_normal(self):
        for path in ('docs/adr/0010.md', 'AGENTS.md', 'sub/CLAUDE.md', 'dir/GEMINI.md',
                     'AGENTS.override.md', '.claude/settings.json', '.mcp.json'):
            with self.subTest(path=path):
                dec = self._small_pr_with_label(changes=_changes(path),
                                                numstat=_numstat((path, 1, 0)))
                self.assertEqual(dec.grade, 'normal')
                self.assertIn(grade.EXC_OPERATOR_ONLY, dec.exceptions)
        # Symlink pointing to operator-only path or outside repo.
        for target in ('docs/adr/0010.md', '../outside'):
            with self.subTest(symlink=target):
                dec = self._small_pr_with_label(
                    changes=_changes('link', links={'link': [target]}),
                    numstat=_numstat(('link', 1, 0)))
                self.assertEqual(dec.grade, 'normal')
                self.assertIn(grade.EXC_OPERATOR_ONLY, dec.exceptions)

    def test_trust_policy_paths_preflight_and_reviewer_force_minimum_normal(self):
        # Trust-rule paths, delegation paths, and extra merge_trust_paths.
        for path, extra in (
            ('devloop/prompts/preflight.md', ()),
            ('devloop/policy.py', ()),
            ('devloop/supervision.py', ()),
            ('devloop/config.py', ()),
            ('devloop/dispatch_merge.py', ()),
            ('custom/trust.py', ('custom/trust.py',)),
        ):
            with self.subTest(path=path):
                dec = self._small_pr_with_label(changes=_changes(path),
                                                numstat=_numstat((path, 1, 0)),
                                                extra_trust_paths=extra)
                self.assertEqual(dec.grade, 'normal')
                self.assertIn(grade.EXC_TRUST_POLICY, dec.exceptions)

        # Preflight trust_policy != none (on issue and on PR).
        for tp in ('covered', 'uncovered'):
            pf = {'grade': 'small', 'grade_reason': 'x', 'security': False, 'trust_policy': tp}
            self.assertEqual(grade.issue_grade(preflight=pf).grade, 'normal')
            dec = self._small_pr_with_label(preflight=pf)
            self.assertEqual(dec.grade, 'normal')
            self.assertIn(grade.EXC_TRUST_POLICY, dec.exceptions)

        # Reviewer declared trust_policy touched in any round.
        tp_rev = norm(raw_review('needs_operator', human='touches trust', reason='trust_policy'),
                      round_no=1)
        dec = self._small_pr_with_label(reviews=[tp_rev])
        self.assertEqual(dec.grade, 'normal')
        self.assertIn(grade.EXC_TRUST_POLICY, dec.exceptions)

    def test_exceptions_never_lower_large(self):
        dec = grade.pr_grade(changes=_changes('devloop/policy.py'),
                             numstat=_numstat(('devloop/policy.py', 500, 0)),
                             level=2, merge_policy=CFG.merge)
        self.assertEqual(dec.grade, 'large')
        self.assertIn(grade.EXC_REVIEW_LEVEL, dec.exceptions)
        self.assertIn(grade.EXC_TRUST_POLICY, dec.exceptions)


class PersistenceAndMonotonicityTests(unittest.TestCase):
    def test_pr_grade_rises_between_heads_and_stays_when_diff_shrinks_across_restart(self):
        gh = GradeGH()
        ws = FakeWS(head=SHA1)
        ws.diff = [{'path': 'x.py', 'links': [], 'added': 5, 'deleted': 0}]
        # Round 1 on head 1: small diff -> grade small.
        d1 = Dispatcher(CFG, gh, ws, FakeRunner(raw_review('request_changes', [finding()])),
                        log=lambda m: None)
        gh.labels[100] = {'agent:review'}
        d1._do_review(pr(head=SHA1, labels={'agent:review'}))
        r1 = markdown.read_marker(gh.comments[-1][1], 'review')
        self.assertEqual(grade.receipt_grade(r1['receipt'])['grade'], 'small')

        # Head 2 grows to > 400 lines -> grade rises to large.
        ws._head = SHA2
        ws.diff = [{'path': 'x.py', 'links': [], 'added': 450, 'deleted': 0}]
        d2 = Dispatcher(CFG, gh, ws, FakeRunner(raw_review('request_changes', [finding()])),
                        log=lambda m: None)
        d2._do_review(pr(head=SHA2, labels={'agent:review'}, reviews=[r1]))
        r2 = markdown.read_marker(gh.comments[-1][1], 'review')
        self.assertEqual(grade.receipt_grade(r2['receipt'])['grade'], 'large')

        # Dispatcher restarts on head 3 whose diff shrinks to 2 lines: grade stays large!
        sha3 = 'c' * 40
        ws._head = sha3
        ws.diff = [{'path': 'x.py', 'links': [], 'added': 2, 'deleted': 0}]
        d3 = Dispatcher(CFG, gh, ws, FakeRunner(raw_review('approve')), log=lambda m: None)
        d3._do_review(pr(head=sha3, labels={'agent:review'}, reviews=[r1, r2]))
        r3 = markdown.read_marker(gh.comments[-2][1], 'review')
        g3 = grade.receipt_grade(r3['receipt'])
        self.assertEqual(g3['grade'], 'large')
        self.assertIn({'kind': 'previous', 'grade': 'large'}, g3['reasons'])

        # Even adding grade:small label cannot lower the acquired grade 'large'.
        gh.labels[100] = {'agent:review', 'grade:small'}
        gh.events_by_number[100] = [{'label': 'grade:small', 'by': 'brushtyler', 'at': 't1'}]
        rec4 = d3._receipt(pr(head=sha3, labels=set(gh.labels[100]), reviews=[r1, r2, r3]))
        g4 = grade.receipt_grade(rec4)
        self.assertEqual(g4['grade'], 'large')
        self.assertIn({'kind': 'previous', 'grade': 'large'}, g4['reasons'])

    def test_pr_grade_acquired_in_fix_and_sync_persists_when_diff_shrinks_across_restart(self):
        sha3 = 'c' * 40
        # 1. Requested fix on a large head (both without and with ledger): after diff shrinks and
        #    dispatcher restarts, _read_thread + _receipt keeps 'large'.
        for with_ledger in (False, True):
            with self.subTest(case='requested_fix', with_ledger=with_ledger):
                gh = GradeGH()
                ws = TreeWS(head=SHA1)
                ws.diff = [{'path': 'x.py', 'links': [], 'added': 2, 'deleted': 0}]
                led = Ledger(gh, language='English') if with_ledger else None
                d1 = Dispatcher(CFG, gh, ws, FakeRunner(raw_review('approve')),
                                ledger=led, log=lambda m: None)
                gh.labels[100] = {'agent:review'}
                d1._do_review(pr(head=SHA1, labels={'agent:review'}))
                r1 = next(m for _, b in gh.comments
                          if (m := markdown.read_marker(b, 'review')))
                self.assertEqual(grade.receipt_grade(r1['receipt'])['grade'], 'small')

                # Head 2 grows to 450 lines and runs _do_requested_fix.
                ws._head = SHA2
                ws.diff = [{'path': 'x.py', 'links': [], 'added': 450, 'deleted': 0}]
                d2 = Dispatcher(CFG, gh, ws, FakeRunner(fixed()), ledger=led, log=lambda m: None)
                p2 = pr(head=SHA2, labels={'agent:review'})
                d2._read_thread(p2, gh.pr_comments(100))
                p2.fix_requests = [{'comment': 500, 'by': 'brushtyler', 'request': 'simplify'}]
                d2._do_requested_fix(p2)
                fix_rec = next(m for _, b in reversed(gh.comments)
                               if (m := markdown.read_marker(b, 'fix')))
                self.assertEqual(fix_rec['grade']['grade'], 'large')

                # Head 3 shrinks back to 2 lines; new Dispatcher without ledger recovers 'large'.
                ws._head = sha3
                ws.diff = [{'path': 'x.py', 'links': [], 'added': 2, 'deleted': 0}]
                d3 = Dispatcher(CFG, gh, ws, FakeRunner(), log=lambda m: None)
                p3 = pr(head=sha3, labels={'agent:review'})
                d3._read_thread(p3, gh.pr_comments(100))
                g3 = grade.receipt_grade(d3._receipt(p3))
                self.assertEqual(g3['grade'], 'large')
                self.assertIn({'kind': 'previous', 'grade': 'large'}, g3['reasons'])

        # 2. Round fix (_do_fix) without ledger persists 'large' across shrink and restart.
        with self.subTest(case='round_fix'):
            gh = GradeGH()
            ws = TreeWS(head=SHA1)
            ws.diff = [{'path': 'x.py', 'links': [], 'added': 2, 'deleted': 0}]
            d1 = Dispatcher(CFG, gh, ws, FakeRunner(raw_review('request_changes', [finding()])),
                            log=lambda m: None)
            gh.labels[100] = {'agent:review'}
            d1._do_review(pr(head=SHA1, labels={'agent:review'}))

            ws.diff = [{'path': 'x.py', 'links': [], 'added': 450, 'deleted': 0}]
            d2 = Dispatcher(CFG, gh, ws, FakeRunner(fixed()), log=lambda m: None)
            gh.labels[100] = {'agent:changes'}
            p_fix = pr(head=SHA1, labels={'agent:changes'})
            d2._read_thread(p_fix, gh.pr_comments(100))
            d2._do_fix(p_fix)

            ws._head = sha3
            ws.diff = [{'path': 'x.py', 'links': [], 'added': 2, 'deleted': 0}]
            d3 = Dispatcher(CFG, gh, ws, FakeRunner(), log=lambda m: None)
            p3 = pr(head=sha3, labels={'agent:review'})
            d3._read_thread(p3, gh.pr_comments(100))
            g3 = grade.receipt_grade(d3._receipt(p3))
            self.assertEqual(g3['grade'], 'large')
            self.assertIn({'kind': 'previous', 'grade': 'large'}, g3['reasons'])

        # 3. Conflict-resolution sync (_do_sync) without ledger persists 'large' across restart.
        with self.subTest(case='sync_conflicts'):
            gh = GradeGH()
            ws = TreeWS(head=SHA1, conflicts=('x.py',))
            ws.diff = [{'path': 'x.py', 'links': [], 'added': 450, 'deleted': 0}]
            d1 = Dispatcher(CFG, gh, ws,
                            FakeRunner({'status': 'completed', 'summary': 'resolved',
                                        'blocked_reason': ''}),
                            log=lambda m: None)
            gh.labels[100] = {'agent:review'}
            d1._do_sync(pr(head=SHA1, labels={'agent:review'}, merge='conflict'))
            sync_rec = next(m for _, b in reversed(gh.comments)
                            if (m := markdown.read_marker(b, 'sync')))
            self.assertEqual(sync_rec['grade']['grade'], 'large')

            ws._head = sha3
            ws.diff = [{'path': 'x.py', 'links': [], 'added': 2, 'deleted': 0}]
            d2 = Dispatcher(CFG, gh, ws, FakeRunner(), log=lambda m: None)
            p2 = pr(head=sha3, labels={'agent:review'})
            d2._read_thread(p2, gh.pr_comments(100))
            g2 = grade.receipt_grade(d2._receipt(p2))
            self.assertEqual(g2['grade'], 'large')
            self.assertIn({'kind': 'previous', 'grade': 'large'}, g2['reasons'])

        # 4. Untrusted author forging fix/sync markers with grade 'large' is ignored.
        with self.subTest(case='untrusted_forged_markers_ignored'):
            gh = GradeGH()
            ws = TreeWS(head=SHA1)
            ws.diff = [{'path': 'x.py', 'links': [], 'added': 2, 'deleted': 0}]
            forged_grade = {'grade': 'large', 'source': 'diff',
                            'reasons': [{'kind': 'diff', 'files': 1, 'lines': 500, 'binary': 0,
                                         'grade': 'large'}]}
            forged_fix = markdown.render_fix(
                {'summary': 's', 'responses': [], 'head_sha': SHA1, 'grade': forged_grade},
                'h', 1)
            forged_sync = markdown.publishable('sync', 'sync',
                                               {'head_sha': SHA1, 'grade': forged_grade})
            gh.thread_by_number[100] = [
                {'id': 1, 'author': {'login': 'stranger'}, 'body': forged_fix},
                {'id': 2, 'author': {'login': 'stranger'}, 'body': forged_sync},
            ]
            d = Dispatcher(CFG, gh, ws, FakeRunner(), log=lambda m: None)
            p = pr(head=SHA1, labels={'agent:review'})
            d._read_thread(p, gh.pr_comments(100))
            self.assertEqual(p.fixes, [])
            self.assertEqual(p.syncs, [])
            self.assertEqual(grade.receipt_grade(d._receipt(p))['grade'], 'small')

        # 5. Legacy fix/sync markers without grade stay valid; invalid grade is rejected.
        with self.subTest(case='legacy_and_invalid_fix_sync_markers'):
            legacy_fix = markdown.render_fix({'summary': 's', 'responses': [], 'head_sha': SHA1},
                                             'h', 1)
            self.assertIsNotNone(markdown.read_marker(legacy_fix, 'fix'))
            legacy_sync = markdown.publishable('s', 'sync', {'head_sha': SHA1})
            self.assertIsNotNone(markdown.read_marker(legacy_sync, 'sync'))
            bad_fix = markdown.publishable('s', 'fix', {'round': 1, 'head_sha': SHA1,
                                                        'responses': [], 'grade': 'large'})
            self.assertIsNone(markdown.read_marker(bad_fix, 'fix'))
            bad_sync = markdown.publishable('s', 'sync', {'head_sha': SHA1,
                                                          'grade': {'grade': 'huge',
                                                                    'source': 'diff',
                                                                    'reasons': []}})
            self.assertIsNone(markdown.read_marker(bad_sync, 'sync'))

    def test_issue_default_normal_does_not_prevent_small_pr_on_first_head(self):
        gh = GradeGH()
        ws = FakeWS(head=SHA1)
        ws.diff = [{'path': 'x.py', 'links': [], 'added': 3, 'deleted': 0}]
        d = Dispatcher(CFG, gh, ws, FakeRunner(raw_review('approve')), log=lambda m: None)
        gh.labels[100] = {'agent:review'}
        target = pr(head=SHA1, labels={'agent:review'})
        target.meta = dict(target.meta, grade={'grade': 'normal', 'source': 'default',
                                               'reasons': [{'kind': 'default', 'grade': 'normal'}]})
        d._do_review(target)
        rev = markdown.read_marker(gh.comments[-2][1], 'review')
        self.assertEqual(grade.receipt_grade(rev['receipt'])['grade'], 'small')

    def test_legacy_receipt_without_grade_is_backward_compatible(self):
        legacy = {'pr': 100, 'base': BASE, 'head': SHA1, 'policy': 'p' * 64, 'level': 1,
                  'reasons': [{'kind': 'default', 'level': 1}], 'reviewers': [REV],
                  'profiles': []}
        self.assertTrue(policy.valid_receipt(legacy))
        self.assertIsNone(grade.receipt_grade(legacy))
        self.assertIsNone(grade.recorded_grade([{'receipt': legacy}]))


class RecordingSection55Tests(unittest.TestCase):
    def test_implement_records_grade_in_request_turn_and_pr_marker_without_changing_model(self):
        gh = GradeGH()
        gh.labels[7] = {'agent:ready'}
        gh.issue_authors[7] = 'brushtyler'
        gh.issue_labeled[7] = [('agent:ready', 'brushtyler', '2026-12-01T10:00:00Z')]
        # Run preflight first with grade=small.
        pf_runner = FakeRunner(checked(ready=True, grade='small', grade_reason='one-line doc fix',
                                       security=False))
        d_pf = Dispatcher(PCFG, gh, FakeWS(), pf_runner, log=lambda m: None)
        d_pf._do_preflight(7)
        # Now run implement with ledger enabled.
        impl_runner = FakeRunner(implemented())
        led = Ledger(gh, language='Italian')
        d = Dispatcher(PCFG, gh, TreeWS(), impl_runner, ledger=led, log=lambda m: None)
        d._do_implement(7)

        # Without a scale the model and effort remain the configured implementer's (Q10-6).
        self.assertEqual(impl_runner.calls[0][0], IMPL)
        # Request snapshot and implement turn record grade, source and reasons.
        collected = ledger.collect(gh.issue_comments(7), signed=lambda login: True)
        self.assertEqual(collected['request']['grade']['grade'], 'small')
        self.assertEqual(collected['request']['grade']['source'], 'preflight')
        impl_turns = [t for t in collected['turns'] if t['kind'] == 'implement']
        self.assertEqual(len(impl_turns), 1)
        self.assertEqual(impl_turns[0]['grade']['grade'], 'small')
        self.assertEqual(impl_turns[0]['grade']['source'], 'preflight')
        # Readable ledger output includes the grade line in Italian.
        self.assertTrue(any('**Grado del lavoro:** `small` (fonte `preflight`' in body
                            for n, body in gh.comments if n == 7))
        # PR marker carries the implementer's grade.
        (created,) = gh.created
        meta = markdown.read_marker(created['body'], 'pr')
        self.assertEqual(meta['grade']['grade'], 'small')
        self.assertEqual(meta['grade']['source'], 'preflight')

    def test_review_fix_and_sync_turns_and_receipt_record_grade(self):
        gh = GradeGH()
        ws = TreeWS(head=SHA1)
        ws.diff = [{'path': 'x.py', 'links': [], 'added': 120, 'deleted': 10}]  # normal
        en_cfg = dataclasses.replace(CFG, language='English')
        led = Ledger(gh, language='English')
        # Add issue preflight with security=True to verify PR reads it from issue comments.
        gh.thread_by_number[7] = [{'author': {'login': 'brushtyler'},
                                   'body': _preflight_comment({'grade': 'small', 'security': True}),
                                   'created_at': '2026-12-01T09:00:00Z'}]
        d = Dispatcher(en_cfg, gh, ws, FakeRunner(raw_review('request_changes', [finding()])),
                       ledger=led, log=lambda m: None)
        gh.labels[100] = {'agent:review'}
        d._do_review(pr(head=SHA1, labels={'agent:review'}))

        # Receipt has grade reason (non-binding) and describes it in both EN and IT.
        rev_record = next(markdown.read_marker(b, 'review') for n, b in gh.comments
                          if n == 100 and markdown.read_marker(b, 'review'))
        rec = rev_record['receipt']
        rec_grade = grade.receipt_grade(rec)
        self.assertEqual((rec_grade['grade'], rec_grade['source']), ('normal', 'diff'))
        self.assertIn('Work grade: **normal**', policy.describe(rec, 'English'))
        self.assertIn('Grado del lavoro: **normal**', policy.describe(rec, 'Italian'))
        # Receipt binding comparison ignores grade changes in reasons.
        other = dict(rec, reasons=[{'kind': 'default', 'level': 1}])
        self.assertEqual(policy.differences(rec, other), [])

        # Fix turn records PR grade.
        d_fix = Dispatcher(en_cfg, gh, ws, FakeRunner(fixed()), ledger=led, log=lambda m: None)
        gh.labels[100] = {'agent:changes'}
        d_fix._do_fix(pr(head=SHA1, labels={'agent:changes'}, reviews=[rev_record]))

        # Sync turn (with conflicts) records PR grade.
        ws_sync = TreeWS(head=SHA1, conflicts=('x.py',))
        ws_sync.diff = [{'path': 'x.py', 'links': [], 'added': 120, 'deleted': 10}]
        d_sync = Dispatcher(en_cfg, gh, ws_sync,
                            FakeRunner({'status': 'completed', 'summary': 'resolved',
                                        'blocked_reason': ''}),
                            ledger=led, log=lambda m: None)
        d_sync._do_sync(pr(head=SHA1, labels={'agent:review'}, merge='conflict',
                           reviews=[rev_record]))

        collected = ledger.collect(gh.pr_comments(100), signed=lambda login: True)
        by_kind = {t['kind']: t for t in collected['turns']}
        for kind in ('review', 'fix', 'sync'):
            self.assertIn(kind, by_kind)
            self.assertEqual(by_kind[kind]['grade']['grade'], 'normal')
            self.assertEqual(by_kind[kind]['grade']['source'], 'diff')
            # Preflight security exception recorded in reasons.
            self.assertTrue(any(r.get('kind') == 'exception' and r.get('rule') == 'security'
                                for r in by_kind[kind]['grade']['reasons']))
        self.assertTrue(any('**Work grade:** `normal` (source `diff`' in c['body']
                            for c in gh.pr_comments(100)))

    def test_grade_catalog_has_identical_keys_in_english_and_italian(self):
        self.assertEqual(set(grade.TEXTS.tables[ITALIAN]), set(grade.TEXTS.tables[ENGLISH]))

    def test_grade_reason_is_redacted_in_preflight_ledger_and_pr_markers(self):
        r = redact.Redactor(paths=[('DEVLOOP_HOME', '/srv/u-dl')])
        pf = {'ready': True, 'gaps': [], 'split': '', 'hash': 'h', 'agent': REV,
              'blocked': False, 'labeled': 0, 'grade': 'small',
              'grade_reason': 'touches /srv/u-dl/x', 'security': False}
        pf_body = r.redact(markdown.publishable('x', 'preflight', pf))
        self.assertEqual(markdown.read_marker(pf_body, 'preflight')['grade_reason'],
                         'touches $DEVLOOP_HOME/x')

        g = {'grade': 'small', 'source': 'preflight',
             'reasons': [{'kind': 'preflight', 'grade': 'small', 'reason': 'touches /srv/u-dl/x'}]}
        pr_meta = {'issue': 7, 'branch': 'agent/issue-7', 'base': BASE, 'implementer': IMPL,
                   'reviewer': REV, 'grade': g}
        pr_body = r.redact(markdown.publishable('x', 'pr', pr_meta))
        self.assertEqual(markdown.read_marker(pr_body, 'pr')['grade']['reasons'][0]['reason'],
                         'touches $DEVLOOP_HOME/x')

        turn = {'type': 'turn', 'state': 'closed', 'kind': 'implement', 'agent': IMPL,
                'identity': IMPL, 'started_at': 't', 'ended_at': 't', 'outcome': 'success',
                'telemetry': {}, 'grade': g}
        led_body = r.redact(ledger.render(turn))
        self.assertEqual(markdown.read_marker(led_body, 'ledger')['grade']['reasons'][0]['reason'],
                         'touches $DEVLOOP_HOME/x')

        fix_body = r.redact(markdown.render_fix(
            {'summary': 's', 'responses': [], 'head_sha': SHA1, 'grade': g}, 'h', 1))
        self.assertEqual(markdown.read_marker(fix_body, 'fix')['grade']['reasons'][0]['reason'],
                         'touches $DEVLOOP_HOME/x')

        sync_body = r.redact(markdown.publishable('s', 'sync', {'head_sha': SHA1, 'grade': g}))
        self.assertEqual(markdown.read_marker(sync_body, 'sync')['grade']['reasons'][0]['reason'],
                         'touches $DEVLOOP_HOME/x')


if __name__ == '__main__':
    unittest.main()
