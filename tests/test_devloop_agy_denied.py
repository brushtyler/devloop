"""devloop: an agy model that runs a denied command (#319): a targeted retry, then the next
fallback model, remembered for ``denied_cooldown_hours``, or an escalation naming the command
and the model."""

import json
import tempfile
import unittest
from pathlib import Path

from devloop import agents, config, markdown, policy, report, unavailability
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.planning import Action, Snapshot
from helpers.devloop_fakes import FakeGH
from test_devloop import CFG, FakeWS, pr
from test_devloop_agy_permissions import (COMMAND_RULES, DENIED, DENIED_ENVELOPE, JETSKI,
                                          NO_FALLBACK, SequenceCLI, block_commands)
from test_devloop_fallback import NEON, HYDROGEN, RETIRED, FakeCLI, with_agent

MODEL_UNAVAILABLE = RETIRED['not recognized as a known model']
from test_devloop_fallback_memory import T0, Clock

HELIUM = 'gemini-4-helium-high'
# A denied action whose arguments carry the command line, as a later agy may report it.
COMMAND_ENVELOPE = json.dumps({'status': 'SUCCESS', 'response': '', 'denied_actions': [
    {'action': 'command', 'display_name': 'Bash',
     'args': {'command': 'grep -rn denied /home/op/project/devloop'}}]})
COMMAND = 'grep -rn denied …/devloop'  # its absolute path reduced to the last segment
NOTE = '\n\n## Denied in the previous attempt\n'


def two_fallbacks(**table):
    """agy with Hydrogen and then Helium as fallback models."""
    return config.parse_config(with_agent('agy', fallback_models=[
        {'model': HYDROGEN, 'model_label': 'Gemini 4 Hydrogen'},
        {'model': HELIUM, 'model_label': 'Gemini 4 Helium'}], **table))


def retry_note(prompt):
    """The ``## Denied in the previous attempt`` block of ``prompt``, up to the command block."""
    start = prompt.index(NOTE)
    return prompt[start:prompt.index('\n\n## Shell commands\n', start)]


class DeniedCommandTests(unittest.TestCase):
    def test_the_command_is_read_from_the_last_denied_action(self):
        self.assertEqual(agents.denied_command('agy', COMMAND_ENVELOPE), COMMAND)
        listed = json.dumps({'denied_actions': [{'action': 'command', 'command': 'ls'},
                                                {'action': 'command',
                                                 'command_line': ['cat', 'x.log']}]})
        self.assertEqual(agents.denied_command('agy', listed), 'cat x.log')
        # agy 1.5 reports no command line: nothing is made up.
        for out in (DENIED_ENVELOPE, '{"denied_actions":[]}', 'not json', '[1]', ''):
            self.assertIsNone(agents.denied_command('agy', out))
        self.assertIsNone(agents.denied_command('claude', COMMAND_ENVELOPE))

    def test_the_runner_attaches_it_to_the_denial(self):
        for out, command in ((COMMAND_ENVELOPE, COMMAND), (DENIED_ENVELOPE, None)):
            cli = FakeCLI(gemini_4_neon_high=(0, out, JETSKI))
            with tempfile.TemporaryDirectory() as tmp, \
                    self.assertRaises(agents.PermissionDenied) as ctx:
                agents.AgentRunner(tmp, 10, run=cli).run(CFG.agent('agy'), 'review', 'p',
                                                         'review', tmp, 'pr-1')
            self.assertEqual((ctx.exception.permission, ctx.exception.command),
                             ('command', command))
        self.assertEqual(ctx.exception.denied(),
                         f'command not reported by agy (action: {DENIED[1:-1]})')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / 'state'
        self.clock = Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def memory(self):
        return unavailability.Memory(self.state, clock=self.clock)

    def review(self, cli, cfg=CFG):
        """One tick reviewing a PR whose reviewer is agy, by a new dispatcher (a restart).
        Returns the first comment, the review or the escalation."""
        self.gh, self.logs = FakeGH(), []
        runner = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli, clock=self.clock)
        d = Dispatcher(cfg, self.gh, FakeWS(), runner, log=self.logs.append,
                       memory=self.memory())
        p = pr()
        p.meta['reviewer'] = 'agy'
        self.gh.labels[100] = set(p.labels)
        d.snapshot = lambda: Snapshot([p], [], [])
        self.assertEqual(d.tick(), [Action('review', 100)])
        return self.gh.comments[0][1]

    def records(self, cli, cfg=CFG):
        """The ledger records of the turns of one review tick, as last written, and the log."""
        self.gh, self.logs = FakeGH(), []
        self.gh.with_ids = True
        runner = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli, clock=self.clock)
        d = Dispatcher(cfg, self.gh, FakeWS(), runner, log=self.logs.append,
                       memory=self.memory(), ledger=Ledger(self.gh))
        p = pr()
        p.meta['reviewer'] = 'agy'
        self.gh.labels[100] = set(p.labels)
        d.snapshot = lambda: Snapshot([p], [], [])
        self.assertEqual(d.tick(), [Action('review', 100)])
        turns = []
        for _, body in self.gh.comments:  # a review turn is a section of its round's register
            record = markdown.read_marker(body, 'ledger') or {}
            turns += [(r, body) for r in [record, *record.get('records', ())]
                      if r.get('type') == 'turn']
        return turns, '\n'.join(self.logs)


class TurnEffortTests(Base):
    """#763: agy gets no --effort; its turn records the model by its name and the level its id
    ends with apart, and no effort for an id without one, whose level devloop does not know."""

    def test_the_record_holds_the_name_and_the_level_of_the_model_that_ran(self):
        # The primary as a name with its effort, a fallback likewise, one whose id ends with no
        # level and that sets no effort. The first two are out of quota, the last answers.
        plain = 'gemini-pro-orchestrator'
        cfg = config.parse_config(with_agent('agy', model='gemini-4-neon', effort='high',
                                             fallback_models=[
            {'model': 'gemini-4-hydrogen', 'effort': 'xhigh', 'model_label': 'Gemini 4 Hydrogen',
             'provider': 'google'},
            {'model': plain, 'model_label': 'Orchestrator', 'provider': 'google'}]))
        cli = FakeCLI(gemini_4_neon_high=(1, '', MODEL_UNAVAILABLE),
                      gemini_4_hydrogen_xhigh=(1, '', MODEL_UNAVAILABLE))
        turns, _ = self.records(cli, cfg)
        self.assertEqual([(r['model'], r['effort'], r['fallback_for'], r['outcome'])
                          for r, _ in turns],
                         [('gemini-4-neon', 'high', None, 'unavailable'),
                          ('gemini-4-hydrogen', 'xhigh', 'gemini-4-neon', 'unavailable'),
                          (plain, None, 'gemini-4-neon', 'success')])
        # The CLI gets the whole id, never --effort.
        self.assertEqual(cli.models(), [NEON, 'gemini-4-hydrogen-xhigh', plain])


class DeniedRecordTests(Base):
    """The command agy reports as denied reaches the dispatcher's log and the turn's ledger
    record (#479); without it neither makes one up."""

    def test_the_denied_command_is_in_the_record_and_in_the_log(self):
        cli = SequenceCLI(gemini_4_neon_high=[(0, COMMAND_ENVELOPE, JETSKI)])
        turns, log = self.records(cli)
        self.assertEqual([r['outcome'] for r, _ in turns], ['failure', 'success'])
        denied, body = turns[0]
        self.assertEqual((denied['denied_command'], denied['denied_permission']),
                         (COMMAND, 'command'))
        self.assertIn(f'- **Comando negato (riportato da agy):** ` {COMMAND} `', body)
        self.assertNotIn('denied_command', turns[1][0])  # the retry was not denied
        self.assertNotIn('denied_permission', turns[1][0])
        target = agents.denied_target('agy', COMMAND_ENVELOPE)
        self.assertIn(f'agy: model {NEON} denied the "command" permission (command '
                      f'`{COMMAND}`, outside the allowed prefixes; {target}); retrying once', log)

    def test_without_the_command_nothing_is_made_up(self):
        cli = SequenceCLI(gemini_4_neon_high=[(0, DENIED_ENVELOPE, JETSKI)])
        turns, log = self.records(cli)
        self.assertEqual([r['outcome'] for r, _ in turns], ['failure', 'success'])
        self.assertNotIn('denied_command', turns[0][0])
        self.assertNotIn('Comando negato', turns[0][1])
        # The denial is still recorded, for the daily summary to count it.
        self.assertEqual(turns[0][0]['denied_permission'], 'command')
        # The log says so in words (#836): agy 1.5 names the action, not the command line.
        self.assertIn(f'agy: model {NEON} denied the "command" permission (command not '
                      f'reported by agy; {DENIED[1:-1]}); retrying once', log)

    def test_the_daily_summary_counts_the_denials_per_model(self):
        # Issue #479, point 3: Neon denied twice (the second time without the command), then
        # Hydrogen once, then Hydrogen succeeds; the summary of the day counts three denials, two
        # for Neon and one for Hydrogen, and the turns stay in the actions as failures.
        cli = SequenceCLI(gemini_4_neon_high=[(0, COMMAND_ENVELOPE, JETSKI),
                                              (0, DENIED_ENVELOPE, JETSKI)],
                          gemini_4_hydrogen_high=[(0, DENIED_ENVELOPE, JETSKI)])
        turns, _ = self.records(cli)
        # The records name agy's models without the level their ids end with (#763).
        neon, hydrogen = 'gemini-4-neon', 'gemini-4-hydrogen'
        self.assertEqual([(r['model'], r['effort'], r['outcome']) for r, _ in turns],
                         [(neon, 'high', 'failure'), (neon, 'high', 'failure'),
                          (hydrogen, 'high', 'failure'), (hydrogen, 'high', 'success')])
        day = turns[0][0]['started_at'][:10]
        out = report.Summary(day, 'Italian')
        for record, _ in turns:
            report.Records._ledger(out, day, 100, record, None)
        self.assertEqual(out.denied, {neon: 2, hydrogen: 1})
        self.assertIn(f'- Permessi negati per modello: 3 (`{hydrogen}`: 1, `{neon}`: 2)',
                      report.render(out))


def envelope(command):
    """An agy envelope whose denied action carries ``command``, as a later agy may report it."""
    return json.dumps({'status': 'SUCCESS', 'response': '', 'denied_actions': [
        {'action': 'command', 'display_name': 'Bash', 'args': {'command': command}}]})


class DeniedClassTests(Base):
    """#836: the log says how the denied command reads against the prefixes of ``--settings``:
    outside them (the prompt is not followed), or starting with one (the list, or agy, is at
    fault); with no command reported, it says that agy reported none."""

    def test_the_class_of_a_command(self):
        agy = CFG.agent('agy')
        self.assertEqual(agents.denied_class(agy, 'review', 'ls -la'),
                         'outside the allowed prefixes')
        self.assertEqual(agents.denied_class(agy, 'review', 'python3 -m unittest -q tests'),
                         'starts with an allowed prefix')
        self.assertEqual(agents.denied_class(agy, 'review', 'git diff main | head'),
                         'starts with an allowed prefix, chained with other commands')
        self.assertEqual(agents.denied_class(agy, 'review', 'python3 -m unittestx'),
                         'outside the allowed prefixes')  # word by word, as the settings
        for command in (None, ''):
            self.assertEqual(agents.denied_class(agy, 'review', command), '')
        self.assertEqual(agents.denied_class(CFG.agent('codex'), 'review', 'ls'), '')

    def test_the_prefix_is_read_on_the_first_command_of_the_line(self):
        # The line is split into its commands first: an operator with no space before it does
        # not hide an allowed prefix, and a newline does not join two words into one.
        agy = CFG.agent('agy')
        chained = 'starts with an allowed prefix, chained with other commands'
        for command, kind in (('git diff; ls', chained),
                              ('git diff|head', chained),
                              ('git diff&&cat x.log', chained),
                              ('python3 -m unittest -q tests;echo ok', chained),
                              ('git\ndiff', 'outside the allowed prefixes'),
                              ('ls; git diff', 'outside the allowed prefixes'),
                              (';', 'outside the allowed prefixes')):
            with self.subTest(command=command):
                self.assertEqual(agents.denied_class(agy, 'review', command), kind)

    def test_the_log_classifies_the_command_of_a_fake_agy(self):
        allowed = 'python3 -m unittest discover -s tests -p test_x.py'
        cases = ((allowed, 'starts with an allowed prefix'),
                 ('git diff main && cat x.log',
                  'starts with an allowed prefix, chained with other commands'),
                 ('cat x.log', 'outside the allowed prefixes'))
        for command, kind in cases:
            with self.subTest(command=command):
                out = envelope(command)
                cli = SequenceCLI(gemini_4_neon_high=[(0, out, JETSKI)])
                turns, log = self.records(cli)
                self.assertEqual(turns[0][0]['denied_command'], command)
                self.assertIn(f'agy: model {NEON} denied the "command" permission (command '
                              f'`{command}`, {kind}; {agents.denied_target("agy", out)}); '
                              'retrying once', log)

    def test_the_class_is_read_on_the_whole_command(self):
        # The command of the log is on one line and cut to COMMAND_WIDTH: the class is read
        # before that, so a newline, or a chain past the cut, still counts as a chain.
        long = 'git diff -- ' + 'x' * 220
        cases = (('git diff\ncat x.log', 'git diff cat x.log'),
                 (f'{long} && cat x.log', agents._cut(f'{long} && cat x.log',
                                                      agents.COMMAND_WIDTH)))
        for command, shown in cases:
            with self.subTest(command=command):
                self.assertNotIn('&&', shown)
                out = envelope(command)
                cli = SequenceCLI(gemini_4_neon_high=[(0, out, JETSKI)])
                turns, log = self.records(cli)
                self.assertEqual(turns[0][0]['denied_command'], shown)
                self.assertIn(f'agy: model {NEON} denied the "command" permission (command '
                              f'`{shown}`, starts with an allowed prefix, chained with other '
                              f'commands; {agents.denied_target("agy", out)}); retrying once',
                              log)

    def test_the_class_is_of_the_mode_of_the_turn(self):
        # A prefix of the review turns only: outside the list of a turn that writes.
        agy = config.parse_config(with_agent('agy', review_commands=['git diff'],
                                             write_commands=['python3 -m unittest'])
                                  ).agent('agy')
        self.assertEqual(agents.denied_class(agy, 'review', 'git diff'),
                         'starts with an allowed prefix')
        self.assertEqual(agents.denied_class(agy, 'write', 'git diff'),
                         'outside the allowed prefixes')


class RetryPromptTests(Base):
    """The retry is told what was denied and which prefixes it may run (#319)."""

    def test_the_retry_names_the_denied_command_and_the_allowed_prefixes(self):
        cli = SequenceCLI(gemini_4_neon_high=[(0, COMMAND_ENVELOPE, JETSKI)])
        self.review(cli)
        self.assertEqual(cli.models(), [NEON, NEON])
        self.assertNotIn(NOTE, cli.calls[0][1])
        note = retry_note(cli.calls[1][1])
        self.assertIn(f'headless mode denied the `command` permission (command `{COMMAND}`)',
                      note)
        self.assertIn('Do not run it again. Use only shell commands that start with one of '
                      'these prefixes:', note)
        allowed = list(CFG.agent('agy').review_commands)
        self.assertEqual([line[3:-1] for line in note.splitlines() if line.startswith('- `')],
                         allowed)
        self.assertEqual(block_commands(cli.calls[1][1]), allowed)  # the same list as --settings
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_without_the_command_the_retry_says_so_and_still_lists_the_prefixes(self):
        cli = SequenceCLI(gemini_4_neon_high=[(0, DENIED_ENVELOPE, JETSKI)])
        self.review(cli)
        note = retry_note(cli.calls[1][1])
        self.assertIn('denied the `command` permission (command not reported by agy (action: '
                      f'{DENIED[1:-1]}))', note)
        self.assertIn('- `python3 -m unittest`\n', note)

    def test_the_retry_says_to_run_one_command_at_a_time(self):
        """#858: the note repeats the three rules after the prefixes, before the block."""
        cli = SequenceCLI(gemini_4_neon_high=[(0, COMMAND_ENVELOPE, JETSKI)])
        self.review(cli)
        note = retry_note(cli.calls[1][1])
        for rule in COMMAND_RULES:
            self.assertIn(rule, note)
        last = '- `' + CFG.agent('agy').review_commands[-1] + '`\n'
        self.assertGreater(note.index(COMMAND_RULES[0]), note.index(last))

    def test_a_mode_without_commands_says_none_may_run(self):
        agent = config.parse_config(with_agent('agy', review_commands=[])).agent('agy')
        denial = agents.PermissionDenied('x', permission='command')
        note = agents.denied_retry_note(agent, 'review', denial)
        self.assertIn('Run no shell command in this turn.', note)
        self.assertNotIn('- `', note)
        self.assertNotIn(COMMAND_RULES[0], note)


class NextFallbackTests(Base):
    """A model denied twice leaves the turn to the next fallback, and is remembered (#319)."""

    def test_the_configured_cooldown_defaults_to_six_hours_and_is_validated(self):
        self.assertEqual(CFG.agent('agy').denied_cooldown_hours, 6)
        self.assertEqual(two_fallbacks(denied_cooldown_hours=2).agent('agy')
                         .denied_cooldown_hours, 2)
        for value in (0, -1, '6', True, 1.5):
            with self.subTest(value), self.assertRaises(config.ConfigError):
                config.parse_config(with_agent('agy', denied_cooldown_hours=value))
        self.assertIn('denied_cooldown_hours', config.OVERLAY_KEYS['agents']['*'])
        self.assertIn('# denied_cooldown_hours = 6', config.DEFAULT_CONFIG.read_text())

    def test_a_second_denial_moves_to_the_next_fallback_and_remembers_the_model(self):
        cfg = two_fallbacks(denied_cooldown_hours=2)
        cli = FakeCLI(gemini_4_neon_high=(1, '', MODEL_UNAVAILABLE),
                      gemini_4_hydrogen_high=(0, COMMAND_ENVELOPE, JETSKI))
        body = self.review(cli, cfg)
        self.assertEqual(cli.models(), [NEON, HYDROGEN, HYDROGEN, HELIUM])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(markdown.read_marker(body, 'review')['profile']['model'],
                         policy.model_name('agy', HELIUM))
        self.assertIn('Previous attempt on another model', cli.calls[3][1])
        self.assertNotIn(NOTE, cli.calls[3][1])  # the note is for the denied model only
        until = unavailability.iso(T0 + 2 * 3600)
        log = '\n'.join(self.logs)
        self.assertIn(f'agy: model {HYDROGEN} denied twice; trying {HELIUM}; skipped until '
                      f'{until}', log)
        entry = self.memory().active('agy', HYDROGEN)
        self.assertEqual(entry['until'], until)
        self.assertEqual(entry['reason'],
                         f'permission `command` denied twice (command `{COMMAND}`)')

        # Within the period the next turns skip it, without running it.
        self.clock.now = T0 + 1800
        cli = FakeCLI()
        record = markdown.read_marker(self.review(cli, cfg), 'review')
        self.assertEqual(cli.models(), [HELIUM])
        self.assertIn(f'agy: model {HYDROGEN} skipped: unavailable until {until} (permission '
                      '`command` denied twice', '\n'.join(self.logs))
        self.assertEqual([s['model'] for s in record['skipped_models']], [NEON, HYDROGEN])

        # Once it has passed, the model is tried again.
        self.clock.now = T0 + 2 * 3600
        cli = FakeCLI(gemini_4_neon_high=(1, '', MODEL_UNAVAILABLE))
        self.review(cli, cfg)
        self.assertEqual(cli.models(), [NEON, HYDROGEN])
        self.assertIsNone(self.memory().active('agy', HYDROGEN))

    def test_the_configured_model_denied_twice_moves_to_its_fallback(self):
        cli = FakeCLI(gemini_4_neon_high=(0, DENIED_ENVELOPE, JETSKI))
        self.review(cli)  # the default configuration: six hours
        self.assertEqual(cli.models(), [NEON, NEON, HYDROGEN])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(self.memory().active('agy', NEON)['until'],
                         unavailability.iso(T0 + 6 * 3600))


class EscalationTests(Base):
    """Without another model the escalation stays a ``tool_failure``, naming the command and the
    model (#319)."""

    def test_the_last_fallback_escalates_naming_the_model_and_the_command(self):
        cli = FakeCLI(gemini_4_neon_high=(1, '', MODEL_UNAVAILABLE),
                      gemini_4_hydrogen_high=(0, COMMAND_ENVELOPE, JETSKI))
        body = self.review(cli)
        self.assertEqual(cli.models(), [NEON, HYDROGEN, HYDROGEN])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        self.assertEqual(markdown.read_marker(body, 'notice')['class'], 'tool_failure')
        self.assertIn('the last model tried for `agy` failed', body)
        self.assertIn(f'permission `command` denied again after one retry; model `{HYDROGEN}`; '
                      f'command `{COMMAND}`', body)
        # The last model is not remembered: nothing would be left to run.
        self.assertIsNone(self.memory().active('agy', HYDROGEN))

    def test_without_the_command_the_escalation_says_so(self):
        cli = FakeCLI(gemini_4_neon_high=(0, DENIED_ENVELOPE, JETSKI))
        body = self.review(cli, NO_FALLBACK)
        self.assertEqual(cli.models(), [NEON, NEON])
        self.assertEqual(markdown.read_marker(body, 'notice')['class'], 'tool_failure')
        self.assertIn(f'permission `command` denied again after one retry; model `{NEON}`; '
                      f'command not reported by agy (action: {DENIED[1:-1]})', body)


if __name__ == '__main__':
    unittest.main()
