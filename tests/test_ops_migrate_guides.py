"""ops/host/migrate.md, its guides of migration (#1018, split from tests/test_ops.py, #977): R3 on
an active host, the paths of devloop and the instance devloop@devloop, the move of the key_dir,
the steps as root, and the users of the roles per set of apps.

The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import inspect
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path

from devloop import agentuser
from helpers.ops import (BASH, DEVLOOP_KEYS, ME, OPS, PREFIX, ROOT, SUPERVISOR_KEYS,
                         OpsTestCase)


class R3MigrationGuideTests(unittest.TestCase):
    """ops/host/migrate.md, "Migrazione di R3 su un host attivo" (#452): the order, the user, the
    complete commands of check-equivalence.py and its exit codes. Every path it cites exists: a
    path of the repository in the repository, a path of the host among those the code uses."""

    HEADING = '## Migrazione di R3 su un host attivo'
    ANCHOR = 'host/migrate.md#migrazione-di-r3-su-un-host-attivo'
    STATE = '/home/devloop/ssdlc/.ssdlc/devloop/'   # devloop's state_dir
    CLONE = '/home/devloop/ssdlc/'                  # devloop's clone: a checkout of this repo
    UPDATED = '<tmp>/r3/'                           # the updated checkout, under a placeholder
    OPERATOR = '<checkout>'                         # the operator's checkout: its placeholder
    SAVED = 'config.local.toml.prima-r3'            # the overlay of before, made by step 2
    SCRIPT = ROOT / 'ops/host/devloop/check-equivalence.py'
    # A path of the host: absolute, or under a placeholder of the top of migrate.md (#835).
    HOST_PATH = re.compile(r'(?:(?<![\w.-])/(?:home|root|tmp|etc|usr|var|run)'
                           r'|<(?:checkout|lavoro|tmp)>)(?:/[\w.-]+)*')
    REPO_PATH = re.compile(r'`((?:ops|scripts|docs|devloop|tests)/[\w./-]*[\w])`')

    def section(self):
        text = (OPS / 'host/migrate.md').read_text(encoding='utf-8')
        start = text.index(self.HEADING)
        end = text.find('\n## ', start + 1)
        return text[start:] if end < 0 else text[start:end]

    def blocks(self):
        """The shell blocks of the section, each with its continuation lines joined."""
        found = re.findall(r'```bash\n(.*?)```', self.section(), re.S)
        return ['\n'.join(line.strip() for line in re.sub(r'\\\n\s*', '', block).splitlines())
                for block in found]

    def check_command(self):
        commands = [line for block in self.blocks() for line in block.splitlines()
                    if 'check-equivalence.py' in line]
        self.assertEqual(len(commands), 1, commands)
        return shlex.split(commands[0])

    def test_the_ops_guide_links_the_section(self):
        self.assertIn(self.HEADING, (OPS / 'host/migrate.md').read_text(encoding='utf-8'))
        self.assertIn(f'({self.ANCHOR})', (OPS / 'README.md').read_text(encoding='utf-8'))

    def test_the_repository_paths_it_cites_exist(self):
        section = self.section()
        cited = set(self.REPO_PATH.findall(section))
        for link in re.findall(r'\]\(([^)#\s]+)(?:#[^)]*)?\)', section):
            if '://' not in link:
                cited.add(os.path.relpath((OPS / 'host' / link).resolve(), ROOT))
        for path in self.HOST_PATH.findall(section):
            if (path + '/').startswith(self.STATE):
                continue  # the state_dir: the test below
            for checkout in (self.UPDATED, self.CLONE):
                if path.startswith(checkout):
                    cited.add(path[len(checkout):])
        self.assertIn('ops/host/devloop/check-equivalence.py', cited)
        self.assertIn('ops/host/devloop/project.toml', cited)
        self.assertIn('ops/host/devloop/overlay.toml', cited)
        self.assertIn('scripts/devloop-pinned', cited)
        for path in sorted(cited):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists(), path)

    def test_the_host_paths_it_cites_are_those_the_code_uses(self):
        # The state_dir of the installation, as at the top of migrate.md; in it, only the names
        # the launcher and pin read, and the copy of the overlay that step 2 makes.
        self.assertIn('`.ssdlc/devloop`', (OPS / 'host/migrate.md').read_text(encoding='utf-8'))
        launcher = (ROOT / 'scripts/devloop-pinned').read_text(encoding='utf-8')
        names = {'current', 'config.local.toml', 'project.toml'}
        for name in names:
            self.assertIn(f"state / '{name}'", launcher)
        from devloop import pin
        self.assertEqual(pin.POINTER, 'current')
        self.assertEqual(pin.LOCAL_CONFIG, 'config.local.toml')
        names.add(self.SAVED)
        for path in set(self.HOST_PATH.findall(self.section())):
            with self.subTest(path=path):
                if path + '/' == self.STATE:
                    continue
                if path.startswith(self.STATE):
                    self.assertIn(path[len(self.STATE):], names)
                elif path.startswith(self.UPDATED) or path.startswith(self.CLONE):
                    continue  # checkouts of this repository: the test above
                else:  # the checkouts themselves (devloop's clone too)
                    self.assertIn(path, {self.UPDATED.rstrip('/'), self.CLONE.rstrip('/'),
                                         self.OPERATOR})
        saved = self.STATE + self.SAVED
        install = [line for block in self.blocks() for line in block.splitlines()
                   if line.startswith('test -e') or line.startswith('install ')]
        self.assertTrue(any(line.rstrip().endswith(saved) for line in install), install)

    def test_the_check_command_is_complete(self):
        argv = self.check_command()
        self.assertEqual(argv[:2],
                         ['python3', self.UPDATED + 'ops/host/devloop/check-equivalence.py'])
        flags = dict(zip(argv[2::2], argv[3::2]))
        self.assertEqual(len(argv[2:]), 2 * len(flags))
        self.assertEqual(flags, {
            '--before': self.STATE + 'current',
            '--before-local': self.STATE + self.SAVED,
            '--after': self.UPDATED.rstrip('/'),
            '--after-local': self.STATE + 'config.local.toml',
            '--after-project': self.STATE + 'project.toml',
        })
        source = self.SCRIPT.read_text(encoding='utf-8')
        declared = set(re.findall(r"add_argument\('(--[\w-]+)'", source))
        required = set(re.findall(r"add_argument\('(--[\w-]+)', required=True", source))
        self.assertLessEqual(set(flags), declared)
        self.assertLessEqual(required, set(flags))

    def commands(self):
        return [line for block in self.blocks() for line in block.splitlines()]

    def test_the_clone_is_updated_as_devloop_before_the_pin_and_the_restart(self):
        # #455: the launcher comes from devloop's clone, not from the pinned copy; an old clone
        # does not pass --project-config. Updated as devloop, before pin and restart; the clone
        # is in detached HEAD, so a checkout of origin/main, not a pull (#490).
        commands = self.commands()
        clone = self.CLONE.rstrip('/')
        fetch = f'sudo -u devloop -H git -C {clone} fetch origin'
        merge = f'sudo -u devloop -H git -C {clone} checkout --detach origin/main'
        self.assertIn(fetch, commands)
        self.assertIn(merge, commands)
        pins = [i for i, line in enumerate(commands) if line.endswith(' pin origin/main')]
        self.assertEqual(len(pins), 2, commands)
        self.assertLess(commands.index(fetch), commands.index(merge))
        self.assertLess(commands.index(merge), min(pins))
        section = ' '.join(self.section().split())
        step = section[section.index('6. **Clone di devloop, pin e riavvio.**'):]
        self.assertLess(step.index(merge), step.index('`sudo systemctl restart devloop`'))
        self.assertLess(step.index(merge), step.index('sudo systemctl start devloop'))
        self.assertIn("l'aggiornamento del clone di devloop del passo 6, poi `sudo systemctl "
                      'restart devloop`', section)
        # The launcher is the clone's: it passes --project-config, from the state_dir.
        launcher = (ROOT / 'scripts/devloop-pinned').read_text(encoding='utf-8')
        self.assertIn("ROOT = Path(__file__).resolve().parent.parent", launcher)
        self.assertIn("extra += ['--project-config', str(project)]", launcher)

    def test_the_pin_with_the_new_code_is_complete_and_says_when(self):
        # #455: when the copy in use precedes R3, the pin runs the updated clone's code with the
        # project file and the overlay; devloop-pinned would run the copy in use.
        lines = [line for line in self.commands() if ' -m devloop ' in line]
        self.assertEqual(len(lines), 1, lines)
        cd, command = lines[0].split(' && ')
        self.assertEqual(cd, 'cd ' + self.CLONE.rstrip('/'))
        argv = shlex.split(command)
        self.assertEqual(argv[:6], ['sudo', '-u', 'devloop', '-H', 'python3', '-m'])
        self.assertEqual(argv[6], 'devloop')
        self.assertEqual(argv[-2:], ['pin', 'origin/main'])
        options = argv[7:-2]
        flags = dict(zip(options[::2], options[1::2]))
        self.assertEqual(len(options), 2 * len(flags))
        self.assertEqual(flags, {'--project-config': self.STATE + 'project.toml',
                                 '--local-config': self.STATE + 'config.local.toml'})
        # The options and the subcommand are devloop's.
        source = (ROOT / 'devloop/__main__.py').read_text(encoding='utf-8')
        declared = set(re.findall(r"parser\.add_argument\('(--[\w-]+)'", source))
        self.assertLessEqual(set(flags), declared)
        self.assertIn("sub.add_parser('pin'", source)
        self.assertIn("pin_cmd.add_argument('ref'", source)
        section = ' '.join(self.section().split())
        for phrase in ('**Quando la copia in uso è precedente a R3**',
                       '`devloop-pinned pin` non basta perché il pin lo fa la copia in uso',
                       'Una copia precedente a R2 non passa il file di progetto',
                       "`config: missing 'test_cmd'`", 'I pin successivi tornano al launcher.',
                       'cambia il launcher (`scripts/devloop-pinned`) o ciò che il pin deve '
                       'passare alla copia nuova',
                       'di fare il pin con il codice nuovo, dal clone aggiornato'):
            self.assertIn(phrase, section)
        # R2 taught the pin to pass the project file to the check of the new copy.
        from devloop import pin
        import inspect
        self.assertIn('project', inspect.signature(pin.pin).parameters)
        self.assertIn('project', inspect.signature(pin.verify).parameters)

    def test_it_says_the_order_the_user_and_the_exit_codes(self):
        section = ' '.join(self.section().split())
        for phrase in ('### Ordine', '**prima** che devloop prenda la copia di R3',
                       '**Prima del merge della PR di R3**', '**Se il loop si è già fermato**',
                       'RestartPreventExitStatus=4', 'Tutti **come root**', 'Permission denied',
                       'legge e non scrive', 'sudo systemctl start devloop',
                       '**che cosa fare prima del merge**'):
            self.assertIn(phrase, section)
        for code in ('0', '1', '2'):
            self.assertIn(f'| {code} |', section)
        # The messages it quotes are those of the script and of devloop.
        script = self.SCRIPT.read_text(encoding='utf-8')
        self.assertIn('0 when there is none, 1 when there is\none, 2 when a side does not load',
                      script)
        for message in ('equivalent: ', 'difference(s): the migration is not equivalent',
                        'not an installation of devloop', 'the configuration does not load',
                        'not a file'):
            self.assertIn(message, section)
            self.assertIn(message, script)
        devloop = ''.join(path.read_text(encoding='utf-8')
                          for path in sorted((ROOT / 'devloop').glob('*.py')))
        for quoted, source in (('auto-pin of origin/main failed, the pinned copy is unchanged',
                                'failed, the pinned copy is unchanged: '),
                               ("config: missing 'test_cmd'", "config: missing 'test_cmd'"),
                               ('ALERT: 3 consecutive ticks failed', 'consecutive ticks failed')):
            self.assertIn(quoted, section)
            self.assertIn(source, devloop)


class DevloopPathsGuideTests(unittest.TestCase):
    """ops/host/migrate.md, "Percorsi devloop e istanza devloop@devloop (#563)": the step on the
    host that moves the clones and the state_dir to their names of devloop and turns the host
    into the instance devloop@devloop, with the order the pin needs, every point of the issue,
    the checks and the rollback."""

    HEADING = '## Percorsi devloop e istanza devloop@devloop (#563)'
    ANCHOR = 'host/migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563'
    OLD, NEW = '/home/devloop/ssdlc', '/home/devloop/devloop'
    OPERATOR = '<checkout>'
    COPIES = '<lavoro>/devloop-563-prima'   # the copies of before, under a placeholder (#835)

    def section(self):
        return RootStepsGuideTests().section(self.HEADING)

    def commands(self, text=None):
        return RootStepsGuideTests.commands(self.section() if text is None else text, inline=False)

    def rollback(self):
        section = self.section()
        return section[section.index('**Rollback.**'):]

    def index(self, commands, command):
        self.assertIn(command, commands)
        return commands.index(command)

    def test_the_guides_link_it_and_it_has_its_parts(self):
        # ADR 0009 Q16 (#790) moved the host-path migration history out of README.md.
        for path in ('ops/README.md', 'docs/devloop/guide.md',
                     'docs/devloop/reference.md', 'docs/adr/0007-da-ssdlc-a-devloop.md'):
            with self.subTest(path=path):
                self.assertIn('migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563',
                              (ROOT / path).read_text(encoding='utf-8'))
        section = ' '.join(self.section().split())
        for phrase in ('### Prima', '### Comandi', '**Rollback.**', '**L\'ordine.**',
                       '**Non cambiano:**', '**Il vecchio motore non si tocca:**',
                       '`host_step`', 'a loop fermo', 'come root'):
            self.assertIn(phrase, section)
        # The launcher's message names this section.
        launcher = (ROOT / 'scripts/devloop-pinned').read_text(encoding='utf-8')
        self.assertIn('section "Percorsi devloop e istanza devloop@devloop"', launcher)
        self.assertIn('Percorsi devloop e istanza devloop@devloop', self.HEADING)

    def test_everything_stops_first_and_the_pin_comes_before_the_move(self):
        commands = self.commands()
        stop = self.index(commands, 'systemctl stop devloop')
        for session in ('sudo -u supervisor -H tmux kill-session -t =devloop-supervisor',
                        'sudo -u coordinator -H tmux kill-session -t =devloop-coordinator',
                        'pgrep -u coordinator -af coordinator-wait.sh'):
            self.assertLess(stop, self.index(commands, session))
        # The pin with the state_dir of before, from the launcher of the clone not updated yet,
        # with the line of the state_dir of before at the top of the overlay for its time.
        line = 'printf \'state_dir = ".ssdlc/devloop"\\n\' | cat - config.local.toml > ' \
               f'{self.COPIES}/overlay-pin'
        fetch = self.index(commands, f'sudo -u devloop -H git -C {self.OLD} fetch origin')
        pin = self.index(commands, f'sudo -u devloop -H python3 {self.OLD}/scripts/devloop-pinned '
                                   'pin origin/main')
        self.assertLess(stop, self.index(commands, line))
        self.assertLess(self.index(commands, line), pin)
        self.assertLess(fetch, pin)
        self.assertIn('grep -x \'state_dir = ".devloop"\' '
                      f'{self.OLD}/.ssdlc/devloop/current/devloop/config.toml', commands)
        move = self.index(commands, f'mv {self.OLD} {self.NEW}')
        self.assertLess(pin, move)
        # The clone moves to origin/main, with the new launcher, only after the move; never
        # before the pin.
        detach = self.index(commands, f'sudo -u devloop -H git -C {self.NEW} checkout --detach '
                                      'origin/main')
        self.assertLess(move, detach)
        self.assertNotIn(f'sudo -u devloop -H git -C {self.OLD} checkout --detach origin/main',
                         commands[:move])
        # The line goes away after the move: the overlay is the one of before.
        remove = self.index(commands, 'grep -vx \'state_dir = ".ssdlc/devloop"\' config.local.toml'
                                      f' > {self.COPIES}/overlay-dopo')
        self.assertLess(move, remove)
        self.assertLess(remove, detach)
        self.assertIn(f'cmp config.local.toml {self.COPIES}/config.local.toml && echo uguale',
                      commands)
        # The new copy refuses the state_dir of before without the line, as the guide says.
        from devloop import __main__ as cli
        self.assertIn('is not {expected}', inspect.getsource(cli.check_project))
        self.assertIn('`project file: … is not …/.devloop/project.toml`',
                      ' '.join(self.section().split()))

    def test_the_moves_keep_owners_and_acls_and_are_checked_after(self):
        commands = self.commands()
        moves = [f'mv {self.OLD} {self.NEW}',
                 f'mv {self.NEW}/.ssdlc/devloop {self.NEW}/.devloop',
                 'mv /home/supervisor/ssdlc /home/supervisor/devloop',
                 'mv /home/coordinator/ssdlc /home/coordinator/devloop',
                 'mv /var/lib/devloop-coordination /var/lib/devloop-coordination-devloop']
        at = [self.index(commands, move) for move in moves]
        self.assertEqual(at, sorted(at))
        # Same filesystem: checked before, with stat; the ACLs checked after the moves.
        self.assertTrue(any(c.startswith("stat -c '%d %n' /home/devloop ") for c in commands))
        acl = self.index(commands, f'getfacl -p /home/devloop {self.NEW}/.devloop '
                                   f'{self.NEW}/.devloop/config.local.toml '
                                   f'{self.NEW}/.devloop/project.toml')
        self.assertLess(at[-1], acl)
        section = ' '.join(self.section().split())
        for entry in ('`user:supervisor:r--`', '`user:coordinator:r--`',
                      '`user:devloop-agent:---`', '`user:devloop-agent:--x`',
                      '`default:user:devloop-agent:---`', '`user:supervisor:--x`',
                      '`user:coordinator:--x`'):
            self.assertIn(entry, section)
        # The worktrees: listed before, repaired after the move when there are any.
        self.assertIn(f'sudo -u devloop -H git -C {self.NEW} worktree repair '
                      f'{self.NEW}/.devloop/worktrees/*', commands)
        self.assertLess(at[1], self.index(commands, f'sudo -u devloop -H git -C {self.NEW} '
                                                    'worktree list'))
        # The state_dir: the relative link and no absolute path in the state files.
        self.assertIn('readlink current', commands)
        self.assertTrue(any(c.startswith(f'grep -rlF {self.OLD} . --exclude-dir=worktrees')
                            for c in commands))
        self.assertIn('`pin-base.json`', section)
        # The keys do not move.
        self.assertNotRegex(self.section(), r'\bmv\b[^\n]*\.ghapps')
        self.assertIn('Le chiavi non si spostano.', section)

    def test_the_agent_users_clis_are_rewritten_by_root(self):
        commands = self.commands()
        path = '/home/devloop-agent/.gemini/antigravity-cli/settings.json'
        self.assertIn(f'f={path}', commands)
        self.assertIn(f'cat {self.COPIES}/agy-settings-dopo > "$f"', commands)
        self.assertIn(f'python3 -I -m json.tool {self.COPIES}/agy-settings-dopo > '
                      '/dev/null && echo json', commands)
        # A sealed file of the agent user (#438): root writes it, in place.
        self.assertIn('.gemini/antigravity-cli/settings.json', agentuser.CLI_SEALED)
        section = ' '.join(self.section().split())
        for phrase in ('`trustedWorkspaces`', 'lo riscrive root, al suo posto',
                       "l'utente degli agent non lo scrive",
                       'Le cache di agy (`~/.gemini/antigravity-cli/cache/`) e le sessioni non si '
                       'riscrivono'):
            self.assertIn(phrase, section)
        others = [c for c in commands if c.startswith(f'grep -lF {self.OLD} ')]
        self.assertEqual(len(others), 1, others)
        for name in ('/home/devloop-agent/.claude.json', '/home/devloop-agent/.codex/config.toml',
                     '/home/devloop/.codex/config.toml'):
            self.assertIn(name, others[0])

    def test_params_keep_the_users_and_the_key_dirs_with_project(self):
        # Imported here, not at the top: a test class in this module's namespace would run here
        # too, twice in the suite.
        from test_ops_setup_project import SetupProjectDryRunTests
        block = re.search(r"cat >> params\.env <<'EOF'\n(.*?)\n\s*EOF", self.section(), re.S)
        lines = [line.strip() for line in block.group(1).splitlines()]
        values = dict(line.split('=', 1) for line in lines if not line.startswith('#'))
        self.assertEqual(values, {
            'PROJECT': 'devloop', 'DEVLOOP_USER': 'devloop', 'AGENT_USER': 'devloop-agent',
            'SUPERVISOR_USER': 'supervisor', 'COORDINATOR_USER': 'coordinator',
            'SUPERVISOR_CLONE': '/home/supervisor/devloop',
            'DEVLOOP_KEY_DIR': '/home/devloop/.ghapps',
            'SUPERVISOR_KEY_DIR': '/home/supervisor/.ghapps',
            'COORDINATOR_KEY_DIR': '/home/coordinator/.ghapps'})
        # The same values as the example's, and those of the dry runs of the setup scripts.
        example = (OPS / 'params.env.example').read_text(encoding='utf-8')
        for name, value in values.items():
            # The key_dir (#966) and the user (#994) of the retired coordinator are in the
            # section of their time only.
            if name in ('COORDINATOR_KEY_DIR', 'COORDINATOR_USER'):
                self.assertNotIn(f'#   {name}=', example)
                continue
            self.assertIn(f'#   {name}={value}\n', example)
        self.assertEqual({k: v for k, v in values.items() if k.endswith('_USER')},
                         SetupProjectDryRunTests.HOST_USERS)
        # The values that must take the defaults of PROJECT go away first.
        removed = [c for c in self.commands() if c.startswith("sed -i -E '/^(PROJECT|")]
        self.assertEqual(len(removed), 1, removed)
        for name in ('DEVLOOP_CLONE', 'SUPERVISOR_CLONE', 'SERVICE_NAME', 'SUDOERS_FILE',
                     'AGENT_SUDOERS_FILE', 'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_OPS_DIR',
                     'COORDINATION_DIR', 'STATE_DIR'):
            self.assertIn(f'|{name}|' if name != 'STATE_DIR' else f'|{name})=', removed[0])

    def test_the_units_of_before_go_before_the_scripts_and_the_checks_follow(self):
        commands = self.commands()
        removals = ['rm /etc/systemd/system/devloop.service',
                    'rm -f /etc/sudoers.d/devloop-supervisor /etc/sudoers.d/devloop-agent '
                    '/etc/sudoers.d/devloop-coordinator',
                    'rm -rf /usr/local/lib/devloop-coordinator']
        last = max(self.index(commands, c) for c in removals)
        # Backed up first.
        self.assertLess(self.index(commands, 'cp -p /etc/systemd/system/devloop.service .'),
                        last)
        scripts = []
        for script in ('setup-devloop.sh', 'setup-agent-user.sh', 'setup-supervisor.sh',
                       'setup-coordinator.sh'):
            dry = self.index(commands, f'sudo bash {self.OPERATOR}/ops/host/{script} --dry-run')
            real = self.index(commands, f'sudo bash {self.OPERATOR}/ops/host/{script}')
            self.assertLess(last, dry)
            self.assertLess(dry, real)
            scripts.append(real)
        self.assertEqual(scripts, sorted(scripts))
        checks = [f'sudo bash {self.OPERATOR}/ops/host/check-host.sh',
                  f'sudo -u devloop -H python3 {self.NEW}/scripts/devloop-pinned apps',
                  f'sudo -u devloop -H python3 {self.NEW}/scripts/devloop-pinned tick --dry-run']
        for check in checks:
            self.assertLess(scripts[-1], self.index(commands, check))
        tokens = [c for c in commands if 'scripts/supervisor-token.py --state-dir '
                  f'{self.NEW}/.devloop' in c or 'scripts/coordinator-token.py --state-dir '
                  f'{self.NEW}/.devloop' in c]
        self.assertEqual(len(tokens), 2, tokens)
        start = self.index(commands, 'systemctl start devloop@devloop')
        self.assertLess(max(self.index(commands, c) for c in checks), start)
        for role in ('supervisor', 'coordinator'):
            self.assertLess(start, self.index(
                commands, f'sudo bash {self.OPERATOR}/ops/host/start-role.sh {role}'))
        # No script of ops/host runs from devloop's clone, old or new.
        for command in commands:
            self.assertNotIn(f'{self.OLD}/ops/', command)
            self.assertNotIn(f'{self.NEW}/ops/', command)

    def test_the_rollback_undoes_every_step(self):
        commands = self.commands(self.rollback())
        for command in (
                'systemctl disable devloop@devloop',
                'rm -r /etc/systemd/system/devloop@devloop.service.d',
                'rm -f /etc/sudoers.d/devloop-supervisor-devloop '
                '/etc/sudoers.d/devloop-agent-devloop /etc/sudoers.d/devloop-coordinator-devloop',
                'rm -rf /usr/local/lib/devloop-coordinator-devloop',
                'cp -p devloop.service /etc/systemd/system/devloop.service',
                f'cp -p params.env {self.OPERATOR}/ops/params.env',
                'cat agy-settings.json > /home/devloop-agent/.gemini/antigravity-cli/settings.json',
                'mv /var/lib/devloop-coordination-devloop /var/lib/devloop-coordination',
                'mv /home/coordinator/devloop /home/coordinator/ssdlc',
                'mv /home/supervisor/devloop /home/supervisor/ssdlc',
                f'mv {self.NEW}/.devloop {self.NEW}/.ssdlc/devloop',
                f'mv {self.NEW} {self.OLD}',
                f'sudo -u devloop -H git -C {self.OLD} checkout --detach "$(cat clone-head)"',
                f'cat {self.COPIES}/overlay-pin > config.local.toml',
                f'cat {self.COPIES}/config.local.toml > config.local.toml',
                'systemctl start devloop'):
            self.assertIn(command, commands)
        pin = [c for c in commands if c.startswith(f'sudo -u devloop -H python3 {self.OLD}/'
                                                    'scripts/devloop-pinned pin ')]
        self.assertEqual(len(pin), 1, pin)
        self.assertLess(commands.index(f'cat {self.COPIES}/overlay-pin > config.local.toml'),
                        commands.index(pin[0]))
        self.assertLess(commands.index(pin[0]), commands.index(
            f'cat {self.COPIES}/config.local.toml > config.local.toml'))
        # The tag of the old engine is never touched, nor removed.
        self.assertNotIn('ssdlc-engine-final', ' '.join(self.commands()))


class KeyDirMoveGuideTests(OpsTestCase):
    """ops/host/migrate.md, "Spostare una key_dir (#582)": the move of the key_dir of a role on a
    host in service, after its position was exposed. Its steps run here on temporary
    directories: everything but the commands of the host (systemctl, sudo, tmux, pkill)."""

    HEADING = '## Spostare una key_dir (#582)'
    ANCHOR = 'host/migrate.md#spostare-una-key_dir-582'
    HOST = ('systemctl', 'sudo ', 'tmux', 'pkill')

    def section(self):
        return RootStepsGuideTests().section(self.HEADING)

    def commands(self, text=None):
        """The commands, with their spaces collapsed (the comments that name the roles stay)."""
        return [' '.join(c.split()) for c in RootStepsGuideTests.commands(
            self.section() if text is None else text, inline=False)]

    def blocks(self, part):
        """The shell blocks of the steps (``part`` 'steps') or of the rollback ('rollback')."""
        section = self.section()
        at = section.index('**Rollback.**')
        text = section[:at] if part == 'steps' else section[at:]
        return [textwrap.dedent(block) for block in re.findall(r'```bash\n(.*?)```', text, re.S)]

    def index(self, commands, command):
        self.assertIn(command, commands)
        return commands.index(command)

    def test_the_guides_link_it_and_it_has_its_parts(self):
        self.assertIn(f'({self.ANCHOR})', (OPS / 'README.md').read_text(encoding='utf-8'))
        for path in ('params.env.example', 'host/check-host.sh'):
            with self.subTest(path=path):
                text = (OPS / path).read_text(encoding='utf-8').replace('\\"', '"')
                self.assertIn('ops/host/migrate.md, "Spostare una key_dir"', text)
        self.assertIn('Spostare una key_dir', self.HEADING)
        section = ' '.join(self.section().split())
        for phrase in ('### Comandi', '**Rollback.**', '**a loop fermo**',
                       '**Le chiavi non cambiano**: non è una rotazione',
                       '**Il nome nuovo non si pubblica**', 'con l\'agent dell\'host, come root',
                       '`DEVLOOP_KEY_DIR`', '`SUPERVISOR_KEY_DIR`', '`COORDINATOR_KEY_DIR`',
                       '`key_dir` in `[apps]` dell\'overlay', 'mai copiate lasciando l\'originale',
                       '`start-role.sh supervisor`', '`start-role.sh coordinator`'):
            self.assertIn(phrase, section)

    def test_the_order_of_the_steps(self):
        commands = self.commands()
        stop = self.index(commands, 'systemctl stop devloop@devloop # devloop')
        move = self.index(commands, 'find "$vecchia" -mindepth 1 -maxdepth 1 -exec mv -n -t '
                                    '"$nuova" -- {} +')
        params = self.index(commands, 'printf \'%s=%s\\n\' "$parametro" "$nuova" >> "$params"')
        setup = self.index(commands, 'sudo bash <checkout>/ops/host/setup-$ruolo.sh')
        check = self.index(commands, 'sudo bash <checkout>/ops/host/check-host.sh --no-apps')
        start = self.index(commands, 'systemctl start devloop@devloop')
        self.assertLess(stop, move)
        self.assertLess(move, params)
        self.assertLess(params, setup)
        self.assertLess(setup, check)
        self.assertLess(check, start)
        for role in ('supervisor', 'coordinator'):
            self.assertLess(check, self.index(
                commands, f'sudo bash <checkout>/ops/host/start-role.sh {role}'))
        # The keys move, never copied; the new name is never printed, only written to files.
        for command in commands + self.commands(self.section()[self.section().index(
                '**Rollback.**'):]):
            with self.subTest(command=command):
                if re.match(r'(cp|rsync|install)\b', command) and not command.startswith(
                        'install -d'):
                    self.assertNotIn('$vecchia', command)
                    self.assertNotIn('$nuova', command)
                if re.match(r'(echo|printf|cat)\b', command) and '$nuova' in command:
                    self.assertIn('>', command)

    def installation(self, base, overlay_text, **params):
        """A host under ``base``: the homes of the three roles, each with its key_dir of
        default and keys of the project, the overlay ``overlay_text`` and params.env."""
        homes = {role: base / 'home' / role for role in ('devloop', 'supervisor', 'coordinator')}
        for role, home in homes.items():
            keys = home / '.ghapps'
            keys.mkdir(parents=True)
            keys.chmod(0o700)
            for app in {'devloop': DEVLOOP_KEYS, 'supervisor': SUPERVISOR_KEYS,
                        'coordinator': ('coordinator',)}[role]:
                key = keys / f'{PREFIX}{app}.2026-11-18.private-key.pem'
                key.write_text('not a key\n')
                key.chmod(0o600)
        overlay = base / 'state/config.local.toml'
        overlay.parent.mkdir(parents=True)
        overlay.write_text(overlay_text)
        path = self.params(DEVLOOP_HOME=str(homes['devloop']),
                           SUPERVISOR_HOME=str(homes['supervisor']),
                           COORDINATOR_HOME=str(homes['coordinator']), **params)
        moved = base / 'params.env'
        path.rename(moved)
        return homes, overlay, moved

    def run_blocks(self, blocks, base, role, param, params, overlay):
        """The blocks, in one shell as the section asks, with the values of the role, ``ME`` as
        its user and the paths of the host, and the placeholders of the operator's checkout and
        of root's work directory, replaced by those under ``base``."""
        script = 'set -e\n' + '\n'.join(b for b in blocks if not any(h in b for h in self.HOST))
        for name, value in (('ruolo', role), ('utente', ME), ('parametro', param)):
            script = re.sub(rf'^{name}=\S+', f'{name}={value}', script, count=1, flags=re.M)
        for old, new in (('<checkout>/ops/params.env', str(params)),
                         ('<checkout>/ops', str(OPS)),
                         ('/home/devloop/devloop/.devloop/config.local.toml', str(overlay)),
                         ('<lavoro>/keydir-582-', f'{base}/lavoro/keydir-582-')):
            self.assertIn(old, script)
            script = script.replace(old, new)
        return subprocess.run([BASH, '-c', script], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120,
                              env=dict(os.environ, LC_ALL='C.UTF-8'))

    def key_dir(self, params, param):
        # Imported here, not at the top: a test class in this module's namespace would run here
        # too, twice in the suite.
        from test_ops_setup_project import SetupProjectDryRunTests
        return SetupProjectDryRunTests.resolved(self, params, param)[param]

    def test_the_steps_move_the_key_dir_of_devloop_and_the_rollback_brings_it_back(self):
        apps = '[apps.dispatcher]\napp_id = 1\nslug = "x-dispatcher"\n'
        # The overlay with key_dir, without it under [apps], and without the line [apps] (the
        # table declared only by [apps.<role>]), with or without a final newline.
        for name, text in (('with key_dir', f'repo = "o/r"\n[apps]\nkey_dir = "~/.ghapps"\n{apps}'),
                           ('default key_dir', f'repo = "o/r"\n[apps]\n{apps}'),
                           ('apps with a comment', f'repo = "o/r"\n[apps]  # le app\n{apps}'),
                           ('implicit apps', f'repo = "o/r"\n{apps}'),
                           ('implicit apps no newline', f'repo = "o/r"\n{apps}'.rstrip('\n'))):
            with self.subTest(overlay=name):
                base = self.tmp / name.replace(' ', '-')
                homes, overlay, params = self.installation(
                    base, text, DEVLOOP_KEY_DIR=str(self.tmp / name.replace(' ', '-') /
                                                    'home/devloop/.ghapps'))
                old = homes['devloop'] / '.ghapps'
                names = sorted(p.name for p in old.iterdir())
                done = self.run_blocks(self.blocks('steps'), base, 'devloop', 'DEVLOOP_KEY_DIR',
                                       params, overlay)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout.splitlines()
                for line in ('pronto', 'spostata', 'params', 'True', f'700 {ME}'):
                    self.assertIn(line, out)
                self.assertEqual(out.count(f'600 {ME}'), len(names))
                # A new directory beside the old one, 700, with the keys moved, 600; the old one
                # is gone; the new name is never printed.
                self.assertFalse(old.exists())
                new = [p for p in homes['devloop'].iterdir()
                       if re.fullmatch(r'\.[0-9a-f]{16}', p.name)]
                self.assertEqual(len(new), 1, list(homes['devloop'].iterdir()))
                new = new[0]
                self.assertEqual(stat.S_IMODE(new.stat().st_mode), 0o700)
                self.assertEqual(sorted(p.name for p in new.iterdir()), names)
                for key in new.iterdir():
                    self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
                self.assertNotIn(new.name, done.stdout + done.stderr)
                # params.env and the overlay name the new key_dir; the rest of the overlay stays.
                self.assertEqual(self.key_dir(params, 'DEVLOOP_KEY_DIR'), str(new))
                data = tomllib.loads(overlay.read_text())
                self.assertEqual(data['apps']['key_dir'], str(new))
                self.assertEqual(data['apps']['dispatcher'], {'app_id': 1, 'slug': 'x-dispatcher'})
                copies = base / 'lavoro/keydir-582-devloop'
                self.assertEqual((copies / 'vecchia').read_text(), f'{old}\n')
                self.assertEqual((copies / 'config.local.toml').read_text(), text)
                # The other roles do not change.
                for role in ('supervisor', 'coordinator'):
                    self.assertTrue((homes[role] / '.ghapps').is_dir())
                # The rollback, in the shell of step 1: everything as before.
                done = self.run_blocks(self.blocks('steps')[:1] + self.blocks('rollback'), base,
                                       'devloop', 'DEVLOOP_KEY_DIR', params, overlay)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('params', done.stdout.splitlines())
                self.assertFalse(new.exists())
                self.assertEqual(sorted(p.name for p in old.iterdir()), names)
                self.assertEqual(stat.S_IMODE(old.stat().st_mode), 0o700)
                self.assertEqual(self.key_dir(params, 'DEVLOOP_KEY_DIR'), str(old))
                self.assertEqual(overlay.read_text(), text)

    def test_the_steps_move_the_key_dir_of_the_supervisor_of_its_default(self):
        # SUPERVISOR_KEY_DIR not written in params.env: the key_dir of before is the default,
        # and the parameter is added. The overlay is devloop's: its step is not run.
        text = 'repo = "o/r"\n[apps]\nkey_dir = "~/.ghapps"\n'
        homes, overlay, params = self.installation(self.tmp, text)
        old = homes['supervisor'] / '.ghapps'
        names = sorted(p.name for p in old.iterdir())
        steps = [b for b in self.blocks('steps') if 'tomllib' not in b]
        done = self.run_blocks(steps, self.tmp, 'supervisor', 'SUPERVISOR_KEY_DIR', params,
                               overlay)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(old.exists())
        new = self.key_dir(params, 'SUPERVISOR_KEY_DIR')
        self.assertEqual(Path(new).parent, homes['supervisor'])
        self.assertEqual(sorted(p.name for p in Path(new).iterdir()), names)
        self.assertEqual(params.read_text().count('SUPERVISOR_KEY_DIR='), 1)
        self.assertEqual(overlay.read_text(), text)
        self.assertTrue((homes['devloop'] / '.ghapps').is_dir())


class RootStepsGuideTests(unittest.TestCase):
    """ops/host/migrate.md (#490): the scripts of ops/host run as root from the operator's
    checkout, never from devloop's clone, which devloop can write; devloop's clone, in detached
    HEAD, is updated with a checkout of origin/main, never with a pull. And the section that
    turns on the agent user (#415)."""

    CLONE = '/home/devloop/ssdlc'
    OPERATOR = '<checkout>'
    SECTIONS = ('## Migrazione di R3 su un host attivo',
                '## File delle CLI di root sull\'utente degli agent (#438)',
                '## Attivazione dell\'utente degli agent (#415)')
    ACTIVATION = '## Attivazione dell\'utente degli agent (#415)'

    def text(self):
        return (OPS / 'host/migrate.md').read_text(encoding='utf-8')

    def section(self, heading):
        text = self.text()
        start = text.index(f'\n{heading}\n')
        end = text.find('\n## ', start + 1)
        return text[start:] if end < 0 else text[start:end]

    @staticmethod
    def commands(text, inline=True):
        """The commands of ``text``: the lines of its shell blocks, with their continuation
        lines joined, and its inline code (with ``inline``)."""
        lines = []
        for block in re.findall(r'```bash\n(.*?)```', text, re.S):
            block = re.sub(r'\\\n\s*', '', block)
            lines += [line.strip() for line in block.splitlines() if line.strip()]
        if inline:
            prose = re.sub(r'```.*?```', '', text, flags=re.S)
            lines += [' '.join(code.split())
                      for code in re.findall(r'`([^`\n]+(?:\n[^`\n]+)*)`', prose)]
        return lines

    def test_no_root_command_runs_a_script_of_devloops_clone(self):
        for path in ('host/migrate.md', 'README.md'):
            text = (OPS / path).read_text(encoding='utf-8')
            for command in self.commands(text):
                with self.subTest(path=path, command=command):
                    if command.startswith('sudo -u devloop ') or \
                            command.startswith('sudo -u devloop-agent '):
                        continue  # not as root
                    self.assertNotIn(f'{self.CLONE}/ops/', command)

    def test_no_pull_on_devloops_clone(self):
        text = self.text()
        self.assertNotIn('pull --ff-only', text)
        for command in self.commands(text):
            if self.CLONE in command and ' git ' in f' {command} ':
                with self.subTest(command=command):
                    self.assertNotIn(' pull', command)
                    self.assertNotIn('merge --ff-only', command)

    def test_the_sections_use_the_operators_checkout_and_a_detached_checkout(self):
        detach = f'sudo -u devloop -H git -C {self.CLONE} checkout --detach origin/main'
        fetch = f'sudo -u devloop -H git -C {self.CLONE} fetch origin'
        for heading in self.SECTIONS:
            with self.subTest(section=heading):
                commands = self.commands(self.section(heading))
                self.assertIn(fetch, commands)
                self.assertIn(detach, commands)
                self.assertLess(commands.index(fetch), commands.index(detach))
                # Every script of ops/host runs from the operator's checkout, by its full path.
                scripts = [c for c in commands if re.search(r'\bops/host/[\w-]+\.sh\b', c)]
                for command in scripts:
                    self.assertTrue(command.startswith(f'sudo bash {self.OPERATOR}/ops/host/'),
                                    command)
                if heading != self.SECTIONS[0]:
                    self.assertTrue(scripts, heading)
                    for line in (f'git -C {self.OPERATOR} fetch origin',
                                 f'git -C {self.OPERATOR} checkout --detach origin/main',
                                 f'test -f {self.OPERATOR}/ops/params.env'):
                        self.assertIn(line, commands)
                        # The operator's checkout is updated before its scripts run.
                        self.assertLess(commands.index(line), commands.index(scripts[0]))
        section = ' '.join(self.section(self.SECTIONS[1]).split())
        self.assertIn('**come root dal checkout dell\'operatore**', section)
        self.assertIn('manca `ops/params.env`', section)

    def test_the_cli_probe_uses_the_shell_tool_and_the_guide_says_what_to_do(self):
        # #494: a question without commands does not start the shell tool of agy, which
        # stopped with permission denied on a directory it creates at its first command.
        section = self.section(self.SECTIONS[1])
        commands = self.commands(section, inline=False)
        script = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        prompt = re.search(r"^SHELL_PROMPT='(.*)'$", script, re.M).group(1)
        self.assertIn(f"P='{prompt}'", commands)
        self.assertIn('git --version', prompt)
        agy = [c for c in commands if c.startswith('sudo -u devloop-agent -H '
                                                   '/home/devloop-agent/.local/bin/agy -p "$P"')]
        self.assertEqual(len(agy), 1, commands)
        self.assertIn('"command(git --version)"', agy[0])
        for cli in ('claude', 'codex'):
            self.assertTrue([c for c in commands if c.startswith(
                f'sudo -u devloop-agent -H /home/devloop-agent/.local/bin/{cli} ') and '"$P"' in c],
                cli)
        self.assertNotIn('claude -p ciao', section)
        # #517: what to do when a directory of the CLIs holds an entry devloop does not admit.
        start = section.index('\n### Una voce sconosciuta in una directory delle CLI\n')
        case = section[start:]
        flat = ' '.join(case.split())
        steps = ['`sudo systemctl stop devloop`', 'come `devloop-agent`',
                 'rimuoverla come `devloop-agent`', '`CLI_ALLOWED` di `devloop/agentuser.py`',
                 '`AGENT_CLI_ALLOWED` di `ops/lib.sh`', '`CLI_CLEARED`',
                 f'`sudo bash {self.OPERATOR}/ops/host/check-host.sh --no-apps`']
        at = -1
        for step in steps:
            with self.subTest(step=step):
                self.assertIn(step, flat[at + 1:])
                at = flat.index(step, at + 1)
        self.assertIn('con una PR', flat)
        self.assertIn('(#una-voce-sconosciuta-in-una-directory-delle-cli)', section)
        self.assertIn('(host/migrate.md#una-voce-sconosciuta-in-una-directory-delle-cli)',
                      (OPS / 'README.md').read_text(encoding='utf-8'))
        self.assertNotIn('permission-denied', (OPS / 'host/migrate.md').read_text(
            encoding='utf-8'))

    def test_the_guide_says_how_to_put_agy_back_among_the_reviewers(self):
        # #525: the operator took agy out of the reviewers while cli.log, a link, was refused;
        # after the pin of the fix it goes back, with the loop stopped, after check-host.sh.
        section = self.section(self.SECTIONS[1])
        start = section.index('\n### Il link `cli.log` di agy (#525)\n')
        flat = ' '.join(section[start:].split())
        for phrase in ('`cli.log -> log/cli-<YYYYMMDD_HHMMSS>.log`', '`CLI_LINKS` di',
                       '`AGENT_CLI_LINKS` di `ops/lib.sh`', 'con `..`',
                       '`[roles] reviewers = ["codex-reviewer", "claude-reviewer"]`'):
            self.assertIn(phrase, flat)
        steps = ['**dopo il pin**', '`sudo systemctl stop devloop`',
                 'devloop-pinned status`',
                 f'`sudo bash {self.OPERATOR}/ops/host/check-host.sh --no-apps`',
                 'rimettere `agy-reviewer` in `[roles] reviewers`',
                 '/home/devloop/ssdlc/.ssdlc/devloop/config.local.toml',
                 '`sudo systemctl start devloop`']
        at = -1
        for step in steps:
            with self.subTest(step=step):
                self.assertIn(step, flat[at + 1:])
                at = flat.index(step, at + 1)

    def test_the_activation_has_every_step_and_the_rollback(self):
        text = self.section(self.ACTIVATION)
        commands = self.commands(text)
        setup = f'sudo bash {self.OPERATOR}/ops/host/setup-agent-user.sh'
        overlay = ('sudo -u devloop -H "${EDITOR:-vi}" '
                   '/home/devloop/ssdlc/.ssdlc/devloop/config.local.toml')
        steps = [
            'sudo systemctl stop devloop',
            f'{setup} --unseal',
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/claude',
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/codex',
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/agy',
            # #743: codex once, so that it creates its system skills before the sealing.
            'sudo -iu devloop-agent /home/devloop-agent/.local/bin/codex exec '
            "--skip-git-repo-check -s read-only 'Reply with OK.'",
            setup,
            overlay,
            f'sudo bash {self.OPERATOR}/ops/host/check-host.sh --no-apps',
            'sudo systemctl start devloop',
        ]
        at = -1
        for step in steps:
            with self.subTest(step=step):
                self.assertIn(step, commands[at + 1:])
                at = commands.index(step, at + 1)
        # The versions: devloop's before the installation, devloop-agent's after, the same.
        versions = [c for c in commands if c.endswith('--version')]
        self.assertEqual(len(versions), 2, versions)
        self.assertIn('sudo -u devloop -H env PATH=/home/devloop/.local/bin:', versions[0])
        self.assertIn('sudo -u devloop-agent -H /home/devloop-agent/.local/bin/$cli', versions[1])
        self.assertLess(commands.index(versions[0]), commands.index(f'{setup} --unseal'))
        self.assertLess(commands.index(f'{setup} --unseal'), commands.index(versions[1]))
        self.assertLess(commands.index(versions[1]), commands.index(steps[2]))
        # The default PATH of the unit is the one the guide uses for devloop's CLIs.
        lib = (OPS / 'lib.sh').read_text(encoding='utf-8')
        self.assertIn(': "${DEVLOOP_PATH:=$DEVLOOP_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin}"',
                      lib)
        self.assertIn('PATH=/home/devloop/.local/bin:/usr/local/bin:/usr/bin:/bin', versions[0])
        # The installation is the ops guide's, with the same method and versions.
        flat = ' '.join(text.split())
        self.assertIn('(../README.md#5-utente-degli-agent-e-cli)', flat)
        self.assertIn('**con lo stesso metodo e le stesse versioni**', flat)
        self.assertIn('### 5. Utente degli agent e CLI', (OPS / 'README.md').read_text())
        # The key in the overlay, the check and the rollback.
        self.assertIn('```toml [agent_user] name = "devloop-agent" ```', flat)
        self.assertIn('**Rollback.**', text)
        rollback = self.commands(text[text.index('**Rollback.**'):], inline=False)
        self.assertEqual(rollback, ['sudo systemctl stop devloop', overlay,
                                    'sudo systemctl start devloop'])
        script = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        self.assertIn('--no-apps', script)
        self.assertIn('non imposta [agent_user] name', script)
        # The ops guide links the section.
        self.assertIn('(host/migrate.md#attivazione-dellutente-degli-agent-415)',
                      (OPS / 'README.md').read_text(encoding='utf-8'))


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleSetsMigrationGuideTests(unittest.TestCase):
    """ops/host/migrate.md for #643: the users of the roles per set of apps (S1) and the reads of
    the supervisor with its app (S2)."""

    S1 = '## Utenti dei ruoli per insieme di app (#643)'
    S2 = '## Letture del supervisore con la sua app (#643)'

    def section(self, heading):
        return RootStepsGuideTests().section(heading)

    def test_the_sections_are_linked_where_the_choice_is_described(self):
        for anchor, documents in (
                ('utenti-dei-ruoli-per-insieme-di-app-643',
                 ('ops/README.md', 'docs/adr/0002-ruoli-e-responsabilita.md')),
                ('letture-del-supervisore-con-la-sua-app-643',
                 ('ops/github/tokens.md', 'docs/adr/0002-ruoli-e-responsabilita.md'))):
            for document in documents:
                with self.subTest(document=document, anchor=anchor):
                    self.assertIn(f'migrate.md#{anchor})', (ROOT / document).read_text())
        adr = (ROOT / 'docs/adr/0002-ruoli-e-responsabilita.md').read_text()
        self.assertIn('### Precisazione del 2026-11-24: utenti dei ruoli per insieme di app (#643)',
                      adr)
        self.assertIn('https://github.com/brushtyler/devloop/issues/643#issuecomment-7147818209',
                      adr)

    def test_the_users_of_a_set_become_those_of_the_project_that_stays(self):
        # Steps 1 to 3, run on two projects of one set with the users of #629: afterwards both
        # resolve the users and the key_dirs of before of the project that stays, written.
        section = self.section(self.S1)
        self.assertIn('**Rollback**', section)
        commands = RootStepsGuideTests.commands(section, inline=False)
        steps = commands[:commands.index(next(c for c in commands if c.startswith('for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); p=$(leggi')))]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            files = {}
            for project in ('widget', 'gadget'):
                files[project] = tmp / f'params-{project}.env'
                files[project].write_text(f'REPO=acme/{project}\nAPP_PREFIX=acme-\n'
                                          f'PROJECT={project}\n')
            script = []
            for line in steps:
                line = line.replace('<checkout>/ops', str(OPS))
                line = line.replace('<parametri del progetto che resta>', str(files['widget']))
                line = line.replace('<parametri di ogni progetto dell\'insieme>',
                                    f'{files["widget"]} {files["gadget"]}')
                if line.startswith('copie='):
                    line = f'copie={tmp}/copie'
                script.append(line)
            env = dict(os.environ, LC_ALL='C.UTF-8',
                       SYSTEMD_DIR=str(tmp / 'systemd'))
            done = subprocess.run([BASH, '-c', '\n'.join(script)], capture_output=True,
                                  text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            self.assertIn('pronto\n', out)
            # Step 2: the users of #629 before, those of the set now.
            self.assertIn('params-gadget.env SUPERVISOR_USER: supervisor-gadget -> '
                          'supervisor-acme\n', out)
            self.assertIn('nessuna\n', out)
            # Step 3: every project of the set has the users of before of widget, written.
            for name, value in (('SUPERVISOR_USER', 'supervisor-widget'),
                                ('COORDINATOR_USER', 'coordinator-widget'),
                                ('SUPERVISOR_KEY_DIR', '/home/supervisor-widget/.ghapps-widget'),
                                ('COORDINATOR_KEY_DIR',
                                 '/home/coordinator-widget/.ghapps-widget')):
                for project in ('widget', 'gadget'):
                    self.assertIn(f'params-{project}.env {name}: {value}\n', out)
                    self.assertIn(f'\n{name}={value}\n', files[project].read_text())
            # The copies keep the parameters of before, for the rollback.
            self.assertNotIn('SUPERVISOR_USER', (tmp / 'copie/params-gadget.env').read_text())

    def s1_script(self, tmp, files, wanted):
        """The commands of the steps ``wanted`` of the section S1 (``(prefix, count)`` pairs:
        the ``count`` commands from the first that starts with ``prefix``), with the
        placeholders filled for the files ``files`` (the first is the project that stays) and
        the copies under ``tmp``."""
        commands = RootStepsGuideTests.commands(self.section(self.S1), inline=False)
        lines = []
        for prefix, count in wanted:
            start = commands.index(next(c for c in commands if c.startswith(prefix)))
            lines += commands[start:start + count]
        script = []
        for line in lines:
            line = line.replace('<checkout>/ops', str(OPS))
            line = line.replace('<parametri del progetto che resta>', str(files[0]))
            line = line.replace('<parametri di ogni progetto dell\'insieme>',
                                ' '.join(str(f) for f in files))
            if line.startswith('copie='):
                line = f'copie={tmp}/copie'
            script.append(line)
        return '\n'.join(script)

    STEP1 = ('ops=', 8)
    STEP2 = ('for f in "${insieme[@]}"; do for n in', 3)
    STEP3 = ('r=$(copia "$resta")', 4)
    STEP6 = ('for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); '
             'home=', 2)

    def test_the_cleanup_touches_only_the_users_and_the_key_dirs_that_change(self):
        # R1-1: steps 2 and 6 role by role. Already shared: step 2 says so, and step 6 keeps the
        # keys, the ACLs and the groups of the users that stay. To bring together: step 6
        # removes only the copies of the keys in the key_dirs of before, and the ACLs and the
        # groups of the users of before.
        for shared in (True, False):
            with self.subTest(shared=shared), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                bin_dir = tmp / 'bin'
                bin_dir.mkdir()
                calls = tmp / 'calls'
                for name in ('setfacl', 'gpasswd'):
                    (bin_dir / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {calls}\n')
                    (bin_dir / name).chmod(0o755)
                (bin_dir / 'id').write_text('#!/bin/sh\n[ "$1" = -u ] && exit 0\n'
                                            'exec /usr/bin/id "$@"\n')
                (bin_dir / 'id').chmod(0o755)
                keys = {'SUPERVISOR_KEY_DIR': ('sup', 'acme-supervisor'),
                        'COORDINATOR_KEY_DIR': ('coord', 'acme-coordinator')}
                for name, (directory, app) in keys.items():
                    (tmp / 'keys' / directory).mkdir(parents=True)
                    (tmp / 'keys' / directory / f'{app}.2026-11-24.private-key.pem').write_text(
                        f'key of {app}\n')
                files = []
                for project in ('widget', 'gadget'):
                    path = tmp / f'params-{project}.env'
                    lines = [f'REPO=acme/{project}', 'APP_PREFIX=acme-', f'PROJECT={project}']
                    if shared or project == 'widget':
                        if shared:
                            lines += ['SUPERVISOR_USER=supervisor-widget',
                                      'COORDINATOR_USER=coordinator-widget']
                        lines += [f'{name}={tmp}/keys/{directory}'
                                  for name, (directory, _) in keys.items()]
                    else:
                        # The users of #629, with key_dirs of their own holding copies.
                        for name, (directory, app) in keys.items():
                            old = tmp / 'old' / directory
                            old.mkdir(parents=True)
                            shutil.copyfile(
                                tmp / 'keys' / directory / f'{app}.2026-11-24.private-key.pem',
                                old / f'{app}.2026-11-24.private-key.pem')
                            lines.append(f'{name}={old}')
                    path.write_text('\n'.join(lines) + '\n')
                    files.append(path)
                steps = [self.STEP1, self.STEP2] + ([] if shared else [self.STEP3]) + [self.STEP6]
                env = dict(os.environ, LC_ALL='C.UTF-8', SYSTEMD_DIR=str(tmp / 'systemd'),
                           PATH=f'{bin_dir}:{os.environ.get("PATH", "/usr/bin:/bin")}')
                done = subprocess.run([BASH, '-c', self.s1_script(tmp, files, steps)],
                                      capture_output=True, text=True, env=env,
                                      stdin=subprocess.DEVNULL, timeout=120)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                # The keys of the set stay, always.
                self.assertEqual(len(list((tmp / 'keys').glob('*/*.private-key.pem'))), 2)
                acted = calls.read_text() if calls.exists() else ''
                if shared:
                    self.assertIn("già dell'insieme\n", out)
                    self.assertNotIn('da riunire', out)
                    self.assertIn('resta: supervisor-widget\n', out)
                    self.assertIn(f'resta: {tmp}/keys/sup\n', out)
                    self.assertNotIn('vuota:', out)
                    self.assertEqual(acted, '')
                else:
                    self.assertIn('da riunire\n', out)
                    self.assertIn(f'vuota: {tmp}/old/sup\n', out)
                    self.assertIn(f'vuota: {tmp}/old/coord\n', out)
                    self.assertFalse((tmp / 'old/sup').exists())
                    self.assertNotIn('diversa:', out)
                    for user in ('supervisor-gadget', 'coordinator-gadget'):
                        self.assertIn(f'setfacl -x u:{user} ', acted)
                        self.assertIn(f'gpasswd -d {user} ', acted)
                    self.assertNotIn('widget', acted.replace('/params-widget', ''))

    def test_the_clone_of_the_tokens_moves_forward_only_on_its_branch(self):
        # R1-4: S2, step 2, without SOURCE_REPO: the supervisor's clone of before #643 moves to
        # origin/<DEFAULT_BRANCH>, only forward and only on that branch.
        section = self.section(self.S2)
        commands = RootStepsGuideTests.commands(section, inline=False)
        start = commands.index(next(c for c in commands if c.startswith('u=$(leggi')))
        step = commands[start:start + 2]
        # R2-1: fetch and merge run only when the check of the branch succeeds.
        self.assertTrue(step[-1].startswith('[ "$(sudo -u "$u" -H git -C "$clone" symbolic-ref'),
                        step)
        self.assertIn('&& sudo -u "$u" -H git -C "$clone" fetch origin && ', step[-1])
        self.assertTrue(step[-1].endswith('merge --ff-only "origin/$ramo"'), step)
        s1 = RootStepsGuideTests.commands(self.section(self.S1), inline=False)
        leggi = next(c for c in s1 if c.startswith('leggi()'))
        git_env = dict(os.environ, LC_ALL='C.UTF-8', GIT_AUTHOR_NAME='t',
                       GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
                       GIT_COMMITTER_EMAIL='t@example.invalid', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_CONFIG_NOSYSTEM='1')

        def git(*args, cwd):
            return subprocess.run(['git', *args], cwd=cwd, env=git_env, capture_output=True,
                                  text=True, check=True, timeout=60).stdout.strip()

        for case in ('behind', 'diverged', 'other branch'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                origin, work, clone = tmp / 'origin.git', tmp / 'work', tmp / 'clone'
                git('init', '-q', '--bare', '-b', 'main', str(origin), cwd=tmp)
                git('clone', '-q', str(origin), str(work), cwd=tmp)
                (work / 'f').write_text('before #643\n')
                git('add', 'f', cwd=work)
                git('commit', '-q', '-m', 'before', cwd=work)
                git('push', '-q', 'origin', 'HEAD:main', cwd=work)
                git('clone', '-q', str(origin), str(clone), cwd=tmp)
                (work / 'f').write_text('with #643\n')
                git('commit', '-q', '-am', 'with', cwd=work)
                git('push', '-q', 'origin', 'HEAD:main', cwd=work)
                if case == 'diverged':
                    (clone / 'g').write_text('of the supervisor\n')
                    git('add', 'g', cwd=clone)
                    git('commit', '-q', '-m', 'local', cwd=clone)
                elif case == 'other branch':
                    git('checkout', '-q', '-b', 'look', cwd=clone)
                params = tmp / 'params.env'
                params.write_text(f'REPO=acme/widget\nAPP_PREFIX=acme-\nPROJECT=widget\n'
                                  f'SUPERVISOR_CLONE={clone}\n')
                script = [f'ops={OPS}', leggi] + [
                    line.replace('<parametri>', str(params)).replace('sudo -u "$u" -H ', '')
                    for line in step]
                head = git('rev-parse', 'HEAD', cwd=clone)
                tracked = git('rev-parse', 'origin/main', cwd=clone)
                done = subprocess.run([BASH, '-c', '\n'.join(script)],
                                      capture_output=True, text=True, env=git_env,
                                      stdin=subprocess.DEVNULL, timeout=120)
                if case == 'other branch':
                    # The block stops: an error, no fetch, no merge, the clone as it was.
                    self.assertNotEqual(done.returncode, 0, done.stdout)
                    self.assertNotIn('sul ramo', done.stdout)
                    self.assertEqual(git('symbolic-ref', '--short', 'HEAD', cwd=clone), 'look')
                    self.assertEqual(git('rev-parse', 'HEAD', cwd=clone), head)
                    self.assertEqual(git('rev-parse', 'origin/main', cwd=clone), tracked)
                    self.assertEqual((clone / 'f').read_text(), 'before #643\n')
                    continue
                self.assertIn('sul ramo main\n', done.stdout)
                if case == 'behind':
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual((clone / 'f').read_text(), 'with #643\n')
                else:
                    self.assertNotEqual(done.returncode, 0)
                    self.assertEqual(git('rev-parse', 'HEAD', cwd=clone), head)
                    self.assertEqual((clone / 'f').read_text(), 'before #643\n')

    def test_the_steps_on_the_host_and_their_checks(self):
        section = ' '.join(self.section(self.S1).split())
        for phrase in ('sudo bash <checkout>/ops/host/setup-project.sh --params "$f" --dry-run',
                       'sudo bash <checkout>/ops/host/check-host.sh --params "$f" --no-apps',
                       'gpasswd -d "$u" "$gruppo"', 'setfacl -x "u:$u"',
                       'if cmp -s "$k" "$nuova/$(basename "$k")"; then rm -- "$k"',
                       'start-role.sh --params <parametri> supervisor',
                       'senza utenti nuovi né login nuovi', 'di un altro insieme di app'):
            self.assertIn(phrase, section)
        section = ' '.join(self.section(self.S2).split())
        for phrase in ('*Actions*, *Checks* e *Commit statuses* in *Read-only*', '*Review request*',
                       'scripts/supervisor-token.py --state-dir "$3" --perm actions=read '
                       '--perm checks=read',
                       'gh auth logout --hostname github.com', '**Rollback.**'):
            self.assertIn(phrase, section)


if __name__ == '__main__':
    unittest.main()
