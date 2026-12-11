"""ops/host/migrate.md, its guides of upgrade (#1019, split from tests/test_ops.py, #977): the
worktrees without the configuration of the CLIs (GHSA-3xpr-v9h8-27jh), a project with the source
at a new tag (#666) with the releases of devloop, and the retired coordinator (ADR 0013, step 5).

The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers.ops import BASH, OPS, ROOT
import test_ops_migrate_guides

# The sections and the commands of ops/host/migrate.md, with the helpers of RootStepsGuideTests
# (tests/test_ops_migrate_guides.py): an instance, since a TestCase class in this module would
# run here too.
ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()


class CliConfigMigrationGuideTests(unittest.TestCase):
    TITLE = 'Worktree senza configurazione delle CLI (GHSA-3xpr-v9h8-27jh)'
    MAIN = '**Progetti che seguono `main`.**'
    HOST = 'devloop --project <progetto>'
    START = f'{HOST} maintenance start "{TITLE}"'
    CURRENT = 'readlink <STATE_DIR>/current'
    FETCH = f'{HOST} fetch'
    MERGE_COMMIT = '<commit del merge>'
    PREVIOUS_CHECK = f'git merge-base --is-ancestor {MERGE_COMMIT} <sha12 di prima>'
    FIX_CHECK = f'git merge-base --is-ancestor {MERGE_COMMIT} <sha>'
    CURRENT_FIX_CHECK = f'git merge-base --is-ancestor {MERGE_COMMIT} <sha12 in uso>'
    FIRST_PARENT = ("sudo -u <DEVLOOP_USER> -H sh -c 'cd \"<DEVLOOP_CLONE>\" && "
                    "git rev-list --first-parent origin/main | "
                    "grep -Fx \"$(git rev-parse <sha>)\"'")
    REPEAT_FIRST_PARENT = r'\bripetere il controllo `--first-parent`(?P<sha_clause>[^.!?]*)\.'
    FIRST_PARENT_CURRENT_SHA = (r'(?i)^ (?:sostituendo `<sha>` con `<sha12 in uso>`'
                                r'|usando `<sha12 in uso>` al posto di `<sha>`)$')
    MISSING_SHA_STOP = (r'(?i)(?:^|[.!?]\s+)(?=[^.!?]*\bSHA\b)'
                        r'(?=[^.!?]*(?<!non )\bferm\w*\b)'
                        r'[^.!?]*\b(?:non (?:stamp\w*|compar\w*|è stato stampato)|in assenza)\b')
    PIN_CHECK = 'git merge-base --is-ancestor <sha> <sha12 in uso>'
    PIN = f'{HOST} pin <sha>'
    CLEANUP = f'{HOST} cleanup'
    END = f'{HOST} maintenance end'
    AUTO_OFF = '`[pin] auto = false`'
    AUTO_ON = '`[pin] auto = true`'
    AUTO_PIN_SCOPE = f'Su ogni host in cui il progetto segue `main` con {AUTO_ON},'
    STATUS_HOLDS = (rf'(?i)`{re.escape(HOST)} status` mostra solo i trattenimenti registrati con '
                    rf'{re.escape(AUTO_ON)}(?=[.!?])')
    GENERAL_RULE = '](#ogni-cambio-con-un-passo-sullhost)'

    def setUp(self):
        self.section = ROOT_STEPS.section(f'## {self.TITLE}')
        self.prose = ' '.join(self.section.replace('\\\n', '').split())

    def assert_in_order(self, text, *markers):
        positions = []
        for marker in markers:
            position = text.find(marker)
            self.assertGreaterEqual(position, 0, f'Migration guide must document {marker}')
            positions.append(position)
        for first, second, left, right in zip(markers, markers[1:], positions, positions[1:]):
            self.assertLess(left, right, f'Migration guide must put {first} before {second}')

    def test_operator_runs_as_root_and_explicitly_hands_over(self):
        opening = self.prose.split(self.START, 1)[0]
        opening = re.sub(r'\[([^]]+)\]\([^)]+\)', r'\1', opening)
        self.assertRegex(opening,
                         r"(?i)\b(?:operatore\b[^.!?]*\broot|root\b[^.!?]*\boperatore)\b",
                         'The operator must run the procedure as root')
        self.assertRegex(
            opening,
            r"(?i)\bagent dell['’]host\b[^.!?]*"
            r"(?=[^.!?]*\b(?:solo|soltanto|esclusivamente)\b)(?=[^.!?]*\besplicit\w*\b)"
            r"[^.!?]*\boperatore\b",
            'The host agent may act only on an explicit handover from the operator')
        self.assertRegex(opening,
                         r"(?i)(?=[^.!?]*\boperatore\b)(?=[^.!?]*\bconferm\w*\b)"
                         r"(?=[^.!?]*\bmanutenzione\b)(?=[^.!?]*\baperta\b)"
                         r"[^.!?]*\b(?:sezione|procedura)\b",
                         'The operator must confirm maintenance is open for this procedure')
        self.assertRegex(opening, r'(?i)\bSHA completo da fissare\b',
                         'The handover must include the full target SHA')
        self.assertRegex(opening,
                         rf"(?i)\bcomunica lo SHA completo del commit del merge dell['’]advisory"
                         rf" \(`{re.escape(self.MERGE_COMMIT)}`\)",
                         'The operator must hand over the full advisory merge SHA')
        self.assertRegex(opening, r'(?i)\bSHA\b[^.!?]*\bcopia (?:di prima|precedente)\b',
                         'The handover must include the SHA of the previous copy')
        confirmation = r'(?i)\bconferm\w*\b[^.!?]*'
        self.assertRegex(opening, rf'{confirmation}\boverlay\b[^.!?]*{re.escape(self.AUTO_OFF)}',
                         'The operator must confirm [pin] auto = false in the overlay')
        self.assertRegex(opening, rf'{confirmation}\bfra la copia di prima e lo SHA che resta '
                         r"in uso non (?:ci sono altre|c['’]è nessun['’]altra) PR "
                         r"con un passo sull['’]host\b",
                         'The operator must confirm there are no other PRs with host steps')
        self.assertRegex(opening,
                         r"(?i)\bagent\b[^.!?]*\b(?:solo|soltanto|esclusivamente)\s+"
                         r"su\s+(?:questa|tale|quella) consegna\b",
                         'The host agent must rely exclusively on the explicit handover')
        self.assertNotRegex(opening, r"(?i)(?<!non )\bpuò\b[^.!?]*\b(?:dedur|infer|ricav)\w*"
                            r"[^.!?]*\bdai (?:suoi )?file\b",
                            'The host agent must not infer the handover details from files')

    def test_turning_off_the_auto_pin_is_recorded_as_a_temporary_measure(self):
        # #838: the procedure that turns [pin] auto off says how to record it, with its why and
        # its end, and how to close the record when the auto pin is turned on again.
        add = f'{self.HOST} measure add pin-auto'
        close = f'{self.HOST} measure close pin-auto'
        main = self.prose.split(self.MAIN, 1)[-1]
        self.assert_in_order(main, self.START, add, self.CURRENT, self.PIN)
        main = main.split(self.START, 1)[1]
        self.assert_in_order(main, self.AUTO_OFF, add)
        command = main.split(add, 1)[1].split('```', 1)[0]
        for option in ('--what', '--reason', '--until', '--undo'):
            self.assertRegex(command, rf'{option} "[^"]+"',
                             f'The record of [pin] auto must give {option}')
        self.assertIn('GHSA-3xpr-v9h8-27jh', command)
        self.assertRegex(main.split(add, 1)[0].rsplit(self.AUTO_OFF, 1)[1],
                         r'(?i)\bregistra\w*\b[^.!?]*\bmisura temporanea\b[^.!?]*\bmotivo\b'
                         r'[^.!?]*\bfine\b',
                         'The procedure must say to record the measure with its why and end')
        self.assertIn('riattivare il pin automatico', main.split(add, 1)[1])
        reenable = main.split(add, 1)[1].split('riattivare il pin automatico', 1)[1]
        reenable = re.split(r'(?<=[.!?]) ', reenable, maxsplit=2)
        self.assertIn(f'`{close}`', ' '.join(reenable[:2]),
                      'Turning the auto pin on again must close the record of the measure')

    def test_main_maintenance_order(self):
        self.assert_in_order(self.prose, self.START, self.CURRENT, self.PIN, self.CLEANUP)
        after_start = self.prose.split(self.START, 1)[1].split(self.CURRENT, 1)[0]
        self.assertRegex(after_start,
                         r"(?i)\bse\b[^.!?]*\bnon esce con codice 0,?\s+fermarsi\b",
                         'Stop if maintenance start exits with a nonzero status')
        before_pin = self.prose.split(self.CURRENT, 1)[1].split(self.PIN, 1)[0]
        self.assertRegex(before_pin,
                         r'(?i) - (?:poi )?(?:eseguire|fare|completare) il (?:passo|passaggio) 1\b',
                         'Run step 1 after recording the previous copy and before pinning')
        after_pin = self.prose.split(self.PIN, 1)[1].split(self.END, 1)[0]
        cleanup = re.escape(self.CLEANUP)
        always = r'\b(?:sempre|in ogni caso|comunque)\b'
        self.assertRegex(after_pin, rf'{always}[^.!?]*{cleanup}|{cleanup}[^.!?]*{always}',
                         'Run cleanup even when the pin is skipped')

    def test_auto_pin_requires_step_one_before_the_merge_on_every_host(self):
        main = self.prose.split(self.MAIN, 1)[1]
        introduction = main.split(' - ', 1)[0]
        self.assertRegex(
            introduction, rf'(?i){re.escape(self.AUTO_PIN_SCOPE)} '
            r"prima del merge,? l['’]operatore[^.!?]*(?<!non )\bapre la manutenzione\b"
            rf"[^.!?]*(?<!non )\bimposta (?:nell['’]overlay )?{re.escape(self.AUTO_OFF)}"
            r'[^.!?]*(?<!non )\bcompleta il passo 1\b.*?'
            r"La PR dell['’]advisory va mergiata solo dopo aver completato questi passaggi "
            r'su tutti gli host interessati[.!?]',
        )
        self.assertNotRegex(introduction, r'(?i)\bse (?:è )?possibile\b')
        self.assertRegex(introduction,
                         r"(?i)(?:^|[.!?] )chiudere la manutenzione solo alla fine "
                         r"della procedura, anche se arriva l['’]avviso di scadenza\.",
                         'Keep maintenance open until the procedure ends, even at timeout')
        self.assertRegex(introduction,
                         r'(?i)\bPer i progetti senza pin automatico,? il passo 1 '
                         r'va completato prima del pin manuale[.!?]')
        self.assertRegex(introduction,
                         r'(?i)\bSe il merge è già avvenuto e un host con pin automatico '
                         r'non è stato preparato,? seguire subito la procedura qui sotto,? '
                         r'aprendo per prima cosa la manutenzione[.!?]')

    def test_fetch_precedes_ancestry_checks(self):
        previous = self.prose.split(self.CURRENT, 1)[-1].split(' - ', 1)[0]
        fallback = ('sudo -u <DEVLOOP_USER> -H git -C <DEVLOOP_CLONE> '
                    'fetch --quiet --prune --no-tags origin')
        self.assert_in_order(previous, self.FETCH, fallback, self.PREVIOUS_CHECK)
        self.assertRegex(previous, rf"(?i)\b(?:se si inizia )?dopo il merge\b[^.!?]*"
                         rf"{re.escape(self.FETCH)}",
                         'Fetch before checking the previous copy when starting after the merge')
        pin_step = self.prose.split(self.PIN, 1)[0].rsplit(' - ', 1)[-1]
        self.assert_in_order(pin_step, self.FETCH, self.FIX_CHECK, self.PIN_CHECK)
        self.assertRegex(pin_step, rf'(?i)(?=[^.!?]*\bdopo il merge\b)[^.!?]*'
                         rf'{re.escape(self.FETCH)}'
                         r'[^.!?]*\bripiego\b[^.!?]*\bsopra\b',
                         'Fetch after the merge using the same fallback')
        self.assertRegex(
            previous, r'(?i)\bcontrolli di ascendenza della copia di prima e della copia in uso, '
            r'(?:con un codice diverso da 0 e 1,? aggiornare il clone con il fetch'
            r'|se il codice non è né 0 né 1, fare fetch) e ripetere il controllo\.',
            'Fetch and retry on codes other than 0 or 1 for the previous and current copies')
        self.assertRegex(previous, r"(?i)\berrore persiste\b[^.!?]*\bfermarsi\b"
                         r"[^.!?]*\bchiedere all['’]operatore\b",
                         'Stop and ask the operator if the ancestry check still errors')

    def test_previous_copy_predates_the_advisory_merge(self):
        previous = self.prose.split(self.CURRENT, 1)[-1].split(' - ', 1)[0]
        self.assertRegex(previous, r"(?i)\bprima del merge\b[^.!?]*\bcopia di prima\b"
                         r"[^.!?]*`current`",
                         'Before the merge, record current as the previous copy')
        self.assertRegex(
            previous, r"(?i)`<STATE_DIR>/pin-times\.json`[^.!?]*\bnon\s+contien\w*\b"
            r"[^.!?]*\bcommit del merge dell['’]advisory\b",
            'Choose a copy from pin-times.json that does not contain the advisory merge')
        self.assertRegex(previous, r"`<DEVLOOP_CLONE>`[^.!?]*come `DEVLOOP_USER`[^.!?]*"
                         rf"`{re.escape(self.PREVIOUS_CHECK)}`"
                         r"[^.!?]*\bcodice 1\b",
                         'Verify the previous copy as DEVLOOP_USER from the clone with exit 1')

    def test_main_pin_uses_the_operators_full_sha(self):
        self.assertIn(self.PIN, ROOT_STEPS.commands(self.section),
                      'Pin the full SHA with the host command')
        pin_step = self.prose.split(self.CURRENT, 1)[-1].split(self.CLEANUP, 1)[0]
        self.assertRegex(pin_step,
                         r"(?i)\b(?=[^.!?]*\bSHA completo\b)(?=[^.!?]*\boperatore\b)"
                         r"[^.!?]*\b(?:scegli\w*|scelt\w*|conferm\w*|indic\w*)\b",
                         'The operator must choose or confirm the full SHA to pin')
        before_current_check = pin_step.split(self.PIN_CHECK, 1)[0]
        self.assertRegex(before_current_check,
                         r"(?i)(?<!non )\bdeve (?:essere il commit del merge dell['’]advisory "
                         r"o un suo discendente|contenere il commit del merge dell['’]advisory)\.",
                         'Require the advisory merge commit or a descendant as the chosen SHA')
        self.assertRegex(before_current_check,
                         rf'`<DEVLOOP_CLONE>`[^.!?]*come `DEVLOOP_USER`[^.!?]*'
                         rf'`{re.escape(self.FIX_CHECK)}`',
                         'Check that the chosen SHA contains the advisory merge from the clone')
        first_parent = f'```bash {self.FIRST_PARENT} ```'
        self.assert_in_order(pin_step, self.FIX_CHECK, first_parent, self.PIN_CHECK, self.PIN)
        after_fix = before_current_check.split(f'`{self.FIX_CHECK}`', 1)[1]
        fix_outcome, parent_outcome = after_fix.split(first_parent, 1)
        self.assertRegex(fix_outcome, r'(?i)\bprosegu\w*\b[^.!?]*\bsolo se\b'
                         r'(?:(?!\bnon\b)[^.!?])*\bcodice 0\b'
                         r'|\b(?:non\b[^.!?]*\bcodice 0|codice diverso da 0)\b'
                         r'[^.!?]*(?<!non )\bferm\w*\b',
                         'Continue only on exit code 0 from the chosen SHA ancestry check')
        self.assertRegex(parent_outcome, self.MISSING_SHA_STOP,
                         'Stop if the chosen SHA is absent from the first-parent history')

    def test_pinning_origin_main_is_explicitly_prohibited(self):
        moving_pin = r'\bpin\s+origin/main\b'
        shell_commands = ROOT_STEPS.commands(self.section, inline=False)
        self.assertNotRegex('\n'.join(shell_commands), moving_pin,
                            'Shell commands must never pin the moving origin/main ref')
        prose = ' '.join(re.sub(r'```.*?```', '', self.section, flags=re.S).split())
        inline_code = re.compile(r'`([^`]+)`')
        self.assertNotRegex(inline_code.sub(' ', prose), moving_pin,
                            'Mentions of pin origin/main must be in backticks and prohibited')
        mentions = [inline for inline in inline_code.finditer(prose)
                    if re.search(moving_pin, inline[1])]
        self.assertTrue(mentions, 'Explicitly prohibit pin origin/main in the migration guide')
        for mention in mentions:
            clause = re.split(r'[.!?,;:]|\s-\s', prose[:mention.start()])[-1].strip()
            self.assertRegex(clause,
                             r'(?i)^(?:mai(?: (?:usare|eseguire|fare))?'
                             r'|(?:non|è vietato) (?:usare|eseguire|fare)(?: mai)?)$',
                             f'The prohibition must directly govern `{mention[1]}`')

    def test_ancestry_status_determines_whether_to_pin(self):
        pin_step = self.prose.split(self.CURRENT, 1)[1].split(self.CLEANUP, 1)[0]
        self.assertRegex(pin_step, r'(?i)(?:\bdallo stesso clone e con lo stesso utente\b'
                         r'|\bda `<DEVLOOP_CLONE>` come `DEVLOOP_USER`)[^.!?]*'
                         rf'`{re.escape(self.PIN_CHECK)}`',
                         'Check the current SHA as DEVLOOP_USER from the clone before pinning')
        decision = pin_step.split(self.PIN_CHECK, 1)[1]
        outcome = (r'(?i)\b(?:con codice|se (?:il (?:controllo|comando) )?'
                   r'(?:restituisce|esce con(?: codice)?)) ')
        self.assertRegex(decision, rf'{outcome}0\b[,:]?\s+'
                         r'(?:il pin (?:si salta|va saltato)|si salta il pin|saltare il pin)\b',
                         'Exit code 0 must skip the pin')
        skip_pin = decision.split(f'{self.HOST} status', 1)[0]
        current_check = re.search(r'(?i)\bprima di proseguire senza pin[^.!?]*'
                                  rf'{self.REPEAT_FIRST_PARENT}', skip_pin)
        self.assertIsNotNone(current_check,
                             'Check the current SHA on first-parent history before skipping pin')
        self.assertRegex(current_check['sha_clause'], self.FIRST_PARENT_CURRENT_SHA,
                         'Use the current SHA for the first-parent check before skipping pin')
        self.assertRegex(skip_pin[current_check.end():], self.MISSING_SHA_STOP,
                         'Stop if the current SHA is absent from the first-parent history')
        self.assertRegex(decision, rf'{outcome}1\b[,:]?\s+(?:eseguire|si esegue) '
                         rf'`{re.escape(self.PIN)}`',
                         'Exit code 1 must pin the chosen SHA with the host command')

    def test_stop_for_other_prs_with_host_steps_before_pinning(self):
        before_pin = self.prose.split(self.PIN_CHECK, 1)[-1].split(self.PIN, 1)[0]
        self.assertRegex(
            before_pin, r"(?i)\bl['’]operatore\b[^.!?]*\b(?:controlla|verifica)\b"
            r"[^.!?]*\bnelle PR\b[^.!?]*\b(?:fra|tra) (?:la copia di prima \()?"
            r"`<sha12 di prima>`\)? e lo SHA che resta in uso"
            r"[^.!?]*`<sha>`[^.!?]*`<sha12 in uso>`[^.!?]*"
            r"\bse (?:si salta il pin|il pin si salta)\b[^.!?]*\baltra PR\b"
            r"[^.!?]*\bpasso sull['’]host\b",
            'The operator must check PRs from the previous copy to the SHA that will stay in use')
        self.assertRegex(before_pin, self.STATUS_HOLDS,
                         'Status only shows holds recorded with auto-pin enabled')
        stop = re.search(r"(?i)(?:^|[.!?] )se (?:c['’]è un['’]altra|ci sono altre) PR "
                         r"con (?:un passo|passi) sull['’]host nell['’]intervallo,\s*"
                         r"(?:fermarsi e lasciare|ci si ferma e si lascia) aperta la manutenzione"
                         r"[.!?]", before_pin)
        self.assertIsNotNone(stop,
                             'Always stop and leave maintenance open for another PR with a host '
                             'step in the interval, regardless of status')
        combined = before_pin[stop.end():].split(' In alternativa,', 1)[0]
        self.assertRegex(combined,
                         r"(?i)^ l['’]operatore può pianificare (?:un['’]unica|una) "
                         r'manutenzione combinata e proseguire in quella già aperta, aggiungendo '
                         rf'[^.!?]*\baltre sezioni\b[^.!?]*{re.escape(self.GENERAL_RULE)}[^.!?]*'
                         r'\bprima e dopo il pin\b[^.!?]*\brollback\b',
                         'Add the other sections to the open maintenance under the general rule')
        no_second_start = (r'(?i)(?:^\s*|[.!?,;:] | e )'
                           r'(?:un secondo `maintenance start` viene rifiutato'
                           r'|non ripetere `maintenance start`)(?=[.!?;]|$)')
        remaining, prohibitions = re.subn(no_second_start, '', combined)
        self.assertGreater(prohibitions, 0, 'Explicitly rule out a second maintenance start')
        self.assertNotRegex(remaining, r'(?i)\bmaintenance\s+start\b',
                            'Do not start maintenance again in the combined branch')
        self.assertRegex(
            combined, r"(?i)\bse la copia in uso è senza la correzione, la manutenzione resta "
            r"aperta e l['’]operatore completa questa sezione \(pin e passo 2\) nella "
            r"manutenzione combinata\.",
            'On an unfixed copy, keep maintenance open and complete the pin and step 2 together '
            'with the other host steps')
        self.assertEqual(before_pin.count('maintenance end'), 1,
                         'Document exactly one conditional maintenance end after the other-PR stop')
        alternative_checks = re.search(
            rf'(?i)`<DEVLOOP_CLONE>` come `DEVLOOP_USER`[^.!?]*'
            rf'`{re.escape(self.CURRENT_FIX_CHECK)}` e {self.REPEAT_FIRST_PARENT}', before_pin)
        self.assertIsNotNone(alternative_checks,
                             'Run both alternative close checks from the clone as DEVLOOP_USER')
        self.assertRegex(alternative_checks['sha_clause'], self.FIRST_PARENT_CURRENT_SHA,
                         'Use the current SHA for the alternative close first-parent check')
        alternative = before_pin[alternative_checks.end():]
        before_close, _, close_conditions = alternative.partition(f'`{self.END}`')
        self.assertRegex(before_close,
                         r'(?i)^\s*se il primo controllo esce con codice 0 e il secondo stampa '
                         r'lo SHA, eseguire il passo 2(?: di questa sezione)?'
                         r'(?:[;.] poi chiudere| prima di chiudere) con\s*$',
                         'Run step 2 only after both checks pass and before the alternative close')
        affirmative_clause = r'(?:(?!\bnon\b)[^.!?,;:])*'
        self.assertRegex(close_conditions,
                         rf"(?i)^ solo se l['’]operatore conferma che tutti i passi sull['’]host\b"
                         rf"{affirmative_clause}\bsono (?:stati )?completati(?=[.!?])",
                         'Close only if the operator confirms all required host steps are complete')
        self.assertRegex(close_conditions,
                         r'(?i)\baltrimenti,?\s+lasciare aperta la manutenzione\b',
                         'Keep maintenance open if the alternative close conditions fail')
        self.assertRegex(before_pin, r'(?i)\briavvia il servizio sulla copia in uso\b[^.!?]*'
                         rf'{re.escape(self.AUTO_OFF)}[^.!?]*\bargomenti già tolti\b',
                         'The alternative close restarts with auto-pin off and arguments removed')
        self.assertRegex(before_pin, r"(?i)\bsenza altri passi sull['’]host\b"
                         r"[^.!?]*\bproseguire\b",
                         'Continue only when there are no other host steps in the interval')

    def test_other_prs_host_steps_are_not_run_in_this_procedure(self):
        other_prs = (r"\b(?:di (?:quelle|queste|altre)|(?:delle|dalle)(?: altre)?"
                     r"|dell['’]altra) PR\b")
        action = r'(?<!non )\b(?:esegu\w*|complet\w*|fare|svolg\w*)\b'
        self.assertNotRegex(self.prose,
                            rf'(?i){action}[^.!?]*\bpass[oi]\b[^.!?]*{other_prs}'
                            rf'|\bpass[oi]\b[^.!?]*{other_prs}[^.!?]*{action}',
                            'Do not instruct readers to run other PRs’ host steps here')

    def test_auto_pin_is_disabled_at_start_and_stays_off_at_close(self):
        after_start = self.prose.split(self.START, 1)[-1].split(self.CURRENT, 1)[0]
        auto_off = re.escape(self.AUTO_OFF)
        self.assertRegex(after_start,
                         r'(?i)\b(?:manutenzione aperta e servizio fermo'
                         r'|servizio fermo e manutenzione aperta)\b'
                         rf'[^.!?]*(?<!non )\b(?:imposta|scrive)\b[^.!?]*{auto_off}'
                         r'[^.!?]*\boverlay\b',
                         'Set [pin] auto = false in the overlay at the start with service stopped')
        self.assertRegex(after_start, r'(?i)\bmodifica\b[^.!?]*\bdal riavvio del servizio\b',
                         'The change to [pin] takes effect when the service restarts')
        before_cleanup, _, after_cleanup = self.prose.partition(self.CLEANUP)
        before_end, end, after_end = after_cleanup.partition(self.END)
        self.assertTrue(end, 'The main procedure must close maintenance after cleanup')
        self.assertRegex(before_end,
                         rf'(?i)(?<!non )\b(?:lasciare|tenere|mantenere)\s+{auto_off}',
                         'Leave [pin] auto = false when closing maintenance')
        later_maintenance = (r"(?i)\briattiv\w* il pin automatico\b[^.!?]*"
                             r"\b(?:più avanti|in seguito|successivamente)\b[^.!?]*"
                             r"\bmanutenzione (?:a parte|separata)\b[^.!?]*"
                             r"\bdopo aver verificato\b[^.!?]*"
                             r"\bpassi sull['’]host dei merge fino alla testa di `main`"
                             rf"[^.!?]*{re.escape(self.GENERAL_RULE)}")
        after_end, reenable_count = re.subn(later_maintenance, '', after_end, count=1)
        self.assertEqual(reenable_count, 1,
                         'Defer re-enabling to separate maintenance after checking host steps '
                         'through main’s head under the general rule')
        before_cleanup = before_cleanup.replace(self.AUTO_PIN_SCOPE, '', 1)
        before_cleanup = re.sub(self.STATUS_HOLDS, '', before_cleanup, count=1)
        self.assertNotRegex(f'{before_cleanup} {before_end} {after_end}',
                            r'(?i)\[pin\]\s+auto\s*=\s*true\b'
                            r'|\briattiv\w* il pin automatico\b',
                            'Only the pre-merge rule, status description and separate '
                            'maintenance may mention [pin] auto = true')

    def test_failed_step_leaves_maintenance_open(self):
        self.assertRegex(
            self.prose, r"(?i)(?:\b(?:passo|passaggio)\b[^.!?]*\bfall\w*\b|in caso di errore)"
            r"[^.!?]*\bprima della chiusura\b[^.!?]*"
            r"(?:lascia\w* aperta la manutenzione|manutenzione (?:resta|rimane) aperta)",
            'A step that fails before closing must leave maintenance open for the operator')
        before_step = self.prose.split('1. **Prima del pin**', 1)[0]
        reopen = re.search(
            r'(?i)\bse `maintenance end` fallisce con il messaggio '
            r'«la manutenzione è tolta, il servizio no», '
            r'prima di (?:intervenire|ogni intervento),? (?:riaprire|aprire di nuovo) '
            r'la manutenzione (?:eseguendo|con) `maintenance start` '
            r"con lo stesso titolo dell['’]apertura(?: \([^.!?]*\))?\.", before_step)
        self.assertIsNotNone(reopen, 'Reopen with the original title before intervening')
        after_reopen = before_step[reopen.end():]
        self.assertRegex(after_reopen,
                         r'(?i)^ proseguire (?:solo|soltanto) se `maintenance start` esce con '
                         r'codice 0(?=[.!?:])',
                         'Continue after reopening only if maintenance start exits with code 0')
        self.assertRegex(after_reopen,
                         r"(?i)(?:^|[.!?])\s+(?:riferire|segnalare|riportare) "
                         r"all['’]operatore ogni altro esito\b",
                         'Report every other maintenance start outcome to the operator')

    def test_main_rollback_restores_arguments_before_closing_maintenance(self):
        rollback = self.prose.split('**Rollback.**', 1)[-1]
        pin = f'{self.HOST} pin <sha12 di prima>'
        before_pin, found_pin, after_pin = rollback.partition(pin)
        self.assertTrue(found_pin, 'Rollback on main must pin <sha12 di prima>')
        before_end, found_end, _ = after_pin.partition(self.END)
        self.assertTrue(found_end, 'Rollback on main must close maintenance after the rollback pin')
        restore = (r"(?=[^.!?]*\boverlay\b)(?=[^.!?]*\bargomenti\b)"
                   r"[^.!?]*\b(?:rimet\w*|ripristin\w*|reinser\w*)\b")
        self.assertNotRegex(before_pin, rf'(?i){restore}',
                            'Do not restore arguments before pinning the previous copy')
        self.assertRegex(before_end,
                         rf'(?i)\bdopo (?:il pin|aver fissato la copia di prima)\b{restore}',
                         'Restore arguments in the overlay after the rollback pin and before end')
        auto_off = re.escape(self.AUTO_OFF)
        self.assertRegex(before_end,
                         rf"(?i)(?<!non )\b(?:(?:lasciare|tenere|mantenere)\s+{auto_off} "
                         r"nell['’]overlay \(impostarlo,? se nel frattempo è stato riattivato\)"
                         rf"|verificare che nell['’]overlay ci sia {auto_off}, "
                         r"impostarlo se manca)\.",
                         'Keep auto-pin off at rollback, and turn it off again if re-enabled')

    def test_tag_upgrade_and_rollback_follow_666(self):
        tag = self.prose.split(self.MAIN, 1)[0]
        tag = tag.split('**Progetti con `SOURCE_REF`.**', 1)[-1]
        upgrade, _, rollback = tag.partition('[rollback del tag]')
        self.assertRegex(upgrade, r'(?i)(?<!non )\brichiede un tag di partenza con #705\b')
        tag_check = ("git -C <checkout> show '<tag di prima>:ops/host/migrate.md' | "
                     "grep -xF \"## La manutenzione dell'host (#705)\"")
        self.assertRegex(
            upgrade, r'(?i)\bprima del passo 1 della \[procedura del tag[^\]]*\]'
            r'\(#un-progetto-con-la-sorgente-a-un-tag-nuovo-666\)[^.!?]*'
            rf'`{re.escape(tag_check)}`',
            'Check #705 on the starting tag from the operator checkout before tag step 1')
        self.assertRegex(upgrade, r'(?i)\bse non stampa nulla, fermarsi e passare prima '
                         r'a un tag con #705\b.*?\bcon la procedura del tag\b',
                         'Upgrade to a tag with #705 before following this section')
        start = f'{self.HOST} maintenance start'
        self.assert_in_order(upgrade, tag_check, start)
        before_start = upgrade.split(start, 1)[0]
        self.assertRegex(before_start,
                         r'(?i)(?:^|[.!?] )(?![^.!?]*\b(?:dopo|non ricavare)\b)'
                         r'(?=[^.!?]*\bricavare i titoli\b)'
                         r'(?=[^.!?]*\bprima del passo 1\b)'
                         r'(?=[^.!?]*\bprocedura del tag\b)'
                         r'[^.!?]*\bcomando che la procedura dà prima del suo passo 1\b',
                         'Get the section titles from the command before tag step 1 (#730)')
        self.assertRegex(before_start,
                         r'(?i)(?:^|[.!?] )(?=[^.!?]*\btitoli\b)'
                         r'(?=[^.!?]*\bsenza (?:il prefisso )?`## `)'
                         r'(?=[^.!?]*\buna sola riga\b)'
                         r'[^.!?]*\bun (?:unico|solo) argomento[ ,]+(?:di )?'
                         r'(?:al massimo|al più|non più di) 300 caratteri\b',
                         'Pass the titles without heading markers on one line in one argument '
                         'of at most 300 characters')
        # #730: step 1 of the tag procedure opens the maintenance itself, so this section
        # delegates the opening to it and does not open it a second time before step 1.
        self.assertRegex(upgrade, r'(?i)\bla manutenzione si apre una sola volta: la apre come '
                         r'root il passo 1 della procedura del tag, con '
                         rf'`{re.escape(start)} "<sezioni>"`',
                         'Open maintenance once, at step 1 of the tag procedure')
        self.assertRegex(upgrade, r'(?i)\bnon aprirla anche prima del passo 1\b',
                         'Do not open maintenance a second time before tag step 1')
        self.assertNotRegex(upgrade, r'(?i)(?<!non )\baprire la manutenzione con `'
                            rf'{re.escape(start)}[^`]*`[^.!?]*\bprima del passo 1\b',
                            'Do not prescribe opening maintenance before tag step 1')
        self.assertEqual(upgrade.count(start), 1)
        self.assertNotIn('rm <COORDINATION_DIR>/rest/maintenance', self.prose)
        self.assertNotRegex(self.prose, r'(?i)(?=[^.!?]*\bsupervisore\b)'
                            r'[^.!?]*\b(?:concord\w*|accord\w*)\b')
        after_start = upgrade.split(start, 1)[1]
        self.assertRegex(after_start,
                         r'(?:^|[.!?]\s+)(?:Eseguire il passo 1|Il passo 1 qui sotto si esegue)\b'
                         r"[^.!?]*\bdopo l['’](?:ultimo|ultima esecuzione di) "
                         r'(?:`setup-project\.sh` o `setup-devloop\.sh`|'
                         r'`setup-devloop\.sh` o `setup-project\.sh`) '
                         r'del passo 3 della procedura del tag\b'
                         r'(?![^.!?]*\bdopo il pin del passo 5\b)'
                         r'(?=[^.!?]*\ba servizio fermo\b)'
                         r'(?=[^.!?]*\bprima del pin del passo 5\b)'
                         r'[^.!?]*\brileggendo `<DEVLOOP_PATH>` a quel punto\b',
                         'Run advisory step 1 and re-read DEVLOOP_PATH after the last setup '
                         'in tag step 3, with the service stopped and before the pin in step 5')
        self.assertRegex(after_start, r'(?:^|[.!?]\s+)Eseguire il passo 2\b[^.!?]*'
                         r'\b(?:(?:fra|tra) i passi 5 e 6|'
                         r'dopo il passo 5,? (?:e )?prima del passo 6)\b',
                         'Run advisory step 2 after tag step 5 and before tag step 6')
        overlay_change = (r"(?:(?:la modifica|le modifiche|aver completato le modifiche) "
                          r"(?:all|dell)['’]overlay|"
                          r"l['’]aggiornamento dell['’]overlay|"
                          r"aver (?:modificato|aggiornato) l['’]overlay)")
        step_and_overlay = rf'\bal passo 6\b,? dopo {overlay_change}\b,?'
        close = r'(?<!non )\bchiudere\b'
        close_upgrade = (rf'(?i)({step_and_overlay} {close}|{close} {step_and_overlay})'
                         rf' con `{re.escape(self.END)}`')
        self.assertRegex(upgrade, close_upgrade,
                         'Close maintenance after the overlay changes in tag step 6')
        self.assertRegex(rollback,
                         r'(?i)(?<!non )\briaprire la manutenzione prima di iniziare\b'
                         r',? (?:solo )?se è già stata chiusa\b',
                         'Reopen maintenance before starting the rollback if it was closed')
        close_rollback = (r'(?i)\bal passo 6 del rollback, dopo il ripristino degli argomenti, '
                          r'chiudere con `maintenance end`')
        self.assertRegex(rollback, close_rollback,
                         'Close maintenance after restoring the overlay arguments in rollback')
        no_restart = r'\bnon eseguire (?:né )?`maintenance end` né `systemctl start`'
        prohibition = (rf'(?i)\bprima del passo 6,? {no_restart}'
                       rf'|{no_restart},? prima del passo 6\b')
        self.assertRegex(tag, prohibition, 'Do not restart before tag step 6')
        allowed_start = r'(?i)\bal posto di `systemctl start(?: <SERVICE_NAME>)?`'
        other_commands = re.sub(close_upgrade, r'\1', upgrade, count=1) + re.sub(
            close_rollback, '', rollback, count=1)
        other_commands = re.sub(prohibition, '', other_commands, count=1)
        other_commands = re.sub(allowed_start, '', other_commands)
        restart = r'\b(?:maintenance\s+end|systemctl\s+(?:-\S+\s+)*(?:re)?start)\b'
        self.assertNotRegex(other_commands, restart,
                            'Restart the service only by closing maintenance at tag step 6')
        self.assertNotRegex(self.prose, r'(?i)\bresume\b|#685\b')
        tag_pin = f'{self.HOST} pin <tag di prima>'
        self.assertRegex(
            re.split(close_rollback, rollback, maxsplit=1)[0],
            r"(?i)(?<!non )\b(?:rimet\w*|ripristin\w*|reinser\w*)\b"
            r"[^.!?]*\bargomenti\b[^.!?]*"
            rf"\bdopo `{re.escape(tag_pin)}`[^.!?]*\bprima (?:dell['’]avvio|di (?:ri)?avviare)\b",
            'Restore arguments after pinning the previous tag and before starting the service')

    def test_default_project_parameters(self):
        self.assertIn('Se `PROJECT` è vuoto, il file è `params-_default.env` e il comando '
                      'prende `--project _default`.', self.prose)

    def test_check_git_version_with_service_path_from_clone(self):
        step = self.prose.split('1. **Prima del pin**', 1)[-1].split('2. **Dopo il pin', 1)[0]
        instructions = step.split('```bash', 1)[0]
        self.assertRegex(instructions, r'(?i)\bgit 2\.38\b',
                         'Step 1 must require git 2.38 or later')
        self.assertRegex(instructions, r'(?i)\bogni componente di `DEVLOOP_PATH` deve essere '
                         r'una directory assoluta\b',
                         'Require an absolute directory for every DEVLOOP_PATH component')
        self.assertIn('Un componente vuoto (`::`, `:` iniziale o finale) vale come la '
                      'directory corrente', instructions)
        setup = 'sudo bash ops/host/setup-project.sh --params <parametri>'
        source_check = 'Per i progetti con `SOURCE_REF`'
        before_source, _, source = instructions.partition(source_check)
        self.assertIn("Se l'agent dell'host trova un componente relativo o vuoto, si ferma e lo "
                      "segnala all'operatore.", before_source)
        main_stop = re.search(
            r'(?i)(?:^|[.!?] )(?=[^.!?]*\bprogetti che seguono `main`)'
            r'(?=[^.!?]*\bse un componente è relativo o vuoto\b)'
            r'[^.!?]*(?<!non )\bfermarsi\b[^.!?]*\.', before_source)
        self.assertIsNotNone(main_stop, 'Stop on main if a PATH component is relative or empty')
        warning = ('`setup-project.sh` a una revisione sola. Gli script che esegue non '
                   'girano sempre insieme, e il rilancio può riportare indietro o avanti i '
                   "sudoers, le copie di root di `ops/` e il comando condiviso dell'host.")
        main_warning = re.search(r'(?:^|(?<=[.!?] ))(?:Non rilanciare|Evitare di rilanciare) '
                                 rf'{re.escape(warning)}', before_source)
        self.assertIsNotNone(main_warning, 'Warn projects following main against rerunning setup')
        self.assert_in_order(
            before_source, main_stop[0],
            'La correzione di `DEVLOOP_PATH` è fuori da questa sezione.',
            "L'operatore lo corregge con la procedura che lo installa, poi riprende dal passo 1.",
            main_warning[0])
        self.assertNotRegex(before_source.replace(main_warning[0], '', 1),
                            r'(?i)\bsetup-[\w-]+\.sh\b|\bsetup\b',
                            'The warning is the only mention of setup for projects following main')
        self.assertTrue(source.startswith(
            ", se un componente è relativo o vuoto, l'operatore corregge `DEVLOOP_PATH` in "
            '`<parametri>` e usa `<checkout del tag>` come nella procedura del tag.'))
        tag_checkout = ('Proseguire solo se `git -C <checkout del tag> describe --tags '
                        '--exact-match HEAD` stampa `<tag nuovo>` e `git -C <checkout del tag> '
                        'status --porcelain` riesce e non stampa nulla.')
        tag_setup = (f"Dalla radice del checkout verificato, l'operatore riesegue `{setup}` "
                     '(con `--coordinator` se il progetto ha il coordinatore, come al passo 3 '
                     'della procedura del tag), prima con `--dry-run`')
        absolute_params = re.search(
            r'(?i)(?:^|[.!?] )(?:per `<parametri>` usare un percorso assoluto|'
            r'usare un percorso assoluto per `<parametri>`)\.', source)
        self.assertIsNotNone(absolute_params, 'Require an absolute path for <parametri>')
        tag_check = re.search(r'(?i)(?:^|(?<=[.!?] ))(?:Ripetere|Eseguire di nuovo) il passo 4 '
                              r'della procedura del tag \(`check-host\.sh`\)\.', source)
        self.assertIsNotNone(tag_check, 'Repeat tag step 4 unconditionally after rerunning setup')
        reread = re.search(r"(?i)\bl['’]operatore rilegge `<DEVLOOP_PATH>` dal file rigenerato "
                           r'e (?:poi )?ripete (?:il controllo|la verifica)\b', source)
        self.assertIsNotNone(reread, 'Reread the regenerated PATH and repeat the check')
        self.assertEqual(source[tag_check.end():reread.start()].strip(), '',
                         'Reread the regenerated PATH immediately after repeating tag step 4')
        self.assertEqual(source[reread.end():].strip(), '.', 'End after repeating the PATH check')
        self.assertEqual(source.count('--dry-run'), 1,
                         'Mention --dry-run only in the tag setup instruction')
        commands = ROOT_STEPS.commands(self.section, inline=False)
        git_version = 'sudo -u <DEVLOOP_USER> -H env PATH=<DEVLOOP_PATH> git --version'
        self.assert_in_order(step, main_stop[0], source_check, tag_checkout, tag_setup,
                             absolute_params[0], tag_check[0], reread[0], git_version)
        self.assertEqual(step.count(setup), 1)
        self.assertIn(git_version, commands, 'Check git as DEVLOOP_USER with the service PATH')
        self.assert_in_order('\n'.join(commands), 'cd <DEVLOOP_CLONE>', git_version)
        after_version = step.partition(f'{git_version} ```')[2]
        self.assertRegex(after_version, r'(?i)^\s*se la versione è precedente, '
                         r'aggiornare git prima del pin[.!?]',
                         'Require a Git update before pinning if the version is older')

    def test_overlay_search_shows_flags_and_operator_handles_overlay(self):
        commands = ROOT_STEPS.commands(self.section, inline=False)
        flag_pattern = ("'--(setting-sources|mcp-config|plugin-dir|plugin-url|add-dir)"
                        "([^[:alnum:]_-]|$)'")
        flags_only = "grep -oE '^[0-9]+:--[[:alnum:]_-]+'"
        self.assertIn(f'grep -noE -- {flag_pattern} <STATE_DIR>/config.local.toml | {flags_only}',
                      commands, 'Print only the overlay line numbers and the five flag names')
        step = self.prose.split('1. **Prima del pin**', 1)[-1].split('2. **Dopo il pin', 1)[0]
        self.assertRegex(step,
                         r"(?i)\bagent dell['’]host\b[^.!?]*(?<!non )\bsi limita\b"
                         r'[^.!?]*\bpipeline\b[^.!?]*(?<!non )(?<!non ne )'
                         r'\b(?:riporta|riferisce)\b[^.!?]*\boutput\b',
                         'The host agent must run only the pipeline and report its output')
        self.assertNotRegex(step,
                            r"(?i)\bagent dell['’]host\b[^.!?]*(?<!non )\blegge l['’]overlay\b")
        self.assertRegex(step,
                         r"(?i)\bnessun output\b[^.!?]*\bcodice di uscita 1\b[^.!?]*"
                         r"(?<!non )\bè normale\b[^.!?]*\b(?:solo|soltanto)\b[^.!?]*"
                         r"\bassenza di corrispondenze letterali\b",
                         'Empty output with exit 1 only indicates a lack of literal matches')
        self.assertNotRegex(step, r"(?i)(?<!non )\bdimostra l['’]assenza\b")
        self.assertRegex(step, r'(?i)\bi flag scritti con escape TOML sfuggono alla ricerca\b',
                         'Mention that the literal search misses flags written with TOML escapes')
        error = re.search(r'(?i)(?:^|[.!?]\s+)(?=[^.!?]*\berror\w*\b)'
                          r'(?=[^.!?]*`grep`)(?=[^.!?]*\bstderr\b)[^.!?]*'
                          r'(?<!non )\b(?:fa(?:nno)? fallire il passo|il passo fallisce)\b', step)
        self.assertIsNotNone(error, 'A grep error on stderr must fail the step')
        after_error = step[error.end():]
        report = re.search(r"(?i)(?<!non )\b(?:rifer\w*|segnal\w*|riport\w*)\b"
                           r"[^.!?]*\ball['’]operatore\b", after_error)
        self.assertIsNotNone(report, 'Report the failed grep step to the operator')
        self.assertRegex(after_error[report.end():],
                         r"(?i)\bl['’]operatore\b[^.!?]*(?<!non )"
                         r"\b(?:esamina|ispeziona|controlla)\b[^.!?]*\b(?:comunque|sempre)\b"
                         r"[^.!?]*\boverlay\b[^.!?]*\b(?:modifica|aggiorna|toglie|rimuove)\b",
                         'The operator must inspect and change the overlay even with no matches')

    def test_cleanup_evidence_is_examined_by_the_operator(self):
        normalized = '\n\n'.join(' '.join(part.split()) for part in self.section.split('\n\n'))
        cleanup = normalized.rsplit(f'`{self.CLEANUP}`', 1)[-1].split('**Rollback.**', 1)[0]
        paragraphs = cleanup.split('\n\n')
        self.assertRegex(' '.join(paragraphs),
                         r"(?i)\bl['’]operatore\b[^.!?]*\besamina le evidenze\b",
                         'The operator must examine the evidence')
        report = next((paragraph for paragraph in paragraphs if re.search(
            r"(?i)\bagent dell['’]host\b", paragraph)), '')
        self.assertRegex(report,
                         r"(?i)\bagent dell['’]host\b[^.!?]*\b(?:riporta|riferisce)\b"
                         r'(?=.*\boutput del comando\b)'
                         r'(?=.*\b(?:codice|stato) di uscita\b)',
                         'The host agent must report cleanup output and exit status')
        self.assertRegex(report, r'(?i)\bsenza aprire i file (?:delle|di) evidenz[ae]\b',
                         'The host agent must leave the evidence files unopened')

    def test_move_adrs_before_pinning(self):
        self.assertRegex(
            self.prose, r"(?i)\bprima del pin\b[^.!?]*\bl['’]operatore\b"
            r'[^.!?]*`prompts\.adr\.dir`[^.!?]*'
            r'\bdirectory fuori da quei percorsi\b[^.!?]*`\[merge\] operator_only_paths`',
            'Before pinning, set prompts.adr.dir outside the reserved CLI paths and allowlist it')
        self.assertRegex(
            self.prose, r'(?i)\bGli ADR devono (?:essere|trovarsi) già nella nuova directory'
            r' sul branch base\b'
            r'[^.!?]*\. [^.!?]*\bspostarli prima\b[^.!?]*\bpreflight\b',
            'Move the ADRs to the new directory on the base branch before pinning for preflight')


class TagUpgradeGuideTests(unittest.TestCase):
    """ops/host/migrate.md, "Un progetto con la sorgente a un tag nuovo (#666)", and the releases
    of devloop in the guide: the steps in their order, the links, and the command that lists the
    sections of migrate.md added between two tags."""

    HEADING = '## Un progetto con la sorgente a un tag nuovo (#666)'
    ANCHOR = 'migrate.md#un-progetto-con-la-sorgente-a-un-tag-nuovo-666'

    def section(self):
        return ROOT_STEPS.section(self.HEADING)

    def releases(self):
        text = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        start = text.index('\n#### Releases of devloop\n')
        return text[start:text.index('\n#### ', start + 1)]

    def test_the_steps_are_in_order(self):
        section = ' '.join(self.section().split())
        steps = ['1. **Fermare il loop**', 'systemctl stop <SERVICE_NAME>',
                 '2. **Il tag nuovo nei parametri**', 'SOURCE_REF=<tag nuovo>',
                 '3. **Le sezioni introdotte fra i due tag.**',
                 'ops/host/setup-project.sh --params <parametri>',
                 '4. **La verifica**', 'ops/host/check-host.sh --params <parametri>',
                 '5. **Il pin del tag nuovo**', '`devloop --project <progetto> pin <tag nuovo>`',
                 '6. **L\'avvio del servizio**', 'systemctl start <SERVICE_NAME>',
                 '7. **Le sessioni dei ruoli**',
                 'ops/host/start-role.sh --params <parametri> supervisor',
                 'ops/host/start-role.sh --params <parametri> coordinator', '**Rollback.**']
        positions = [section.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))

    def test_the_shared_files_of_the_host_are_described(self):
        # #916: the procedure of the tag says that its setup keeps the newer devloop command and
        # units of the maintenance, how the versions compare, when --replace-newer serves, and
        # what to do with a tag from before #916; the section of the one-time step has them too.
        section = ' '.join(self.section().split())
        before = section[:section.index('1. **Fermare il loop**')]
        for phrase in ("**Il comando dell'host e le unità della manutenzione (#916).**",
                       '`# devloop-shared-version: N`', 'confrontate come numeri',
                       '`--replace-newer`', '(#733)', 'Un `<tag nuovo>` senza #916',
                       'subito dopo il suo setup del passo 3 si riesegue `setup-devloop.sh` dal '
                       'checkout più nuovo dell\'host, con i parametri del suo progetto e con '
                       '`--replace-newer`',
                       'senza l\'opzione il checkout più nuovo li conserva con un avviso',
                       'Il setup dal checkout del tag non usa `--replace-newer`',
                       '(#le-versioni-dei-file-condivisi-dellhost-916)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, before)
        self.assertNotIn('La procedura non usa `--replace-newer`', before)
        shared = ' '.join(ROOT_STEPS.section(
            "## Le versioni dei file condivisi dell'host (#916)").split())
        for phrase in ('parte da 1 e cresce di 1 a ogni cambio del file',
                       'un file assente si installa',
                       'una versione installata uguale o più vecchia si tratta come prima',
                       'Il verdetto è lo stesso con `--dry-run`',
                       '**Quando usare `--replace-newer`.**',
                       'Non si esegue il setup da un tag più vecchio della copia installata',
                       'setup-devloop.sh --params <parametri> --replace-newer',
                       'check-host.sh --params <parametri> --no-apps', 'maintenance end'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, shared)
        # The recovery after the setup from a tag from before #916, which leaves the three files
        # without the version line: from the newest checkout, with --replace-newer, which the
        # setup needs to replace a file without a readable version.
        tag = shared[shared.index('**Un tag di prima di #916**'):
                     shared.index('Il passo è uno per host')]
        recovery = ['senza la riga della versione',
                    'dal checkout più nuovo dell\'host, con i parametri del suo progetto e **con '
                    '`--replace-newer`**',
                    '`ATTENZIONE` sono `… non ha una versione leggibile …`',
                    'ci si ferma e si chiede all\'operatore',
                    'non dà più nessuna riga `ATTENZIONE` per i tre file',
                    'setup-devloop.sh --params <parametri> --dry-run sudo',
                    'setup-devloop.sh --params <parametri> --replace-newer --dry-run',
                    'setup-devloop.sh --params <parametri> --replace-newer sudo',
                    '--replace-newer sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh '
                    '--params <parametri> --dry-run ```',
                    'Il setup ordinario di un progetto al suo tag resta senza l\'opzione']
        positions = [tag.index(phrase) for phrase in recovery]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('dopo il setup da un tag di prima di #916',
                      shared[shared.index('**Quando usare `--replace-newer`.**'):])
        readme = ' '.join((ROOT / 'ops/README.md').read_text(encoding='utf-8').split())
        self.assertIn('si riesegue subito dopo `setup-devloop.sh` dal checkout più nuovo '
                      'dell\'host con `--replace-newer`', readme)

    def test_the_sections_are_listed_before_step_1_for_the_maintenance(self):
        # #730: the maintenance opens with the titles of the sections (#705), so the command that
        # lists them runs before the service stops, with the checkout of the new tag ready.
        section = ' '.join(self.section().split())
        listing = "git -C <checkout> show '<tag nuovo>:ops/host/migrate.md' | grep '^## '"
        worktree = "git -C <checkout> worktree add --detach <checkout del tag> '<tag nuovo>'"
        start = 'devloop --project <progetto> maintenance start "<sezioni>"'
        step1 = section.index('1. **Fermare il loop**')
        step3 = section.index('3. **Le sezioni introdotte fra i due tag.**')
        step4 = section.index('4. **La verifica**')
        self.assertEqual(section.count(listing), 1)
        self.assertLess(section.index(worktree), section.index(listing))
        self.assertLess(section.index(listing), step1)
        self.assertNotIn('prima del passo 3', section)
        before = section[:step1]
        for phrase in ('**Le sezioni da eseguire, prima del passo 1 (#730).**',
                       'prima di fermare il servizio', 'senza il prefisso `## `',
                       'su una sola riga', 'al massimo 300 caratteri',
                       '`Un progetto con la sorgente a un tag nuovo (#666)`',
                       "grep -xF \"## La manutenzione dell'host (#705)\"",
                       '(#ogni-cambio-con-un-passo-sullhost)', start,
                       "ci si ferma e si chiede all'operatore"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, before)
        self.assertIn(start, section[step1:section.index('2. **Il tag nuovo nei parametri**')])
        self.assertIn('il comando prima del passo 1', section[step3:step4])
        step6 = section[section.index("6. **L'avvio del servizio**"):
                        section.index('7. **Le sessioni dei ruoli**')]
        self.assertIn('al posto di `systemctl start` si chiude con `devloop --project <progetto> '
                      'maintenance end`', step6)
        rollback = section[section.index('**Rollback.**'):]
        self.assertIn('nella manutenzione del passo 1', rollback)

    def test_a_tag_with_705_runs_inside_one_maintenance_rollback_included(self):
        # #731: with an earlier tag that has #705, step 1 opens the maintenance in place of
        # `systemctl stop`, the sections of step 3 neither open nor close it, step 6 closes it with
        # `maintenance end` in place of `systemctl start`, and so does the rollback; with an earlier
        # tag without #705 the steps keep `systemctl stop` and `systemctl start`.
        section = ' '.join(self.section().split())
        start = 'devloop --project <progetto> maintenance start "<sezioni>"'
        end = 'devloop --project <progetto> maintenance end'
        step = lambda n, m: section[section.index(f'{n}. **'):section.index(f'{m}. **')]
        step1 = step(1, 2)
        self.assertLess(step1.index('systemctl stop <SERVICE_NAME>'),
                        step1.index('con un tag di prima che contiene #705'))
        self.assertLess(step1.index('con un tag di prima che contiene #705'), step1.index(start))
        self.assertIn('la manutenzione resta aperta fino al passo 6', step1)
        step3 = step(3, 4)
        rule = step3[step3.index('**La manutenzione delle sezioni** (#731)'):]
        rule = rule[:rule.index('Da v0.2.0 a v0.3.0')]
        for phrase in ('non si fanno lì', '`maintenance start`', '`maintenance end`',
                       '`systemctl stop` e il `systemctl start`',
                       'nella manutenzione aperta al passo 1, che chiude solo il passo 6',
                       'un secondo `maintenance start` si rifiuta', 'prima del pin del passo 5'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rule)
        step6 = step(6, 7)
        self.assertLess(step6.index('systemctl start <SERVICE_NAME>'), step6.index(end))
        self.assertIn('Con la manutenzione aperta al passo 1, al posto di `systemctl start`', step6)
        rollback = section[section.index('**Rollback.**'):]
        for phrase in ('nella manutenzione del passo 1 se è stata aperta',
                       '`maintenance start` e le stesse `<sezioni>` se è già chiusa',
                       'il rollback di una sezione non apre né chiude la manutenzione',
                       f'il passo 6 del rollback la chiude con `{end}` al posto di '
                       '`systemctl start <SERVICE_NAME>` (#731)',
                       'con un tag di prima senza #705 resta `systemctl start <SERVICE_NAME>`'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rollback)
        self.assertLess(rollback.index('pin <tag di prima>'), rollback.index(end))
        # The general rule points a project with SOURCE_REF to the procedure, and so does the
        # guide.
        rule = ROOT_STEPS.section('### Ogni cambio con un passo sull\'host')
        rule = ' '.join(rule.split())
        self.assertIn('Con un tag che la contiene, la [procedura del '
                      'tag](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666) apre la manutenzione '
                      'al passo 1 e la chiude al passo 6, rollback compreso (#731).', rule)
        guide = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        source = guide[guide.index('\n#### Installation source\n'):]
        source = ' '.join(source[:source.index('\n#### ', 1)].split())
        self.assertIn('all of it runs inside one maintenance, opened in place of the stop and '
                      'closed with `maintenance end` in place of the start, rollback included '
                      '(#731)', source)

    def test_the_sections_of_step_3_are_brought_to_the_project(self):
        # The sections written for the installation of devloop (#583, #607) are not run as they
        # are: the scripts with --params, the values of the parameters, no pin or start there.
        section = ' '.join(self.section().split())
        step3 = section[section.index('3. **Le sezioni introdotte'):section.index('4. **La verifica')]
        for phrase in ('non si eseguono come sono', 'con `--params <parametri>`',
                       'cioè i parametri dell\'installazione di devloop',
                       '`DEVLOOP_CLONE`', '`DEVLOOP_USER`', '`<SERVICE_NAME>`',
                       '`devloop --project <progetto> <sottocomando>`',
                       '(#mappa-delle-sostituzioni-dei-testi-pubblicati-583)',
                       '(#autorizzazione-del-coordinatore-607)',
                       '`devloop --project <progetto> setup`', 'ci si ferma'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, step3)
        self.assertNotIn('come quel file le ha', step3)

    def test_the_roles_start_from_a_checkout_of_the_tag(self):
        # start-role.sh reads the runbook of its own checkout: the sessions start from a worktree
        # at the new tag, and the rollback brings it back to the earlier tag.
        section = ' '.join(self.section().split())
        self.assertIn("git -C <checkout> worktree add --detach <checkout del tag> '<tag nuovo>'",
                      section)
        step7 = section[section.index('7. **Le sessioni dei ruoli**'):]
        for phrase in ('git -C <checkout del tag> describe --tags --exact-match HEAD',
                       "diff --stat '<tag nuovo>' origin/main -- docs/devloop/roles/",
                       'sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> '
                       'supervisor',
                       'sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> '
                       'coordinator',
                       "git -C <checkout del tag> checkout --detach '<tag di prima>'"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, step7)
        self.assertNotIn('<checkout>/ops/host/start-role.sh', section)

    def test_every_script_of_the_project_runs_from_the_checkout_of_the_tag(self):
        # #687: the scripts install the root copies of ops/ from the checkout they run from, so
        # for a project with SOURCE_REF every one of them runs from the checkout of the tag, and
        # migrate.md, the guide and ops/README.md say the same.
        section = ' '.join(self.section().split())
        self.assertNotIn('<checkout>/ops/host/', section)
        self.assertNotIn('checkout --detach origin/main', section)
        for phrase in ('sudo bash <checkout del tag>/ops/host/setup-project.sh --params '
                       '<parametri>',
                       'sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri>',
                       'ok: il checkout di questo script è al tag <tag nuovo> fissato',
                       '`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        migrate = (OPS / 'host/migrate.md').read_text(encoding='utf-8')
        intro = ' '.join(migrate[:migrate.index('\n## ')].split())
        self.assertIn('**Un progetto fermo a un tag (#687).**', intro)
        self.assertIn('le applica al tag successivo che le contiene', intro)
        self.assertIn('(#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)', intro)
        # Each section run "per ogni progetto dell'host" points to the procedure.
        heads = re.findall(r"\*\*per ogni progetto dell'host\*\*[^:]*:", ' '.join(migrate.split()))
        self.assertGreaterEqual(len(heads), 5)
        for head in heads:
            with self.subTest(head=head):
                self.assertIn('con `SOURCE_REF` al tag successivo', head)
                self.assertIn('(#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)', head)
        guide = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        start = guide.index('\n#### Installation source\n')
        source = ' '.join(guide[start:guide.index('\n#### ', start + 1)].split())
        self.assertIn('**Everything from the checkout of the tag** (#687)', source)
        self.assertIn('never from one on `main`', source)
        readme = ' '.join((OPS / 'README.md').read_text(encoding='utf-8').split())
        self.assertIn('**Gli script di un progetto con `SOURCE_REF` dal checkout del suo tag** '
                      '(#687)', readme)
        self.assertIn('mai da uno su `main`', readme)

    def test_the_section_has_no_value_of_a_real_host(self):
        section = self.section()
        for value in ('/home/', '/var/lib/', '/etc/', '/root/', '/usr/local/', 'widget'):
            with self.subTest(value=value):
                self.assertNotIn(value, section)

    def test_the_documents_link_the_section_and_the_releases(self):
        quickstart = (ROOT / 'docs/devloop/quickstart.md').read_text(encoding='utf-8')
        later = quickstart[quickstart.index('\n## Later\n'):]
        first = later[later.index('- **A new version of devloop**'):]
        first = first[:first.index('\n- ')]
        self.assertIn(f'(../../ops/host/{self.ANCHOR})', first)
        self.assertIn('(guide.md#releases-of-devloop)', first)
        self.assertNotIn('step 8', first)
        guide = (ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        for heading in ('#### Installation source', '#### Rollback', '#### Releases of devloop'):
            start = guide.index(f'\n{heading}\n')
            with self.subTest(heading=heading):
                self.assertIn(f'(../../ops/host/{self.ANCHOR})',
                              guide[start:guide.index('\n#### ', start + 1)])
        self.assertIn('(../../docs/devloop/guide.md#releases-of-devloop)', self.section())

    def test_the_releases_say_who_when_and_how(self):
        releases = ' '.join(self.releases().split())
        for phrase in ('The operator creates and pushes the tag', 'no `contents: write` permission',
                       'at least an hour', 'no `Traceback` and no `ALERT:` in `run.log`',
                       '`v0.MINOR.PATCH`', 'The tag is annotated',
                       "git tag -a '<new tag>' <commit> --cleanup=verbatim -F <message file>",
                       "git push origin '<new tag>'", 'notes the new tag in the project\'s journal'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, releases)

    @unittest.skipIf(BASH is None or shutil.which('git') is None, 'bash or git is not installed')
    def test_the_command_lists_the_sections_added_between_two_tags(self):
        # The command of step 3 of the procedure and that of the releases, on a repository with
        # two tags: the titles the new tag adds, in the order of its file, without the procedure.
        def command(text, start):
            block = next(b for b in re.findall(r'```bash\n(.*?)```', text, re.S)
                         if 'grep -vxF -f' in b)
            block = re.sub(r'\\\n\s*', '', block)
            line = next(line for line in block.splitlines() if line.strip().startswith(start))
            return re.sub(r'\s+#[^\']*$', '', line.strip())

        old = '# Migrazione\n\n## Primo passo (#1)\n\ntesto\n\n## Secondo passo (#2)\n'
        new = ('# Migrazione\n\n## Primo passo (#1)\n\n## Nuovo passo (#5)\n\n'
               '## Secondo passo (#2)\n\n### Comandi\n\n' + self.HEADING + '\n\n'
               '## Altro passo (#7)\n')
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
               'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git = lambda *args: subprocess.run(['git', '-C', str(repo), *args], env=env,
                                               check=True, capture_output=True)
            git('init', '-q')
            (repo / 'ops/host').mkdir(parents=True)
            for text, tag in ((old, 'v0.1.0'), (new, 'v0.2.0')):
                (repo / 'ops/host/migrate.md').write_text(text, encoding='utf-8')
                git('add', '.')
                git('commit', '-q', '-m', tag)
                git('tag', '-a', tag, '-m', tag)
            procedure = command(self.section(), 'git -C <checkout> show').replace(
                '<checkout>', shlex.quote(str(repo))).replace('<tag nuovo>', 'v0.2.0').replace(
                '<tag di prima>', 'v0.1.0')
            release = command(self.releases(), "git show '<commit>").replace(
                '<commit>', 'v0.2.0').replace('<earlier tag>', 'v0.1.0')
            for name, line, cwd in (('procedure', procedure, tmp), ('release', release, repo)):
                with self.subTest(command=name):
                    result = subprocess.run([BASH, '-c', line], cwd=cwd, env=env,
                                            capture_output=True, text=True)
                    self.assertEqual(result.stderr, '')
                    self.assertEqual(result.stdout.splitlines(),
                                     ['## Nuovo passo (#5)', '## Altro passo (#7)'])

    @unittest.skipIf(BASH is None or shutil.which('git') is None, 'bash or git is not installed')
    def test_the_tag_keeps_the_titles_of_the_sections_in_its_message(self):
        # #714: the command of the releases, on the example message of the guide, keeps the
        # lines `## …` that the default cleanup of git tag would drop as comments.
        releases = self.releases()
        block = next(b for b in re.findall(r'```bash\n(.*?)```', releases, re.S)
                     if 'git tag -a' in b)
        line = next(line.strip() for line in block.splitlines()
                    if line.strip().startswith('git tag -a'))
        message = re.search(r'The message file, for example:\n\n```text\n(.*?)```',
                            releases, re.S).group(1)
        self.assertIn('\n## ', message)
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
               'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            git = lambda *args: subprocess.run(['git', '-C', str(repo), *args], env=env,
                                               check=True, capture_output=True, text=True)
            repo.mkdir()
            git('init', '-q')
            git('commit', '-q', '--allow-empty', '-m', 'start')
            path = Path(tmp) / 'message.txt'
            path.write_text(message, encoding='utf-8')
            for name, command in (('guide', line), ('default', line.replace(
                    ' --cleanup=verbatim', ''))):
                tag = f'v0.4.0-{name}'
                command = command.replace("'<new tag>'", tag).replace('<commit>', 'HEAD').replace(
                    '<message file>', shlex.quote(str(path)))
                subprocess.run([BASH, '-c', command], cwd=repo, env=env, check=True,
                               capture_output=True)
                kept = git('tag', '-l', '--format=%(contents)', tag).stdout
                with self.subTest(command=name):
                    if name == 'guide':
                        self.assertEqual(kept.rstrip('\n'), message.rstrip('\n'))
                    else:
                        self.assertNotIn('## ', kept)


class CoordinatorGuideTests(unittest.TestCase):
    """The coordinator is retired (ADR 0013, step 5, #938, #966): its script, wrapper, sudoers,
    token script, manifest and runbook are gone, ops/README.md says so where it installed it,
    and no script of ops/ runs or installs them any more."""

    RETIRED = ('ops/host/setup-coordinator.sh', 'ops/host/coordinator-wait.sh',
               'ops/host/sudoers-coordinator', 'scripts/coordinator-token.py',
               'ops/github/apps/coordinator.json', 'docs/devloop/roles/coordinator.md')

    def test_the_files_of_the_coordinator_are_gone(self):
        for path in self.RETIRED:
            with self.subTest(path=path):
                self.assertFalse((ROOT / path).exists())

    def test_no_script_of_ops_runs_them(self):
        names = [Path(p).name for p in self.RETIRED]
        for path in sorted((OPS / 'host').glob('*.sh')) + [OPS / 'lib.sh',
                                                            OPS / 'github/create-apps.sh']:
            text = path.read_text(encoding='utf-8')
            for name in names:
                with self.subTest(script=path.name, name=name):
                    self.assertNotIn(name, text)

    def test_the_ops_guide_says_it_is_retired(self):
        text = (OPS / 'README.md').read_text(encoding='utf-8')
        start = text.index('\n### 10. Coordinatore (facoltativo)\n')
        section = ' '.join(text[start:text.index('\n## ', start)].split())
        self.assertIn('**Ritirato** (ADR 0013, passo 5, #938, #966)', section)
        self.assertIn('(host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938)', section)
        for gone in ('sudo bash ops/host/setup-coordinator.sh', 'coordinator-token.py',
                     'sudoers-coordinator', 'coordinator-wait.sh'):
            self.assertNotIn(gone, section)

    # The parameters that ops/lib.sh no longer sets (#966).
    GONE_PARAMS = ('COORDINATOR_KEY_DIR', 'COORDINATOR_HOME', 'COORDINATOR_CLONE',
                   'COORDINATOR_SUDOERS_FILE', 'COORDINATOR_SOURCE_CLONE', 'COORDINATOR_KEYS')

    def test_no_part_of_the_ops_guide_still_uses_it(self):
        # Finding 4/agy-reviewer/R4-2 of #981: the whole guide, not only step 10, has no
        # instruction for the retired scripts, options and parameters.
        text = ' '.join((OPS / 'README.md').read_text(encoding='utf-8').split())
        for gone in ('setup-coordinator.sh', 'coordinator-wait.sh', 'coordinator-token.py',
                     'sudoers-coordinator', 'coordinator.json', '--coordinator',
                     'start-role.sh coordinator', 'start-role.sh --params ops/params.env coordinator',
                     *self.GONE_PARAMS):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, text)
        lib = (OPS / 'lib.sh').read_text(encoding='utf-8')
        for name in self.GONE_PARAMS:
            with self.subTest(param=name):
                self.assertNotIn(f'{name}:=', lib)

    def test_the_reference_no_longer_checks_or_redacts_it(self):
        # Finding 4/agy-reviewer/R4-1 of #981: "The permissions of the role apps" and "Host
        # details in the published texts" of the reference follow check-host.sh and ops/lib.sh.
        text = (ROOT / 'docs/devloop/reference.md').read_text(encoding='utf-8')
        start = text.index('\n### The permissions of the role apps\n')
        section = ' '.join(text[start:text.index('\n### ', start + 1)].split())
        self.assertNotIn('coordinator.json', section)
        self.assertNotIn('`[apps.supervisor]`, `[apps.coordinator]`', section)
        self.assertIn('runs it for the supervisor, when the overlay declares its app', section)
        start = text.index('\n### Host details in the published texts\n')
        section = text[start:text.index('\n### ', start + 1)]
        for name in ('$COORDINATOR_KEY_DIR', '$COORDINATOR_HOME'):
            with self.subTest(name=name):
                self.assertNotIn(name, section)


if __name__ == '__main__':
    unittest.main()
