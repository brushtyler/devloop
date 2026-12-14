"""devloop: the comparison of the reviewers with the screenshots of the head from the CI
(issue #1062)."""

import dataclasses
import io
import json
import stat
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

from devloop import agents, config, markdown, policy, visual, visualci
from devloop.dispatcher import Dispatcher
from devloop.github import GitHub, GitHubError
from devloop.visualci import Unavailable

from helpers import devloop_project
from test_devloop import CFG, SHA2, finding, norm, pr, raw_review
from test_devloop_visual import REFERENCES, IssueGH, Repo, SeeingRunner, VisualWS, timeout

HEAD = 'a' * 40  # the head of PR #100 in the fakes
MERGE = 'c' * 40  # the merge GitHub synthesises for a pull_request run
WORKFLOW, ARTIFACT = 'screenshots.yml', 'screenshots'
SCREENSHOTS = dataclasses.replace(REFERENCES, ci_workflow=WORKFLOW, ci_artifact=ARTIFACT)


def _chunk(kind, body):
    return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))


def png(tag='', pixels=b'\0\x10\x20\x30', size=(1, 1), colour=2, depth=8, interlace=0,
        before=b''):
    """A PNG, by default a valid one of one RGB pixel, told apart from the others by ``tag``
    in a text chunk: ``pixels`` the data of its scanlines, ``before`` chunks before them."""
    return (b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', struct.pack('>IIBBBBB', *size, depth, colour,
                                                                0, 0, interlace))
            + _chunk(b'tEXt', b'Comment\0' + tag.encode()) + before
            + _chunk(b'IDAT', zlib.compress(pixels)) + _chunk(b'IEND', b''))


# The reference images of the base, as valid images.
REFERENCE_FILES = {'home.png': png('home-v1'), 'sub/list.png': png('list-v1')}
# Images that no CLI decodes: each with a PNG name.
BROKEN = {
    'empty': b'',
    'text': b'home-head',
    'truncated': png('home')[:-20],
    'bad crc': png('home')[:41] + b'X' + png('home')[42:],  # a byte of the text chunk
    'not zlib': (b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0,
                                                                     0))
                 + _chunk(b'IDAT', b'\x07\xff\xff not zlib') + _chunk(b'IEND', b'')),
    'jpeg named png': b'\xff\xd8\xff\xe0' + b'\0' * 16 + b'\xff\xd9',
    # Whole chunks, each with its CRC, whose zlib stream holds no pixel, or too few.
    'no pixels': png('home', pixels=b''),
    'short pixels': png('home', pixels=b'\0\x10\x20'),
}


def decodes(data):
    """The PNG decoder of the simulated CLI, written apart from devloop's check, for the
    non-interlaced 8-bit RGB images of these tests: the signature, then the zlib data of the
    IDAT chunks inflated whole into the bytes of each scanline, a filter byte and 3 bytes for
    each pixel of the width that IHDR gives."""
    if not data.startswith(b'\x89PNG\r\n\x1a\n') or not data.endswith(_chunk(b'IEND', b'')):
        return False
    at, idat, header = 8, b'', None
    while at < len(data):
        (length,) = struct.unpack('>I', data[at:at + 4])
        if data[at + 4:at + 8] == b'IDAT':
            idat += data[at + 8:at + 8 + length]
        if data[at + 4:at + 8] == b'IHDR':
            header = struct.unpack('>IIBBBBB', data[at + 8:at + 8 + length])
        at += 12 + length
    if header is None or header[2:] != (8, 2, 0, 0, 0):
        return False
    try:
        pixels = zlib.decompress(idat)
    except zlib.error:
        return False
    return len(pixels) == header[1] * (1 + 3 * header[0])


class DecodingRunner(SeeingRunner):
    """A SeeingRunner whose simulated codex CLI refuses an attached image it cannot decode, as
    the real one does: the turn fails with an AgentError."""

    def run(self, agent, mode, prompt, schema_name, workdir, label, images=()):
        for image in images:
            if not decodes(Path(image).read_bytes()):
                self.seen.append(None)
                self.attached.append(tuple(images))
                raise agents.AgentError('Failed to decode attached image: invalid PNG')
        return super().run(agent, mode, prompt, schema_name, workdir, label, images)


def manifest(head=HEAD, views=(('home', 1280, 720, 'shots/home.png'),
                               ('list', 390, 844, 'shots/list.png'))):
    return {'screenshots': [{'sha': head, 'view': v, 'viewport': {'width': w, 'height': h},
                             'path': p} for v, w, h, p in views]}


def corrupted(data, name):
    """The zip archive ``data`` with the first bytes of the payload of entry ``name`` replaced
    by an invalid DEFLATE block: its directory stays valid."""
    info = zipfile.ZipFile(io.BytesIO(data)).getinfo(name)
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    return data[:start] + b'\x07\xff\xff' + data[start + 3:]


def archive(manifest_=None, files=None, links=(), extra=(), deflated=False):
    """A zip archive of screenshots: ``manifest.json`` (a dict, a text, or None for none), the
    ``files``, entries that are symbolic links and ``extra`` entries by raw name; compressed
    with DEFLATE when ``deflated``."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w',
                         zipfile.ZIP_DEFLATED if deflated else zipfile.ZIP_STORED) as z:
        if manifest_ is not None:
            z.writestr(visualci.MANIFEST, manifest_ if isinstance(manifest_, str)
                       else json.dumps(manifest_))
        for name, data in (files if files is not None else
                           {'shots/home.png': png('home-head'),
                            'shots/list.png': png('list-head')}
                           ).items():
            z.writestr(name, data)
        for name, target in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, target)
        for name, data in extra:
            z.writestr(zipfile.ZipInfo(name), data)
    return buffer.getvalue()


def run(id_, head=HEAD, status='completed', conclusion='success', started='2026-12-14T10:00:00Z',
        attempt=1, event='pull_request'):
    return {'id': id_, 'head_sha': head, 'event': event, 'status': status,
            'conclusion': conclusion, 'run_attempt': attempt, 'created_at': started,
            'run_started_at': started}


def artifact(id_, run_id, head=HEAD, name=ARTIFACT, expired=False, created='2026-12-14T10:05:00Z',
             size=1000):
    return {'id': id_, 'name': name, 'size_in_bytes': size, 'expired': expired,
            'created_at': created, 'run_id': run_id, 'head_sha': head}


class ConfigTests(unittest.TestCase):
    def test_the_ci_keys_are_off_by_default_and_go_together(self):
        self.assertFalse(config.VisualReferences().screenshots)
        self.assertFalse(REFERENCES.screenshots)
        table = {'directory': 'design', 'index': 'design/index.json'}
        refs = config.parse_visual_references(dict(table, ci_workflow=WORKFLOW,
                                                   ci_artifact=ARTIFACT))
        self.assertEqual((refs.ci_workflow, refs.ci_artifact), (WORKFLOW, ARTIFACT))
        self.assertTrue(refs.screenshots)
        for bad in ({'ci_workflow': WORKFLOW}, {'ci_artifact': ARTIFACT},
                    {'ci_workflow': '.github/workflows/s.yml', 'ci_artifact': ARTIFACT},
                    {'ci_workflow': 's.txt', 'ci_artifact': ARTIFACT},
                    {'ci_workflow': WORKFLOW, 'ci_artifact': 'a/b'},
                    {'ci_workflow': WORKFLOW, 'ci_artifact': ''},
                    {'ci_workflow': WORKFLOW, 'ci_artifact': 3}):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_visual_references(dict(table, **bad))

    def test_the_overlay_may_set_them(self):
        data = config.apply_overlay(devloop_project.data(), {'visual_references': {
            'directory': 'design', 'index': 'design/index.json', 'ci_workflow': WORKFLOW,
            'ci_artifact': ARTIFACT}})
        self.assertEqual(config.parse_config(data).visual_references, SCREENSHOTS)


class RunTests(unittest.TestCase):
    def test_the_latest_successful_run_of_the_exact_head(self):
        runs = [run(1, started='2026-12-14T09:00:00Z'), run(2, started='2026-12-14T11:00:00Z'),
                run(3, conclusion='failure', started='2026-12-14T12:00:00Z'),
                run(4, head=MERGE, started='2026-12-14T13:00:00Z'),
                run(5, status='in_progress', conclusion=None, started='2026-12-14T14:00:00Z')]
        self.assertEqual(visualci.choose_run(runs, HEAD, WORKFLOW)['id'], 2)

    def test_a_rerun_counts_when_it_started_last(self):
        # Run 1 re-run (attempt 2) after run 2: its latest attempt is the newest.
        runs = [run(1, attempt=2, started='2026-12-14T12:00:00Z'),
                run(2, started='2026-12-14T11:00:00Z')]
        self.assertEqual(visualci.choose_run(runs, HEAD, WORKFLOW)['id'], 1)
        # A re-run still going makes its run in progress again: the other success holds.
        runs[0] = run(1, attempt=3, status='queued', conclusion=None)
        self.assertEqual(visualci.choose_run(runs, HEAD, WORKFLOW)['id'], 2)

    def test_no_successful_run_of_the_head_is_unavailable(self):
        for runs, why in (([run(1, status='in_progress', conclusion=None)], 'not ready yet'),
                          ([run(1, conclusion='failure')], 'completed with success'),
                          ([run(1, head=MERGE)], 'no run'),
                          ([], 'no run')):
            with self.subTest(runs=runs):
                with self.assertRaisesRegex(Unavailable, why):
                    visualci.choose_run(runs, HEAD, WORKFLOW)

    def test_the_newest_artifact_of_the_run_and_head_not_expired(self):
        found = [artifact(10, 7, created='2026-12-14T10:00:00Z'),
                 artifact(11, 7, created='2026-12-14T11:00:00Z'),  # uploaded again by a re-run
                 artifact(12, 7, expired=True, created='2026-12-14T12:00:00Z'),
                 artifact(13, 8, created='2026-12-14T13:00:00Z'),
                 artifact(14, 7, head=MERGE, created='2026-12-14T14:00:00Z'),
                 artifact(15, 7, name='other', created='2026-12-14T15:00:00Z')]
        self.assertEqual(visualci.choose_artifact(found, ARTIFACT, 7, HEAD)['id'], 11)

    def test_a_missing_or_too_large_artifact_is_unavailable(self):
        with self.assertRaisesRegex(Unavailable, 'no artifact'):
            visualci.choose_artifact([artifact(10, 7, expired=True)], ARTIFACT, 7, HEAD)
        with self.assertRaisesRegex(Unavailable, 'larger'):
            visualci.choose_artifact([artifact(10, 7, size=visualci.MAX_ARTIFACT + 1)],
                                     ARTIFACT, 7, HEAD)


class ManifestTests(unittest.TestCase):
    def test_a_valid_artifact_is_read_whole(self):
        shots = visualci.read_artifact(archive(manifest()), HEAD)
        self.assertEqual(sorted(shots), ['home', 'list'])
        self.assertEqual((shots['list'].width, shots['list'].height, shots['list'].data),
                         (390, 844, png('list-head')))
        self.assertEqual(shots['home'].suffix, '.png')

    def test_the_screenshots_of_another_commit_are_refused(self):
        # The merge commit of a pull_request run, whose checkout is not the head.
        with self.assertRaisesRegex(Unavailable, 'not of the head'):
            visualci.read_artifact(archive(manifest(head=MERGE)), HEAD)
        mixed = manifest()
        mixed['screenshots'][1]['sha'] = SHA2
        with self.assertRaisesRegex(Unavailable, 'not of the head'):
            visualci.read_artifact(archive(mixed), HEAD)

    def test_an_invalid_manifest_is_refused(self):
        def entry(**changes):
            m = manifest()
            m['screenshots'][0].update(changes)
            return m
        cases = {
            'no manifest': archive(None),
            'not JSON': archive('{'),
            'not the form': archive({'views': []}),
            'not a commit': archive(entry(sha='abc')),
            'missing': archive({'screenshots': [{'sha': HEAD, 'view': 'home'}]}),
            'view': archive(entry(view='two words')),
            'viewport': archive(entry(viewport={'width': 0, 'height': 10})),
            'format': archive(entry(path='shots/home.txt'),
                              files={'shots/home.txt': b'x', 'shots/list.png': b'y'}),
            'absent file': archive(entry(path='shots/none.png')),
            'outside path': archive(entry(path='../home.png')),
            'repeated': archive(entry(view='list')),
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(Unavailable):
                visualci.read_artifact(data, HEAD)


class ConfinementTests(unittest.TestCase):
    def test_entries_outside_the_directory_are_refused(self):
        for name in ('../evil.png', '/abs/evil.png', 'shots/../../evil.png', 'shots\\evil.png',
                     'C:/evil.png', './evil.png'):
            with self.subTest(name=name):
                with self.assertRaisesRegex(Unavailable, 'outside its directory'):
                    visualci.read_artifact(archive(manifest(), extra=[(name, b'x')]), HEAD)

    def test_symbolic_links_are_refused(self):
        for link in ('shots/home.png', 'other.png'):
            with self.subTest(link=link):
                files = {'shots/list.png': b'l'}
                if link != 'shots/home.png':
                    files['shots/home.png'] = b'h'
                with self.assertRaisesRegex(Unavailable, 'symbolic link'):
                    visualci.read_artifact(archive(manifest(), files=files,
                                                   links=[(link, '/etc/passwd')]), HEAD)

    def test_not_a_zip_or_too_large_is_refused(self):
        with self.assertRaisesRegex(Unavailable, 'not a zip'):
            visualci.read_artifact(b'not a zip', HEAD)
        big = archive(manifest(), files={'shots/home.png': b'0' * (visualci.MAX_FILE + 1),
                                         'shots/list.png': b'l'})
        with self.assertRaisesRegex(Unavailable, 'too large'):
            visualci.read_artifact(big, HEAD)

    def test_the_images_reach_the_disk_only_in_the_directory_of_the_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / 'repo')
            base = repo.commit(REFERENCE_FILES)
            reference = visual.resolve(repo.ws.commit_entry, repo.ws.commit_blob,
                                       visual.record(base, REFERENCES, ['home', 'list']))
            comparison = visualci.compare(reference, visualci.read_artifact(
                archive(manifest()), HEAD), HEAD, 7, WORKFLOW)
            copy = Path(tmp) / 'copy'
            copy.mkdir()
            paths = visualci.materialize(comparison, copy)
            self.assertEqual(paths, [('.devloop-visual/01-home-reference.png',
                                      '.devloop-visual/01-home-head.png'),
                                     ('.devloop-visual/02-list-reference.png',
                                      '.devloop-visual/02-list-head.png')])
            self.assertEqual(sorted(p.name for p in copy.rglob('*')), [
                '.devloop-visual', '01-home-head.png', '01-home-reference.png',
                '02-list-head.png', '02-list-reference.png'])
            self.assertEqual((copy / paths[1][1]).read_bytes(), png('list-head'))


class CompareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Repo(Path(tmp.name) / 'repo')
        self.repo = repo
        self.reference = self.resolved(REFERENCE_FILES)

    def resolved(self, files):
        return visual.resolve(self.repo.ws.commit_entry, self.repo.ws.commit_blob,
                              visual.record(self.repo.commit(files), REFERENCES,
                                            ['home', 'list']))

    def test_views_without_a_screenshot_or_with_another_viewport_are_left_out(self):
        shots = visualci.read_artifact(archive(manifest(views=(
            ('list', 1280, 720, 'shots/list.png'),))), HEAD)
        with self.assertRaisesRegex(Unavailable, 'no screenshot.*1280x720, its reference '
                                                 '390x844'):
            visualci.compare(self.reference, shots, HEAD, 7, WORKFLOW)
        shots = visualci.read_artifact(archive(manifest(views=(
            ('home', 1280, 720, 'shots/home.png'),))), HEAD)
        comparison = visualci.compare(self.reference, shots, HEAD, 7, WORKFLOW)
        self.assertEqual([view.id for view, _, _ in comparison.pairs], ['home'])
        self.assertIn('`list`: the artifact has no screenshot',
                      visualci.skipped_reason(comparison))

    def test_images_that_do_not_decode_are_left_out(self):
        for name, data in BROKEN.items():
            with self.subTest(screenshot=name):
                shots = visualci.read_artifact(archive(manifest(), files={
                    'shots/home.png': data, 'shots/list.png': png('list-head')}), HEAD)
                comparison = visualci.compare(self.reference, shots, HEAD, 7, WORKFLOW)
                self.assertEqual([view.id for view, _, _ in comparison.pairs], ['list'])
                self.assertIn('`home`: its screenshot is not a valid PNG image',
                              visualci.skipped_reason(comparison))
            with self.subTest(reference=name):
                reference = self.resolved({'home.png': png('home-v1'), 'sub/list.png': data})
                shots = visualci.read_artifact(archive(manifest()), HEAD)
                comparison = visualci.compare(reference, shots, HEAD, 7, WORKFLOW)
                self.assertEqual([view.id for view, _, _ in comparison.pairs], ['home'])
                self.assertIn('`list`: its reference image is not a valid PNG image',
                              visualci.skipped_reason(comparison))
        shots = visualci.read_artifact(archive(manifest(), files={
            'shots/home.png': b'', 'shots/list.png': b'list'}), HEAD)
        with self.assertRaisesRegex(Unavailable, 'not a valid PNG image'):
            visualci.compare(self.reference, shots, HEAD, 7, WORKFLOW)

    def test_the_structure_of_each_format(self):
        webp = b'RIFF' + struct.pack('<I', 14) + b'WEBPVP8L' + b'\0' * 6
        valid = {'.png': png('x'), '.jpg': b'\xff\xd8\xff\xe0' + b'\0' * 16 + b'\xff\xd9',
                 '.gif': b'GIF89a\x01\x00\x01\x00' + b'\0' * 10 + b';', '.webp': webp}
        for suffix, data in valid.items():
            with self.subTest(suffix):
                self.assertEqual(visualci._image_problem(data, suffix), '')
                self.assertRegex(visualci._image_problem(data[:len(data) // 2], suffix),
                                 'not a valid')
        self.assertEqual(visualci._image_problem(valid['.jpg'], '.jpeg'), '')
        self.assertIn('not a valid GIF', visualci._image_problem(png('x'), '.gif'))

    def test_the_pixels_of_a_png_are_those_its_header_declares(self):
        # 3x3 grey, interlaced: the scanlines of the passes of Adam7 that hold pixels.
        adam7 = b''.join(b'\x02' + b'\x7f' * (n - 1) for n in (2, 2, 3, 2, 2, 4))
        palette = _chunk(b'PLTE', b'\0\0\0')
        valid = {
            '2x2 rgb': png(pixels=b'\0' * 7 + b'\x01' + b'\0' * 6, size=(2, 2)),
            '2x1 grey 1 bit': png(pixels=b'\0\x80', size=(2, 1), colour=0, depth=1),
            '1x1 rgba 16 bit': png(pixels=b'\0' + b'\x10' * 8, colour=6, depth=16),
            'palette': png(pixels=b'\0\0', colour=3, before=palette),
            'interlaced': png(pixels=adam7, size=(3, 3), colour=0, interlace=1),
        }
        for name, data in valid.items():
            with self.subTest(name):
                self.assertEqual(visualci._image_problem(data, '.png'), '')
        invalid = {
            'no pixels': BROKEN['no pixels'],
            'too few': BROKEN['short pixels'],
            'too many': png(pixels=b'\0\x10\x20\x30\x40'),
            'unknown filter': png(pixels=b'\x05\x10\x20\x30'),
            'interlaced read as not': png(pixels=adam7, size=(3, 3), colour=0),
            'palette without PLTE': png(pixels=b'\0\0', colour=3),
            'rgb of 4 bits': png(pixels=b'\0\0', depth=4),
            'unknown colour': png(pixels=b'\0\0', colour=5),
            'unknown interlace': png(interlace=2),
            'larger than a screenshot': png(size=(100000, 100000), colour=6),
        }
        for name, data in invalid.items():
            with self.subTest(name):
                self.assertEqual(visualci._image_problem(data, '.png'),
                                 f'not a valid PNG image ({len(data)} bytes)')


class AdapterTests(unittest.TestCase):
    def make(self, out=b'', rc=0, err=''):
        self.calls = []

        def fake_run(argv, **kw):
            self.calls.append((argv, kw))
            stdout = out if not kw.get('text') else out.decode() if isinstance(out, bytes) else out
            return SimpleNamespace(returncode=rc, stdout=stdout,
                                   stderr=err.encode() if not kw.get('text') else err)
        return GitHub('o/r', run=fake_run)

    def test_the_runs_and_the_artifacts_of_the_head(self):
        gh = self.make(json.dumps(run(1)).encode() + b'\n')
        self.assertEqual(gh.workflow_head_runs(WORKFLOW, HEAD), [run(1)])
        argv = self.calls[0][0]
        self.assertIn(f'repos/o/r/actions/workflows/{WORKFLOW}/runs?head_sha={HEAD}'
                      '&per_page=100', argv)
        gh = self.make(json.dumps(artifact(3, 1)).encode() + b'\n')
        self.assertEqual(gh.run_artifacts(1), [artifact(3, 1)])
        self.assertIn('repos/o/r/actions/runs/1/artifacts?per_page=100', self.calls[0][0])
        self.assertIn('run_id: .workflow_run.id', ' '.join(self.calls[0][0]))

    def test_the_archive_is_read_as_bytes(self):
        data = archive(manifest())
        gh = self.make(data)
        self.assertEqual(gh.artifact_zip(3), data)
        argv, kw = self.calls[0]
        self.assertEqual(argv, ['gh', 'api', 'repos/o/r/actions/artifacts/3/zip'])
        self.assertFalse(kw['text'])
        gh = self.make(b'', rc=1, err='HTTP 410: Gone')
        with self.assertRaisesRegex(GitHubError, '410'):
            gh.artifact_zip(3)


def with_reviewer(cfg, kind, fallbacks=()):
    """``cfg`` whose reviewers, whichever the round chooses, are of ``kind``, with the
    ``fallbacks`` models, and whose implementer is of another kind, so that they stay
    independent of it."""
    agents_ = dict(cfg.agents)
    for key in cfg.reviewers:
        agents_[key] = dataclasses.replace(agents_[key], kind=kind, fallback_models=fallbacks)
    agents_[cfg.implementer] = dataclasses.replace(
        agents_[cfg.implementer], kind='agy' if kind != 'agy' else 'codex')
    return dataclasses.replace(cfg, agents=agents_)


class ReviewWS(VisualWS):
    """A VisualWS whose review copies are real directories."""

    def review_copy(self, path, key=None):
        name = f'{Path(path).name}-review'
        copy = self.root / name
        copy.mkdir(parents=True, exist_ok=True)
        return name, copy


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = Repo(self.tmp / 'repo')
        self.base = self.repo.commit(REFERENCE_FILES)
        self.lines = []

    def make(self, runner, kind='claude', refs=SCREENSHOTS, head=HEAD, ci=True, fallbacks=()):
        cfg = with_reviewer(dataclasses.replace(CFG, visual_references=refs), kind, fallbacks)
        self.gh = IssueGH()
        self.ws = ReviewWS(self.repo, self.tmp / 'wt', head)
        (self.tmp / 'wt').mkdir(exist_ok=True)
        if ci:
            self.publish(head, run_id=7, artifact_id=70)
        return Dispatcher(cfg, self.gh, self.ws, runner, log=self.lines.append)

    def publish(self, head, run_id, artifact_id, data=None):
        """The CI of ``head``: a successful run with its artifact of screenshots."""
        self.gh.head_runs = {**self.gh.head_runs, (WORKFLOW, head): [run(run_id, head)]}
        self.gh.artifacts = {**self.gh.artifacts, run_id: [artifact(artifact_id, run_id, head)]}
        self.gh.archives = {**self.gh.archives, artifact_id: data if data is not None else archive(
            manifest(head=head), files={'shots/home.png': png(f'home-{head[:1]}'),
                                        'shots/list.png': png(f'list-{head[:1]}')})}

    def pr(self, head=HEAD, recorded=True, **kw):
        p = pr(head=head, **kw)
        if recorded:
            p.meta['visual'] = visual.record(self.base, REFERENCES, ['home', 'list'])
        self.gh.labels[p.number] = set(p.labels)
        return p

    def record(self):
        """The record of the latest review devloop published."""
        return next(found for found in (markdown.read_marker(body, 'review')
                                        for _, body in reversed(self.gh.comments))
                    if found is not None)

    def test_claude_reviewer_reads_each_reference_beside_the_screenshot_of_the_head(self):
        runner = SeeingRunner(raw_review())
        self.make(runner)._do_review(self.pr())
        self.assertEqual(runner.seen, [{
            '01-home-reference.png': png('home-v1'), '01-home-head.png': png('home-a'),
            '02-list-reference.png': png('list-v1'), '02-list-head.png': png('list-a')}])
        self.assertEqual(runner.attached, [()])
        prompt = runner.calls[0][3]
        self.assertIn('## Visual comparison', prompt)
        self.assertIn('Look at each image with your tool for reading files.', prompt)
        self.assertIn('reference `.devloop-visual/01-home-reference.png`', prompt)
        self.assertIn('screenshot of the head `.devloop-visual/02-list-head.png`', prompt)
        self.assertIn(f'run 7 of `{WORKFLOW}`', prompt)
        self.assertIn('structural visual difference', prompt)
        self.assertIn('12. The visual comparison', prompt)
        self.assertEqual(self.gh.screenshot_reads, [('runs', WORKFLOW, HEAD), ('artifacts', 7),
                                                    ('zip', 70)])
        self.assertFalse((self.tmp / 'wt' / 'pr-100-review' / visual.TURN_DIR).exists())
        self.assertEqual(self.record()['non_blocking_findings'], [])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_codex_reviewer_gets_reference_and_screenshot_attached_in_order(self):
        runner = SeeingRunner(raw_review())
        self.make(runner, kind='codex')._do_review(self.pr())
        turn = self.tmp / 'wt' / 'pr-100-review' / visual.TURN_DIR
        self.assertEqual(runner.attached, [tuple(str(turn / n) for n in (
            '01-home-reference.png', '01-home-head.png', '02-list-reference.png',
            '02-list-head.png'))])
        self.assertIn('the reference of each view before its screenshot', runner.calls[0][3])

    def test_an_agent_without_images_skips_the_comparison_with_a_log_line(self):
        runner = SeeingRunner(raw_review())
        self.make(runner, kind='agy')._do_review(self.pr())
        self.assertEqual(runner.seen, [None])
        self.assertNotIn('## Visual comparison', runner.calls[0][3])
        self.assertTrue(any('the visual comparison is skipped: the CLI agy takes no images'
                            in line for line in self.lines))
        self.assertEqual(self.record()['verdict'], 'approve')  # the turn did not fail
        self.assertEqual(self.record()['non_blocking_findings'], [])

    def assert_skipped(self, runner, why):
        """The review ran without images, its prompt says why, and its record has devloop's
        non-blocking note; the verdict and the labels are the reviewer's."""
        self.assertEqual(runner.seen, [None])
        prompt = runner.calls[0][3]
        self.assertIn('devloop could not give you their comparison', prompt)
        self.assertRegex(prompt, why)
        (note,) = self.record()['non_blocking_findings']
        self.assertEqual(note['title'], visualci.TEXTS.texts(CFG.language)('title'))
        self.assertRegex(note['detail'], why)
        self.assertEqual(self.record()['blocking_findings'], [])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertTrue(any('the visual comparison is skipped' in line for line in self.lines))

    def test_screenshots_not_ready_while_the_ci_runs_are_a_non_blocking_note(self):
        runner = SeeingRunner(raw_review())
        d = self.make(runner, ci=False)
        self.gh.head_runs = {(WORKFLOW, HEAD): [run(7, status='in_progress', conclusion=None)]}
        d._do_review(self.pr())
        self.assert_skipped(runner, 'not ready yet')

    def test_missing_or_wrong_screenshots_are_a_non_blocking_note(self):
        cases = {
            'no run': (None, 'no run of `screenshots.yml`'),
            'no artifact': ('no-artifact', 'has no artifact'),
            'other commit': (archive(manifest(head=MERGE)), 'not of the head'),
            'symbolic link': (archive(manifest(), files={'shots/list.png': b'l'},
                                      links=[('shots/home.png', '/etc/passwd')]),
                              'symbolic link'),
            'outside': (archive(manifest(), extra=[('../x.png', b'x')]), 'outside'),
            'unreadable': ('gone', 'cannot be read'),
        }
        for name, (data, why) in cases.items():
            with self.subTest(name):
                self.lines.clear()
                runner = SeeingRunner(raw_review())
                d = self.make(runner, ci=data is not None and data != 'no-artifact')
                if data == 'no-artifact':
                    self.gh.head_runs = {(WORKFLOW, HEAD): [run(7)]}
                elif data == 'gone':
                    self.gh.archives = {}
                elif data is not None:
                    self.gh.archives = {70: data}
                d._do_review(self.pr())
                self.assert_skipped(runner, why)

    def test_images_the_cli_cannot_decode_never_reach_it(self):
        # The simulated codex CLI refuses an image it cannot decode, failing the turn.
        runner = DecodingRunner(raw_review())
        with self.assertRaisesRegex(agents.AgentError, 'Failed to decode'):
            bad = self.tmp / 'bad.png'
            bad.write_bytes(BROKEN['text'])
            runner.run(CFG.agent(CFG.reviewers[0]), 'review', 'p', 'review', self.tmp, 'l',
                       images=(str(bad),))
        # Screenshots that do not decode: the review runs without the comparison.
        for name in ('text', 'empty', 'truncated', 'not zlib', 'no pixels', 'short pixels'):
            with self.subTest(screenshots=name):
                self.lines.clear()
                runner = DecodingRunner(raw_review())
                d = self.make(runner, kind='codex')
                self.gh.archives = {70: archive(manifest(), files={
                    'shots/home.png': BROKEN[name], 'shots/list.png': BROKEN[name]})}
                d._do_review(self.pr())
                self.assertEqual(runner.attached, [()])
                self.assert_skipped(runner, 'its screenshot is not a valid PNG image')
        # A reference that does not decode: only the other view is compared.
        self.lines.clear()
        self.base = self.repo.commit({'home.png': png('home-v1'),
                                      'sub/list.png': BROKEN['truncated']})
        runner = DecodingRunner(raw_review())
        self.make(runner, kind='codex')._do_review(self.pr())
        turn = self.tmp / 'wt' / 'pr-100-review' / visual.TURN_DIR
        self.assertEqual(runner.attached, [tuple(str(turn / n) for n in (
            '01-home-reference.png', '01-home-head.png'))])
        (note,) = self.record()['non_blocking_findings']
        self.assertIn('`list`: its reference image is not a valid PNG image', note['detail'])
        self.assertEqual(self.record()['verdict'], 'approve')

    def test_images_the_cli_refuses_after_the_check_rerun_the_review_without_them(self):
        # An image devloop's check passes but the simulated codex CLI refuses all the same:
        # the turn runs again without the images, and the review has devloop's note.
        refused = agents.AgentError('Failed to decode attached image: unsupported')
        runner = SeeingRunner(refused, raw_review())
        self.make(runner, kind='codex')._do_review(self.pr())
        turn = self.tmp / 'wt' / 'pr-100-review' / visual.TURN_DIR
        self.assertEqual(runner.attached, [tuple(str(turn / n) for n in (
            '01-home-reference.png', '01-home-head.png', '02-list-reference.png',
            '02-list-head.png')), ()])
        self.assertEqual(runner.seen[1], None)
        self.assertIn('## Visual comparison', runner.calls[0][3])
        self.assertIn('devloop could not give you their comparison', runner.calls[1][3])
        self.assertNotIn('screenshot of the head `', runner.calls[1][3])
        (note,) = self.record()['non_blocking_findings']
        self.assertIn('the CLI codex of the reviewer failed with the images attached',
                      note['detail'])
        self.assertEqual(self.record()['verdict'], 'approve')
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertTrue(any('Failed to decode attached image' in line
                            and 'runs again without them' in line for line in self.lines))
        self.assertFalse(turn.exists())

    def test_images_the_fallback_model_refuses_rerun_the_review_without_them(self):
        # The model of the reviewer is unavailable, its fallback refuses the images: the
        # failure lists both models (ModelsUnavailable with last_failed), and the review runs
        # again without the images.
        fallbacks = (config.FallbackModel('other-model', 'Other', 'high'),)
        refused = agents.AgentError('Failed to decode attached image: unsupported')
        runner = SeeingRunner(agents.ModelUnavailable('quota', None, 'quota'), refused,
                              raw_review())
        self.make(runner, kind='codex', fallbacks=fallbacks)._do_review(self.pr())
        turn = self.tmp / 'wt' / 'pr-100-review' / visual.TURN_DIR
        images = tuple(str(turn / n) for n in ('01-home-reference.png', '01-home-head.png',
                                               '02-list-reference.png', '02-list-head.png'))
        self.assertEqual(runner.attached, [images, images, ()])
        self.assertIn('devloop could not give you their comparison', runner.calls[2][3])
        (note,) = self.record()['non_blocking_findings']
        self.assertIn('the CLI codex of the reviewer failed with the images attached',
                      note['detail'])
        self.assertEqual(self.record()['verdict'], 'approve')
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertTrue(any('runs again without them' in line for line in self.lines))
        # Every model of the chain unavailable: no refusal of the images, nothing runs again.
        self.lines.clear()
        runner = SeeingRunner(agents.ModelUnavailable('quota', None, 'quota'),
                              agents.ModelUnavailable('quota', None, 'quota'), raw_review())
        with self.assertRaisesRegex(agents.ModelsUnavailable, 'no model of') as caught:
            self.make(runner, kind='codex', fallbacks=fallbacks)._do_review(self.pr())
        self.assertFalse(caught.exception.last_failed)
        self.assertEqual(runner.attached, [images, images])
        self.assertFalse(any('runs again without them' in line for line in self.lines))

    def test_a_reviewer_refusing_images_twice_or_failing_otherwise_fails_as_before(self):
        cases = {
            # The second turn, without images, fails too: its failure is the review's.
            'twice': ('codex', [agents.AgentError('refused'), agents.AgentError('again')],
                      'again', 2),
            # A timeout is no refusal of the images: nothing runs again.
            'timeout': ('codex', [timeout()], 'timed out', 1),
            # A CLI that reads the images with its tool does not refuse them as attachments.
            'claude': ('claude', [agents.AgentError('broken')], 'broken', 1),
        }
        for name, (kind, outputs, error, calls) in cases.items():
            with self.subTest(name):
                runner = SeeingRunner(*outputs)
                with self.assertRaisesRegex(agents.AgentError, error):
                    self.make(runner, kind=kind)._do_review(self.pr())
                self.assertEqual(len(runner.calls), calls)

    def test_corrupted_compressed_data_is_a_non_blocking_note(self):
        # A valid central directory over a DEFLATE stream that does not decompress.
        runner = SeeingRunner(raw_review())
        d = self.make(runner)
        self.gh.archives = {70: corrupted(archive(manifest(), deflated=True), 'shots/home.png')}
        d._do_review(self.pr())
        self.assert_skipped(runner, 'cannot be extracted')

    def test_a_base_missing_from_the_repository_is_a_non_blocking_note(self):
        runner = SeeingRunner(raw_review())
        d = self.make(runner)
        p = self.pr()
        p.meta['visual'] = dict(p.meta['visual'], base='d' * 40)
        d._do_review(p)
        self.assert_skipped(runner, 'reference images cannot be read')

    def test_unreadable_or_missing_references_are_a_non_blocking_note(self):
        runner = SeeingRunner(raw_review())
        d = self.make(runner)
        p = self.pr()
        p.meta['visual'] = dict(p.meta['visual'], index='design/none.json')
        d._do_review(p)
        self.assert_skipped(runner, 'reference images cannot be read')
        self.assertEqual(getattr(self.gh, 'screenshot_reads', []), [])
        # A PR without the record whose issue declares views: no reference to compare with.
        self.lines.clear()
        runner = SeeingRunner(raw_review())
        self.make(runner)._do_review(self.pr(recorded=False))
        self.assert_skipped(runner, 'no valid visual reference')

    def test_some_views_left_out_get_a_partial_note(self):
        runner = SeeingRunner(raw_review())
        d = self.make(runner)
        self.gh.archives = {70: archive(manifest(views=(('home', 1280, 720, 'shots/home.png'),
                                                        ('list', 1280, 720,
                                                         'shots/list.png'))))}
        d._do_review(self.pr())
        self.assertEqual(sorted(runner.seen[0]), ['01-home-head.png', '01-home-reference.png'])
        self.assertIn('devloop could not compare these views', runner.calls[0][3])
        (note,) = self.record()['non_blocking_findings']
        self.assertIn('`list`: its screenshot is 1280x720', note['detail'])
        self.assertIn(visualci.TEXTS.texts(CFG.language)('some'), note['detail'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_off_without_the_ci_keys_or_without_views(self):
        runner = SeeingRunner(raw_review())
        self.make(runner, refs=REFERENCES)._do_review(self.pr())
        self.assertNotIn('## Visual comparison', runner.calls[0][3])
        self.assertEqual(getattr(self.gh, 'screenshot_reads', []), [])
        self.assertEqual(self.ws.reads, 0)
        runner = SeeingRunner(raw_review())
        d = self.make(runner)
        self.gh.body = 'Do the thing.'
        d._do_review(self.pr(recorded=False))
        self.assertNotIn('## Visual comparison', runner.calls[0][3])
        self.assertEqual(getattr(self.gh, 'screenshot_reads', []), [])
        self.assertEqual(self.record()['non_blocking_findings'], [])

    def test_a_structural_difference_blocks_and_follows_the_rounds_on_the_new_head(self):
        # Round 1 on the head: the reviewer reports a structural difference, which blocks.
        difference = finding(title='Visual structural difference: list', file='', line=0,
                             evidence='the reference has a filter bar above the table; the '
                                      'screenshot of the head has none')
        runner = SeeingRunner(raw_review('request_changes', [difference]))
        d = self.make(runner)
        d._do_review(self.pr())
        first = self.record()
        self.assertEqual(first['verdict'], 'request_changes')
        self.assertEqual([f['title'] for f in first['blocking_findings']],
                         ['Visual structural difference: list'])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        # The fix moved the head (as a sync would): the next review acquires the screenshots
        # of the new head, never those of the old one, and judges the finding again.
        round1 = norm(raw_review('request_changes', [difference]))
        self.publish(SHA2, run_id=8, artifact_id=80)
        self.ws._head = self.gh.head = SHA2
        self.gh.screenshot_reads = []
        runner.outputs = [raw_review(previous=[{'id': round1['blocking_findings'][0]['key'],
                                                'status': 'resolved',
                                                'note': 'the filter bar is there'}])]
        # The fixer, the implementer of this configuration, is not of the reviewers' kind.
        fixer = policy.agent_profile(d.cfg.agent(d.cfg.implementer), None, 'write')
        d._do_review(self.pr(head=SHA2, reviews=[round1], fixes=[
            {'round': 1, 'head_sha': SHA2, 'responses': [], 'profile': fixer}]))
        self.assertEqual(self.gh.screenshot_reads, [('runs', WORKFLOW, SHA2), ('artifacts', 8),
                                                    ('zip', 80)])
        self.assertEqual(runner.seen[1]['02-list-head.png'], png('list-b'))
        prompt = runner.calls[1][3]
        self.assertIn('Visual structural difference: list', prompt)  # among the previous
        self.assertIn(f'screenshot of the head `{SHA2[:12]}`', prompt)
        second = self.record()
        self.assertEqual(second['verdict'], 'approve')
        self.assertEqual([p['status'] for p in second['previous_findings']], ['resolved'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_screenshots_of_the_old_head_are_not_taken_for_the_new_one(self):
        # After a sync the head moved, and the CI of the new head has not run yet: the run of
        # the old head is never taken, even when an answer lists it.
        runner = SeeingRunner(raw_review())
        d = self.make(runner, head=SHA2, ci=False)
        self.gh.head = SHA2
        self.publish(HEAD, run_id=7, artifact_id=70)
        self.gh.head_runs = {**self.gh.head_runs, (WORKFLOW, SHA2): [run(7, HEAD)]}
        d._do_review(self.pr(head=SHA2))
        self.assertEqual(self.gh.screenshot_reads, [('runs', WORKFLOW, SHA2)])
        self.assert_skipped(runner, 'no run of')


if __name__ == '__main__':
    unittest.main()
