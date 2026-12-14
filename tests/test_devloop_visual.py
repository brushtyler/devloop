"""devloop: the reference images of the views for the implementer and the fixer (issue #1061)."""

import dataclasses
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devloop import agents, config, markdown, visual
from devloop.dispatcher import Dispatcher
from devloop.visual import VisualError, declared_views
from devloop.workspace import Workspace

from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import CFG, FakeRunner, FakeWS, finding, fixed, implemented, norm, pr, raw_review

REFERENCES = config.VisualReferences('design', 'design/index.json')
INDEX = {'views': [
    {'id': 'home', 'route': '/', 'image': 'home.png', 'viewport': {'width': 1280, 'height': 720}},
    {'id': 'list', 'route': '/list', 'image': 'sub/list.png',
     'viewport': {'width': 390, 'height': 844}},
]}
BODY = ('## Problema\n\nThe home page.\n\n## Viste visive\n\n- `home`\n- list\n- home\n\n'
        '## Fuori\n\nNothing.\n')


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), '-c', 'user.name=t',
                           '-c', 'user.email=t@example.invalid', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Repo:
    """A git repository with the reference images, one commit per ``commit``."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True)
        git(self.root, 'init', '-q', '-b', 'main')
        self.ws = Workspace(self.root, self.root / '.state', 'main')

    def commit(self, files=None, index=INDEX, links=()):
        design = self.root / 'design'
        (design / 'sub').mkdir(parents=True, exist_ok=True)
        files = files or {'home.png': b'home-v1', 'sub/list.png': b'list-v1'}
        for name, data in files.items():
            (design / name).write_bytes(data)
        text = index if isinstance(index, str) else json.dumps(index)
        (design / 'index.json').write_text(text, encoding='utf-8')
        for link, target in links:
            os.symlink(target, self.root / link)
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-q', '--allow-empty', '-m', 'refs')
        return git(self.root, 'rev-parse', 'HEAD')

    def load(self, base, directory='design', index='design/index.json'):
        return visual.load_index(self.ws.commit_entry, self.ws.commit_blob, base, directory,
                                 index)


class ConfigTests(unittest.TestCase):
    def parsed(self, extra):
        return config.parse_config(dict(devloop_project.data(), **extra))

    def test_the_table_is_off_by_default(self):
        self.assertFalse(CFG.visual_references.enabled)
        self.assertEqual(CFG.visual_references, config.VisualReferences())

    def test_a_complete_table_turns_it_on(self):
        cfg = self.parsed({'visual_references': {'directory': 'design',
                                                 'index': 'design/index.json'}})
        self.assertEqual(cfg.visual_references, REFERENCES)
        self.assertTrue(cfg.visual_references.enabled)

    def test_an_incomplete_or_invalid_table_is_refused(self):
        for table in ({}, {'directory': 'design'}, {'index': 'design/index.json'},
                      {'directory': '/abs', 'index': 'i.json'},
                      {'directory': '../out', 'index': 'i.json'},
                      {'directory': 'design/', 'index': 'i.json'},
                      {'directory': 'design', 'index': 3},
                      {'directory': 'design', 'index': 'i.json', 'other': 1}):
            with self.subTest(table=table):
                with self.assertRaises(config.ConfigError):
                    self.parsed({'visual_references': table})

    def test_the_overlay_may_set_it(self):
        data = config.apply_overlay(devloop_project.data(), {'visual_references': {
            'directory': 'design', 'index': 'design/index.json'}})
        self.assertEqual(config.parse_config(data).visual_references, REFERENCES)


class SectionTests(unittest.TestCase):
    def test_no_section_declares_nothing(self):
        for body in (None, '', 'Do the thing.', '## Viste\n\n- home\n'):
            with self.subTest(body=body):
                self.assertIsNone(declared_views(body))

    def test_ids_in_order_without_repeats_and_with_case(self):
        self.assertEqual(declared_views(BODY), ('home', 'list'))
        self.assertEqual(declared_views('### Viste visive:\n* `Home`\n+ home\n'),
                         ('Home', 'home'))

    def test_headings_in_code_blocks_are_ignored(self):
        body = ('```markdown\n## Viste visive\n- fake\n```\n\n## Viste visive\n\n- home\n\n'
                '## Note\n\n~~~\n## Viste visive\n~~~\n')
        self.assertEqual(declared_views(body), ('home',))
        self.assertIsNone(declared_views('```\n## Viste visive\n- home\n```\n'))

    def test_headings_in_blocks_indented_with_tabs_are_ignored(self):
        # A tab reaches the next stop of four columns (CommonMark): an indented code block.
        for indent in ('\t', ' \t', '   \t', '  \t ', '    '):
            with self.subTest(indent=indent):
                body = f'Example:\n\n{indent}## Viste visive\n{indent}- home\n'
                self.assertIsNone(declared_views(body))
                self.assertFalse(visual.has_section(body))
                self.assertEqual(declared_views(f'{indent}## Viste visive\n\n## Viste visive\n'
                                                '- list\n'), ('list',))
        # Up to three spaces the heading counts.
        self.assertEqual(declared_views('   ## Viste visive\n- home\n'), ('home',))

    def test_an_invalid_section_is_an_error(self):
        for body in ('## Viste visive\n\n',
                     '## Viste visive\n- home\n## Viste visive\n- list\n',
                     '## Viste visive\nhome\n',
                     '## Viste visive\n- home page\n',
                     '## Viste visive\n- home\n### Dettagli\n',
                     '## Viste visive\n- home\n```\ncode\n```\n',
                     '## Viste visive\n1. home\n'):
            with self.subTest(body=body):
                with self.assertRaises(VisualError):
                    declared_views(body)
                self.assertTrue(visual.has_section(body))


class IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(Path(tmp.name) / 'repo')

    def test_a_valid_index_is_read_whole(self):
        views = self.repo.load(self.repo.commit())
        self.assertEqual(list(views), ['home', 'list'])
        self.assertEqual(views['list'], visual.View('list', '/list', 'sub/list.png', 390, 844))

    def test_an_invalid_index_is_refused(self):
        home = INDEX['views'][0]
        cases = {
            'repeated': {'views': [home, dict(home, image='sub/list.png')]},
            'missing image': {'views': [dict(home, image='nothere.png')]},
            'outside': {'views': [dict(home, image='../outside.png')]},
            'absolute': {'views': [dict(home, image='/etc/home.png')]},
            'format': {'views': [dict(home, image='index.json')]},
            'missing field': {'views': [{k: v for k, v in home.items() if k != 'route'}]},
            'viewport': {'views': [dict(home, viewport={'width': 0, 'height': 720})]},
            'boolean viewport': {'views': [dict(home, viewport={'width': True, 'height': 1})]},
            'id': {'views': [dict(home, id='two words')]},
            'no views': {'pages': []},
            'not json': '{"views": [',
        }
        for name, index in cases.items():
            with self.subTest(name):
                base = self.repo.commit(index=index)
                with self.assertRaises(VisualError):
                    self.repo.load(base)

    def test_symbolic_links_are_refused_in_any_component(self):
        home = INDEX['views'][0]
        base = self.repo.commit(index={'views': [dict(home, image='link.png')]},
                                links=[('design/link.png', 'home.png')])
        with self.assertRaisesRegex(VisualError, 'symbolic link'):
            self.repo.load(base)
        base = self.repo.commit(index={'views': [dict(home, image='alias/list.png')]},
                                links=[('design/alias', 'sub')])
        with self.assertRaisesRegex(VisualError, 'symbolic link'):
            self.repo.load(base)
        base = self.repo.commit(links=[('mirror', 'design')])
        with self.assertRaisesRegex(VisualError, 'symbolic link'):
            self.repo.load(base, directory='mirror', index='design/index.json')

    def test_a_missing_index_or_directory_is_refused(self):
        base = self.repo.commit()
        with self.assertRaises(VisualError):
            self.repo.load(base, index='design/none.json')
        with self.assertRaises(VisualError):
            self.repo.load(base, directory='nodir')

    def test_the_revision_is_the_recorded_base_not_a_later_commit(self):
        first = self.repo.commit()
        later = self.repo.commit(files={'home.png': b'home-v2', 'sub/list.png': b'list-v2'})
        recorded = visual.record(first, REFERENCES, ('home',))
        self.assertTrue(visual.valid_record(recorded))
        reference = visual.resolve(self.repo.ws.commit_entry, self.repo.ws.commit_blob,
                                   recorded)
        self.assertEqual([data for _, data in reference.views], [b'home-v1'])
        reference = visual.resolve(self.repo.ws.commit_entry, self.repo.ws.commit_blob,
                                   dict(recorded, base=later))
        self.assertEqual([data for _, data in reference.views], [b'home-v2'])

    def test_an_unknown_id_is_refused(self):
        recorded = visual.record(self.repo.commit(), REFERENCES, ('home', 'missing'))
        with self.assertRaisesRegex(VisualError, '`missing`'):
            visual.resolve(self.repo.ws.commit_entry, self.repo.ws.commit_blob, recorded)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.recorded = visual.record('a' * 40, REFERENCES, ('home',))

    def test_kept_in_state_dir_bound_to_the_request(self):
        self.assertTrue(visual.Snapshots(self.state).put(7, 'r1', self.recorded))
        self.assertEqual(visual.Snapshots(self.state).get(7, 'r1'), self.recorded)
        self.assertIsNone(visual.Snapshots(self.state).get(7, 'r2'))
        self.assertIsNone(visual.Snapshots(self.state).get(8, 'r1'))
        self.assertTrue(visual.Snapshots(self.state).drop(7))
        self.assertIsNone(visual.Snapshots(self.state).get(7, 'r1'))

    def test_an_unreadable_file_or_an_invalid_entry_counts_as_missing(self):
        path = self.state / visual.Snapshots.FILE
        path.write_text('{', encoding='utf-8')
        self.assertIsNone(visual.Snapshots(self.state).get(7, 'r1'))
        path.write_text(json.dumps({'7': {'request': 'r1', 'record': {'base': 'x'}}}),
                        encoding='utf-8')
        self.assertIsNone(visual.Snapshots(self.state).get(7, 'r1'))

    def test_a_record_not_written_is_not_kept(self):
        store = visual.Snapshots(self.state)
        with mock.patch.object(visual.Snapshots, '_store', side_effect=OSError('disk full')):
            self.assertFalse(store.put(7, 'r1', self.recorded))
        self.assertIsNone(store.get(7, 'r1'))
        self.assertFalse((self.state / visual.Snapshots.FILE).exists())

    def test_without_state_dir_in_memory(self):
        store = visual.Snapshots()
        self.assertTrue(store.put(7, 'r1', self.recorded))
        self.assertEqual(store.get(7, 'r1'), self.recorded)
        self.assertTrue(store.drop(7))
        self.assertIsNone(store.get(7, 'r1'))


def of_kind(kind):
    """The first agent of ``kind`` of the configuration."""
    return next(a for a in CFG.agents.values() if a.kind == kind)


class CommandTests(unittest.TestCase):
    def test_codex_gets_the_images_attached_before_its_other_options(self):
        agent = of_kind('codex')
        argv, _ = agents.build_command(agent, 'write', 'p', schema_file='s.json', out_file='o',
                                       images=('/wt/a.png', '/wt/b.png'))
        at = argv.index('--output-schema')
        self.assertEqual(argv[at - 2:at], ['--image=/wt/a.png', '--image=/wt/b.png'])
        self.assertEqual(argv[-1], '-')

    def test_without_images_the_commands_are_as_before(self):
        for kind in ('codex', 'claude', 'agy'):
            with self.subTest(kind=kind):
                agent = of_kind(kind)
                self.assertEqual(
                    agents.build_command(agent, 'write', 'p', schema_file=__file__, out_file='o',
                                         images=()),
                    agents.build_command(agent, 'write', 'p', schema_file=__file__,
                                         out_file='o'))
                self.assertFalse(any(a.startswith('--image') for a in agents.build_command(
                    agent, 'write', 'p', schema_file=__file__, out_file='o')[0]))


class IssueGH(FakeGH):
    body = BODY

    def issue(self, number):
        return dict(super().issue(number), body=self.body)

    def issue_history(self, number):
        return dict(super().issue_history(number), body=self.body)


class VisualWS(FakeWS):
    """A FakeWS whose worktrees are real directories and whose commits are those of ``repo``."""

    def __init__(self, repo, root, head):
        super().__init__(head=head)
        self.repo, self.root, self.reads = repo, Path(root), 0

    def new_branch(self, name, branch):
        path = self.root / name
        path.mkdir(exist_ok=True)
        return path

    existing_branch = new_branch

    def commit_entry(self, commit, path):
        self.reads += 1
        return self.repo.ws.commit_entry(commit, path)

    def commit_blob(self, commit, path):
        return self.repo.ws.commit_blob(commit, path)


class SeeingRunner(FakeRunner):
    """A FakeRunner that records, for each turn, the images it finds in its worktree and the
    images attached to it."""

    def __init__(self, *outputs):
        super().__init__(*outputs)
        self.seen, self.attached = [], []

    def run(self, agent, mode, prompt, schema_name, workdir, label, images=()):
        found = Path(workdir) / visual.TURN_DIR
        self.seen.append({p.name: p.read_bytes() for p in sorted(found.iterdir())}
                         if found.is_dir() else None)
        self.attached.append(tuple(images))
        return super().run(agent, mode, prompt, schema_name, workdir, label)


def timeout():
    """The error of a turn stopped after the timeout of the runner."""
    error = agents.AgentError('timed out')
    error.timed_out = True
    return error


def with_kind(cfg, kind):
    """``cfg`` whose implementer is of ``kind``."""
    agents_ = dict(cfg.agents)
    agents_[cfg.implementer] = dataclasses.replace(agents_[cfg.implementer], kind=kind)
    return dataclasses.replace(cfg, agents=agents_)


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = Repo(self.tmp / 'repo')
        self.base = self.repo.commit()
        self.lines = []

    def make(self, runner, cfg=None, head=None, body=BODY):
        cfg = cfg or dataclasses.replace(CFG, visual_references=REFERENCES)
        self.gh = IssueGH()
        self.gh.body = body
        self.ws = VisualWS(self.repo, self.tmp / 'wt', head or self.base)
        (self.tmp / 'wt').mkdir(exist_ok=True)
        return Dispatcher(cfg, self.gh, self.ws, runner, log=self.lines.append)

    def test_claude_implementer_reads_the_images_of_the_base_and_the_pr_records_them(self):
        runner = SeeingRunner(implemented())
        self.make(runner)._do_implement(7)
        self.assertEqual(runner.seen, [{'01-home.png': b'home-v1', '02-list.png': b'list-v1'}])
        self.assertEqual(runner.attached, [()])  # claude reads the files: nothing attached
        prompt = runner.calls[0][3]
        self.assertIn('## Visual references', prompt)
        self.assertIn('Look at each image with your tool for reading files', prompt)
        self.assertIn('`.devloop-visual/01-home.png`', prompt)
        self.assertIn('viewport 390x844', prompt)
        self.assertIn('In the `pr_body`, list the structural differences', prompt)
        # Removed after the turn, before the commit.
        self.assertFalse((self.tmp / 'wt' / 'issue-7' / visual.TURN_DIR).exists())
        (created,) = self.gh.created
        self.assertEqual(markdown.read_marker(created['body'], 'pr')['visual'], {
            'base': self.base, 'directory': 'design', 'index': 'design/index.json',
            'views': ['home', 'list']})

    def test_codex_implementer_gets_the_images_attached(self):
        runner = SeeingRunner(implemented())
        self.make(runner, cfg=with_kind(dataclasses.replace(CFG, visual_references=REFERENCES),
                                        'codex'))._do_implement(7)
        path = self.tmp / 'wt' / 'issue-7' / visual.TURN_DIR
        self.assertEqual(runner.attached, [(str(path / '01-home.png'),
                                            str(path / '02-list.png'))])
        self.assertIn('The images are attached to this prompt', runner.calls[0][3])
        self.assertEqual(runner.seen[0]['01-home.png'], b'home-v1')

    def test_an_agent_without_images_runs_without_the_reference_and_a_log_line(self):
        runner = SeeingRunner(implemented())
        self.make(runner, cfg=with_kind(dataclasses.replace(CFG, visual_references=REFERENCES),
                                        'agy'))._do_implement(7)
        self.assertEqual(runner.seen, [None])
        self.assertNotIn('Visual references', runner.calls[0][3])
        self.assertTrue(any('visual reference is skipped' in line for line in self.lines))
        self.assertEqual(len(self.gh.created), 1)  # the turn did not fail

    def test_the_table_off_leaves_everything_as_before(self):
        runner = SeeingRunner(implemented())
        self.make(runner, cfg=CFG)._do_implement(7)
        self.assertEqual(runner.seen, [None])
        self.assertNotIn('Visual references', runner.calls[0][3])
        self.assertEqual(self.ws.reads, 0)  # the index is not even read
        self.assertNotIn('visual', markdown.read_marker(self.gh.created[0]['body'], 'pr'))

    def test_an_issue_without_the_section_reads_no_index(self):
        runner = SeeingRunner(implemented())
        self.make(runner, body='Do the thing.')._do_implement(7)
        self.assertEqual(self.ws.reads, 0)
        self.assertNotIn('Visual references', runner.calls[0][3])
        self.assertNotIn('visual', markdown.read_marker(self.gh.created[0]['body'], 'pr'))

    def test_an_issue_with_the_section_in_a_tab_indented_block_reads_no_index(self):
        runner = SeeingRunner(implemented())
        self.make(runner, body='Example:\n\n\t## Viste visive\n\t- home\n')._do_implement(7)
        self.assertEqual(self.ws.reads, 0)
        self.assertNotIn('Visual references', runner.calls[0][3])
        self.assertEqual(len(self.gh.created), 1)

    def test_a_retry_before_the_pr_keeps_the_reference_of_the_first_turn(self):
        # The first turn times out; the base gets new images and the overlay names another
        # directory before the retry: the retry, from the new base, sees the images of the
        # first turn, and the PR records its base.
        runner = SeeingRunner(timeout(), implemented())
        d = self.make(runner)
        with self.assertRaises(agents.AgentError):
            d._do_implement(7)
        later = self.repo.commit(files={'home.png': b'home-v2', 'sub/list.png': b'list-v2'})
        self.ws._head = later
        d.cfg = dataclasses.replace(d.cfg, visual_references=config.VisualReferences(
            'other', 'other/index.json'))
        d._do_implement(7)
        first = {'01-home.png': b'home-v1', '02-list.png': b'list-v1'}
        self.assertEqual(runner.seen, [first, first])
        (created,) = self.gh.created
        self.assertEqual(markdown.read_marker(created['body'], 'pr')['visual']['base'],
                         self.base)
        self.assertTrue(any('earlier turns of #7' in line for line in self.lines))
        # Once the PR is open, the marker holds the reference: the snapshot is gone.
        self.assertIsNone(d.visual_snapshots.get(7, d._issue_context(7)[0]['request']))

    def test_the_reference_of_a_retry_survives_a_restart(self):
        state = self.tmp / 'state'
        runner = SeeingRunner(timeout(), implemented())
        d = self.make(runner)
        d.visual_snapshots = visual.Snapshots(state)
        with self.assertRaises(agents.AgentError):
            d._do_implement(7)
        kept = json.loads((state / visual.Snapshots.FILE).read_text())
        self.assertEqual(kept['7']['record']['base'], self.base)
        self.ws._head = self.repo.commit(files={'home.png': b'home-v2',
                                                'sub/list.png': b'list-v2'})
        d.visual_snapshots = visual.Snapshots(state)  # a new process
        d._do_implement(7)
        self.assertEqual(runner.seen[1]['01-home.png'], b'home-v1')
        self.assertEqual(json.loads((state / visual.Snapshots.FILE).read_text()), {})

    def test_a_reference_not_written_in_state_dir_starts_no_turn(self):
        # The snapshot cannot be written: no turn runs on a reference a restart would lose.
        # After a restart, on a base with new images, the first turn that runs reads them and
        # its reference is written; no turn ever saw the images of the first base.
        state = self.tmp / 'state'
        runner = SeeingRunner(implemented())
        d = self.make(runner)
        d.visual_snapshots = visual.Snapshots(state)
        with mock.patch.object(visual.Snapshots, '_store', side_effect=OSError('disk full')):
            d._do_implement(7)
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.gh.created, [])
        self.assertFalse((state / visual.Snapshots.FILE).exists())
        self.assertIsNone(d.visual_snapshots.get(7, d._issue_context(7)[0]['request']))
        self.assertEqual(self.gh.labels[7], {'agent:needs-operator'})
        notice = markdown.read_marker(self.gh.comments[-1][1], 'notice')
        self.assertIn('visual-references.json', self.gh.comments[-1][1])
        self.assertEqual(notice['class'], 'failure')
        self.assertEqual(notice['step'], 'implement')
        self.assertTrue(any('cannot be written in state_dir' in line for line in self.lines))
        later = self.repo.commit(files={'home.png': b'home-v2', 'sub/list.png': b'list-v2'})
        self.ws._head = later
        d.visual_snapshots = visual.Snapshots(state)  # a new process
        d._do_implement(7)
        self.assertEqual(runner.seen, [{'01-home.png': b'home-v2', '02-list.png': b'list-v2'}])
        (created,) = self.gh.created
        self.assertEqual(markdown.read_marker(created['body'], 'pr')['visual']['base'], later)

    def test_a_new_text_of_the_issue_takes_a_new_reference(self):
        runner = SeeingRunner(timeout(), implemented())
        d = self.make(runner)
        with self.assertRaises(agents.AgentError):
            d._do_implement(7)
        self.ws._head = self.repo.commit(files={'home.png': b'home-v2',
                                                'sub/list.png': b'list-v2'})
        self.gh.body = BODY.replace('- list\n', '')
        d._do_implement(7)
        self.assertEqual(runner.seen[1], {'01-home.png': b'home-v2'})

    def test_an_invalid_section_or_index_escalates_before_any_turn(self):
        for body, index in (('## Viste visive\n\n- home\n## Viste visive\n- list\n', INDEX),
                            ('## Viste visive\n- unknown\n', INDEX),
                            (BODY, {'views': [INDEX['views'][0], INDEX['views'][0]]})):
            with self.subTest(body=body, index=index):
                base = self.repo.commit(index=index)
                runner = SeeingRunner()
                self.make(runner, head=base, body=body)._do_implement(7)
                self.assertEqual(runner.calls, [])
                self.assertEqual(self.gh.created, [])
                self.assertEqual(self.gh.labels[7], {'agent:needs-operator'})
                body_ = self.gh.comments[-1][1]
                self.assertIn('visual', body_.lower())
                self.assertEqual(markdown.read_marker(body_, 'notice')['class'],
                                 'configuration')

    def fix_pr(self, recorded):
        p = pr(labels=['agent:changes'], reviews=[norm(raw_review('request_changes',
                                                                  [finding()]))])
        if recorded is not None:
            p.meta['visual'] = recorded
        return p

    def test_the_fix_uses_the_recorded_base_after_the_reference_changed(self):
        later = self.repo.commit(files={'home.png': b'home-v2', 'sub/list.png': b'list-v2'})
        runner = SeeingRunner(fixed())
        # The worktree is at the head of the PR; the overlay now names another directory.
        cfg = dataclasses.replace(CFG, visual_references=config.VisualReferences(
            'other', 'other/index.json'))
        d = self.make(runner, cfg=cfg, head='a' * 40)
        d._do_fix(self.fix_pr(visual.record(self.base, REFERENCES, ['list'])))
        self.assertNotEqual(later, self.base)
        self.assertEqual(runner.seen, [{'01-list.png': b'list-v1'}])
        self.assertIn('In the `summary`, list the structural differences', runner.calls[0][3])
        self.assertFalse((self.tmp / 'wt' / 'pr-100' / visual.TURN_DIR).exists())
        self.assertEqual(self.gh.labels[100], {'agent:review'})

    def test_a_pr_without_the_record_gets_no_reference_and_a_note(self):
        runner = SeeingRunner(fixed())
        d = self.make(runner, head='a' * 40)
        d._do_fix(self.fix_pr(None))
        self.assertEqual(runner.seen, [None])
        self.assertNotIn('Visual references', runner.calls[0][3])
        self.assertTrue(any('records no visual reference' in line for line in self.lines))
        self.assertEqual(self.ws.reads, 0)

    def test_a_pr_without_the_record_and_the_table_off_logs_nothing(self):
        runner = SeeingRunner(fixed())
        self.make(runner, cfg=CFG, head='a' * 40)._do_fix(self.fix_pr(None))
        self.assertEqual(runner.seen, [None])
        self.assertFalse(any('visual' in line for line in self.lines))


if __name__ == '__main__':
    unittest.main()
