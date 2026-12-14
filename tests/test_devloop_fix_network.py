"""devloop: the turns of implement and fix have no network (#880).

The prompts of implement and fix say that the turn cannot reach GitHub, and where it finds the
data of GitHub it needs. A ``/devloop fix`` request may cite a GitHub Actions run or job of the
same repository: the dispatcher attaches to the request, in the prompt, the error lines of its
failed jobs, with the limit of the ``ci`` finding (``CI.failed_log``); a run or a job of another
repository is ignored, with a warning in the run.log and in the prompt. A fix may give a new
title for the pull request (``title``): the dispatcher applies it, with the identity of the
comment of the fix, and notes it in that comment; the description stays as #825 has it.
"""

import json
import subprocess
import unittest
from types import SimpleNamespace

from devloop import markdown
from devloop.apps import PR_COMMENT
from devloop.context import (MAX_CITED_LOGS, PROMPT_DIR, cited_runs, format_cited_logs,
                             format_fix_requests)
from devloop.dispatch_actions import MAX_PR_TITLE, new_pr_title
from devloop.github import GitHub, GitHubError, GitHubUncertain
from devloop.redact import TEXT_FIELDS, WRITES
from devloop.schema import DEFAULTS, load_schema, validate, with_defaults
from helpers.devloop_fakes import ActingAs
from test_devloop import CFG, FakeRunner, fixed
from test_devloop_fix_command import AgentIdentities, Case, records

REPO = CFG.repo
JOB_URL = f'https://github.com/{REPO}/actions/runs/111/job/222'
RUN_URL = f'https://github.com/{REPO}/actions/runs/333'
FOREIGN_URL = 'https://github.com/someone/else/actions/runs/444/job/555'
ERROR_LINES = 'test\tRun tests\tFAIL: test_x (tests.test_y.Case)\ntest\tRun tests\tAssertionError'
NEW_TITLE = 'fix: the title the fix gives'


def flat(text):
    return ' '.join(text.split())


def prompt(name):
    return flat((PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8'))


def request(text):
    return {'comment': 1, 'by': 'brushtyler', 'request': text}


class PromptTests(unittest.TestCase):
    def test_the_fix_prompt_says_the_turn_has_no_network(self):
        text = prompt('fix')
        self.assertIn('Your turn has no network: `gh`, `curl` and any other access to GitHub or '
                      'to the internet are refused.', text)
        # Where it finds the data of GitHub it needs, and what to do without a log.
        self.assertIn('the requests with the logs of the runs or jobs of this repository they '
                      'cite', text)
        self.assertIn('ask in the reason for a new `/devloop fix` request that cites its run or '
                      'job', text)

    def test_the_implement_prompt_says_the_turn_has_no_network(self):
        text = prompt('implement')
        self.assertIn('Your turn has no network: `gh`, `curl` and any other access to GitHub or '
                      'to the internet are refused.', text)
        self.assertIn('The data of GitHub you need is in this prompt', text)

    def test_the_fix_gives_a_title_and_sees_the_current_one(self):
        text = prompt('fix')
        field = text[text.index('- `title`:'):text.index('- `blocked_reason`:')]
        self.assertIn('empty, unless your changes make the current title wrong or a finding or '
                      'a request asks to change it', field)
        self.assertIn('devloop applies it', field)
        self.assertIn('The current title is: $pr_title', field)


class CitedRunsTests(unittest.TestCase):
    def test_runs_and_jobs_of_the_repository_are_found_once_each(self):
        cited, foreign = cited_runs([request(f'See {JOB_URL} and {RUN_URL}.'),
                                     request(f'Again {JOB_URL}')], REPO)
        self.assertEqual(cited, [(111, 222), (333, None)])
        self.assertEqual(foreign, [])

    def test_the_repository_is_compared_without_case(self):
        cited, _ = cited_runs([request(JOB_URL.replace(REPO, REPO.upper()))], REPO)
        self.assertEqual(cited, [(111, 222)])

    def test_a_run_of_another_repository_is_foreign(self):
        cited, foreign = cited_runs([request(f'{FOREIGN_URL} {FOREIGN_URL}')], REPO)
        self.assertEqual((cited, foreign), ([], [FOREIGN_URL]))

    def test_no_link_no_section(self):
        self.assertEqual(cited_runs([request('rename x')], REPO), ([], []))
        self.assertEqual(format_cited_logs([]), '')
        self.assertNotIn('## Logs cited', format_fix_requests([request('rename x')]))

    def test_a_log_cannot_close_its_block_nor_open_a_marker(self):
        section = format_cited_logs([{'run': 1, 'job': None, 'log': '````\n<!-- devloop x -->'}])
        self.assertIn('`````text\n````\n&lt;!-- devloop x -->\n`````', section)

    def test_unreadable_and_empty_logs_are_said_so(self):
        section = format_cited_logs([{'run': 1, 'job': 2, 'log': None},
                                     {'run': 3, 'job': None, 'log': ''}])
        self.assertIn('### Job 2 of run 1\n\nIts log could not be read', section)
        self.assertIn('### Run 3\n\nIts log has no failed step.', section)


class RequestedLogsTests(Case):
    def fix_with(self, text):
        d = self.make(runner=FakeRunner(dict(fixed(), responses=[])))
        self.gh.logs = {(111, 222): ERROR_LINES}
        self.gh.reads = []
        failed_log = self.gh.failed_log

        def reading(run_id, max_lines=80, job_id=None):
            self.gh.reads.append((run_id, job_id, max_lines))
            return failed_log(run_id, max_lines, job_id)
        self.gh.failed_log = reading
        self.gh.say('brushtyler', f'/devloop fix\n{text}')
        d.tick()
        return self.runner.calls[0][3]

    def test_a_request_that_cites_a_job_gets_its_error_lines(self):
        text = self.fix_with(f'Analizza il job rosso {JOB_URL}')
        self.assertIn('## Logs cited in the requests', text)
        self.assertIn('### Job 222 of run 111', text)
        self.assertIn(ERROR_LINES, text)
        # The limit of the ci finding, the default of failed_log.
        self.assertEqual(self.gh.reads, [(111, 222, 80)])
        # After the requests, in their section.
        self.assertLess(text.index('## Requests from the operator'),
                        text.index('## Logs cited in the requests'))

    def test_a_job_of_another_repository_is_ignored_with_a_warning(self):
        text = self.fix_with(f'Guarda {FOREIGN_URL} e {JOB_URL}')
        self.assertEqual(self.gh.reads, [(111, 222, 80)])  # the foreign one is never read
        self.assertIn(ERROR_LINES, text)
        self.assertIn(f'Ignored, because they are not runs of this repository: `{FOREIGN_URL}`',
                      text)
        self.assertTrue(any(FOREIGN_URL in line and 'ignored' in line for line in self.logs),
                        self.logs)

    def test_an_unreadable_log_is_said_so_and_logged(self):
        d = self.make(runner=FakeRunner(dict(fixed(), responses=[])))
        self.gh.log_errors = {(111, 222): 'HTTP 410: log expired'}
        self.gh.say('brushtyler', f'/devloop fix\nAnalizza {JOB_URL}')
        d.tick()
        self.assertIn('Its log could not be read', self.runner.calls[0][3])
        self.assertTrue(any('HTTP 410' in line for line in self.logs), self.logs)
        self.assertEqual(len(records(self.gh, 'fix')), 1)  # the fix runs anyway

    def test_beyond_the_limit_the_logs_are_named_not_read(self):
        urls = ' '.join(f'https://github.com/{REPO}/actions/runs/{n}'
                        for n in range(1, MAX_CITED_LOGS + 2))
        text = self.fix_with(urls)
        self.assertEqual([r[0] for r in self.gh.reads], list(range(1, MAX_CITED_LOGS + 1)))
        self.assertIn(f'Not read, beyond the {MAX_CITED_LOGS} logs a fix gets: '
                      f'run {MAX_CITED_LOGS + 1}.', flat(text))

    def test_the_failed_log_of_a_whole_run(self):
        text = self.fix_with(f'Analizza {RUN_URL}')
        self.assertEqual(self.gh.reads, [(333, None, 80)])
        self.assertIn('### Run 333', text)


class ActingIdentities(AgentIdentities):
    """``AgentIdentities`` whose clients record who did what (``ActingAs``)."""

    def __init__(self, gh):
        super().__init__(gh)
        gh.acts = []

    def github(self, actor, permissions=None):
        return ActingAs(self.gh, actor, permissions)


class TitleTests(Case):
    def fix(self, title, error=None):
        d = self.make(runner=FakeRunner(dict(fixed(), responses=[], title=title)))
        d.identities = ActingIdentities(self.gh)
        self.gh.title_error = error
        self.gh.say('brushtyler', '/devloop fix\nCambia anche il titolo.')
        d.tick()
        return records(self.gh, 'fix')

    def test_a_title_given_by_the_fix_is_applied_and_noted_in_the_comment(self):
        (fix,) = self.fix(f'  {NEW_TITLE}\n')
        self.assertEqual(self.gh.title_edits, [(100, NEW_TITLE)])
        self.assertEqual(fix['title'], NEW_TITLE)
        body = self.gh.comments[-1][1]
        self.assertIn(f'Titolo della pull request cambiato da questa correzione: **{NEW_TITLE}**',
                      body)
        # Before the comment of the fix, with its identity and only pull_requests: write.
        acts = [(actor, perms, name) for actor, perms, name in self.gh.acts
                if name in ('edit_pr_title', 'comment')]
        self.assertEqual([name for _, _, name in acts[-2:]], ['edit_pr_title', 'comment'])
        (actor, perms, _), (comment_actor, comment_perms, _) = acts[-2:]
        self.assertEqual((actor, perms), (comment_actor, comment_perms))
        self.assertEqual(perms, PR_COMMENT)

    def test_no_title_or_the_current_one_changes_nothing(self):
        for title in ('', 't', '  '):
            with self.subTest(title=title):
                (fix,) = self.fix(title)
                self.assertEqual(self.gh.title_edits, ())
                self.assertNotIn('title', fix)
                self.assertNotIn('Titolo della pull request', self.gh.comments[-1][1])

    def test_a_title_github_refuses_is_said_so_in_the_comment(self):
        (fix,) = self.fix(NEW_TITLE, error=GitHubError('HTTP 403'))
        self.assertEqual(self.gh.title_edits, ())
        self.assertNotIn('title', fix)
        body = self.gh.comments[-1][1]
        self.assertIn(f'**{NEW_TITLE}**, ma GitHub non l\'ha applicato', body)
        self.assertTrue(any('HTTP 403' in line for line in self.logs), self.logs)
        self.assertEqual(self.gh.labels[100], {'agent:review'})  # the fix is published anyway

    def test_a_title_whose_outcome_is_unknown_is_not_said_unchanged(self):
        # GitHub may have applied it and lost the answer: the comment says that the outcome is
        # unknown, not that the title stayed, and the marker does not record it as applied.
        (fix,) = self.fix(NEW_TITLE, error=GitHubUncertain('timed out after 30s'))
        self.assertNotIn('title', fix)
        body = self.gh.comments[-1][1]
        self.assertIn(f'**{NEW_TITLE}**, ma GitHub non ha confermato di averlo applicato', body)
        self.assertNotIn('il titolo resta quello di prima', body)
        self.assertTrue(any('timed out after 30s' in line and 'unknown' in line
                            for line in self.logs), self.logs)
        self.assertEqual(self.gh.labels[100], {'agent:review'})

    def test_the_title_is_one_line_within_the_limit_of_github(self):
        self.assertEqual(new_pr_title('fix: a\n  b ', 'old'), 'fix: a b')
        self.assertEqual(len(new_pr_title('x' * 400, 'old')), MAX_PR_TITLE)
        self.assertEqual(new_pr_title(' old ', 'old'), '')
        self.assertEqual(new_pr_title(None, 'old'), '')

    def test_the_render_records_it(self):
        fix = dict(fixed(), head_sha='a' * 40, title=NEW_TITLE)
        body = markdown.render_fix(fix, 'H', 1)
        self.assertIn(f'Title of the pull request changed by this fix: **{NEW_TITLE}**', body)
        self.assertEqual(markdown.read_marker(body, 'fix')['title'], NEW_TITLE)


class TitleTransport:
    """The ``run`` of a ``GitHub`` adapter for ``edit_pr_title``: ``patches`` says, for each
    PATCH in turn, whether it applies the title and how it ends (``ok``, ``timeout``, or the
    stderr of a failed `gh`); ``read`` is the stderr of a failed read of the PR, or None."""

    def __init__(self, *patches, read=None):
        self.patches, self.read, self.title, self.calls = list(patches), read, 'old', []

    def __call__(self, cmd, input=None, timeout=None, **_):
        self.calls.append('PATCH' if 'PATCH' in cmd else 'GET')
        if 'PATCH' not in cmd:
            if self.read is not None:
                return SimpleNamespace(returncode=1, stdout='', stderr=self.read)
            return SimpleNamespace(returncode=0, stdout=json.dumps({'title': self.title}),
                                   stderr='')
        applies, end = self.patches.pop(0)
        if applies:
            self.title = next(a.split('=', 1)[1] for a in cmd if a.startswith('title='))
        if end == 'timeout':
            raise subprocess.TimeoutExpired(cmd, timeout)
        if end != 'ok':
            return SimpleNamespace(returncode=1, stdout='', stderr=end)
        return SimpleNamespace(returncode=0, stdout='{}', stderr='')


class AdapterTitleTests(unittest.TestCase):
    """``GitHub.edit_pr_title`` tells a refusal from an outcome it does not know (#880)."""

    def edit(self, run):
        # A read back that fails with a 5xx is repeated (#1081), without a real pause here.
        GitHub(REPO, run=run, sleep=lambda seconds: None).edit_pr_title(100, title=NEW_TITLE)

    def test_a_title_applied_and_then_the_answer_lost_is_applied(self):
        for end in ('timeout', 'gh: Server Error (HTTP 502)'):
            with self.subTest(end=end):
                run = TitleTransport((True, end))
                self.edit(run)  # no error: the title read back is the new one
                self.assertEqual(run.title, NEW_TITLE)
                self.assertEqual(run.calls, ['PATCH', 'GET'])

    def test_a_title_not_applied_with_an_unknown_outcome_is_sent_again(self):
        run = TitleTransport((False, 'timeout'), (True, 'ok'))
        self.edit(run)
        self.assertEqual(run.title, NEW_TITLE)
        self.assertEqual(run.calls, ['PATCH', 'GET', 'PATCH'])

    def test_an_outcome_that_stays_unknown_raises_uncertain(self):
        for run in (TitleTransport((False, 'timeout'), read='gh: Server Error (HTTP 502)'),
                    TitleTransport((False, 'timeout'), (False, 'timeout')),
                    TitleTransport((False, 'timeout'), (False, 'gh: Forbidden (HTTP 403)'))):
            with self.subTest(calls=run.patches), self.assertRaises(GitHubUncertain):
                self.edit(run)

    def test_a_refusal_is_a_certain_error(self):
        run = TitleTransport((False, 'gh: Forbidden (HTTP 403)'))
        with self.assertRaises(GitHubError) as raised:
            self.edit(run)
        self.assertNotIsInstance(raised.exception, GitHubUncertain)
        self.assertEqual(run.calls, ['PATCH'])


class SchemaTests(unittest.TestCase):
    def test_the_fix_has_the_field_empty_by_default(self):
        self.assertEqual(DEFAULTS['fix']['title'], '')
        schema = load_schema('fix')
        self.assertIn('title', schema['required'])
        old = {k: v for k, v in dict(fixed(), merge_risk='').items() if k != 'title'}
        validate(with_defaults('fix', old), schema)

    def test_the_title_is_redacted_as_the_other_texts(self):
        self.assertIn('title', TEXT_FIELDS['fix'])
        self.assertEqual(WRITES['edit_pr_title'], ('title',))


if __name__ == '__main__':
    unittest.main()
