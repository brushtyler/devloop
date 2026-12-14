#!/usr/bin/env python3
"""I browser di Playwright dell'utente degli agent (#1065), alla versione del lockfile.

Gli agent girano senza rete: il passo di preparazione installa le dipendenze del lockfile, ma non
i browser, che Playwright scarica a parte (`playwright install`). Li installa per l'utente degli
agent, nella sua cache di Playwright, `ops/host/playwright-browsers.sh`; `ops/host/check-host.sh`
li verifica. Entrambi usano questo modulo, che non scrive nulla e non usa la rete:

- ``option PROJECT OVERLAY``: i browser di ``[playwright] browsers``, del file del progetto e,
  sopra, dell'overlay (come li compone devloop), su una riga separati da spazi; una riga vuota con
  l'opzione spenta (il default). Un valore che devloop rifiuterebbe esce con 2.
- ``version``: la versione di playwright-core del ``package-lock.json`` letto da stdin (npm,
  ``lockfileVersion`` da 1 a 3). Esce con 1, con il motivo su stderr, se il lockfile non è JSON,
  ha un formato non supportato, non ha playwright-core o ne ha versioni diverse: mai ``latest``.
- ``record CACHE VERSION BROWSER...``: il registro dell'installazione, in JSON, dall'output di
  ``playwright install --dry-run`` letto da stdin: la versione e le directory di CACHE che quella
  versione usa per quei browser (le loro revisioni). Esce con 1 se l'output non ne nomina, o ne
  nomina una fuori da CACHE.
- ``check RECORD CACHE BROWSER...``: il lockfile da stdin; una riga ``ok<TAB>testo`` o
  ``fail<TAB>testo`` per ogni verifica: la versione del lockfile, il registro, la sua versione
  uguale a quella del lockfile, i browser chiesti, le directory delle loro revisioni complete.
"""
import json
import os
import re
import stat
import sys
import tomllib

# I browser che `playwright install` mette nella cache dell'utente: PLAYWRIGHT_BROWSERS di
# devloop/config.py, gli stessi.
BROWSERS = ('chromium', 'firefox', 'webkit')
LOCKFILE = 'package-lock.json'
PACKAGE = 'playwright-core'
# Una versione esatta di npm: la sola che il passo installa (npx playwright@<versione>).
VERSION = re.compile(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?', re.ASCII)
# Il nome di una directory della cache di Playwright: <browser>-<revisione>.
LOCATION = re.compile(r'[A-Za-z0-9_.]+-[A-Za-z0-9_.]+', re.ASCII)
# Il file che Playwright scrive in una directory della cache quando l'ha scaricata tutta.
COMPLETE = 'INSTALLATION_COMPLETE'
# Il registro che il passo scrive è di poche centinaia di byte: oltre questo limite non si legge.
MAX_RECORD = 64 * 1024


class Problem(Exception):
    pass


def option(project, overlay):
    """I browser di ``[playwright] browsers``: l'overlay sostituisce il file del progetto."""
    browsers = ()
    for path in (project, overlay):
        try:
            with open(path, 'rb') as fh:
                table = tomllib.load(fh)
        except FileNotFoundError:
            continue
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise Problem(f'{os.path.basename(path)} non si legge: {exc}') from exc
        section = table.get('playwright')
        if section is None:
            continue
        if not isinstance(section, dict) or set(section) - {'browsers'}:
            raise Problem(f'{os.path.basename(path)}: [playwright] ammette solo browsers')
        if 'browsers' not in section:
            continue
        value = section['browsers']
        if (not isinstance(value, list) or any(v not in BROWSERS for v in value)
                or len(set(value)) != len(value)):
            raise Problem(f'{os.path.basename(path)}: playwright.browsers deve essere una lista '
                          f'senza ripetizioni di {", ".join(BROWSERS)}')
        browsers = tuple(value)
    return browsers


def _v1(dependencies, found):
    """Le versioni di playwright-core nell'albero ``dependencies`` di un lockfile 1."""
    if not isinstance(dependencies, dict):
        raise Problem(f'{LOCKFILE}: "dependencies" non è un oggetto')
    for name, entry in dependencies.items():
        if not isinstance(entry, dict):
            raise Problem(f'{LOCKFILE}: la voce {name!r} non è un oggetto')
        if name == PACKAGE:
            found.append(entry.get('version'))
        if 'dependencies' in entry:
            _v1(entry['dependencies'], found)


def lock_version(raw):
    """La versione di playwright-core del lockfile ``raw``, unica ed esatta."""
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise Problem(f'{LOCKFILE} non è JSON: {exc}') from exc
    if not isinstance(data, dict):
        raise Problem(f'{LOCKFILE}: formato non supportato (non è un oggetto)')
    level = data.get('lockfileVersion')
    if isinstance(level, bool) or level not in (1, 2, 3):
        raise Problem(f'{LOCKFILE}: formato non supportato (lockfileVersion {level!r}: '
                      'si leggono le versioni 1, 2 e 3 di npm)')
    found = []
    if level == 1:
        _v1(data.get('dependencies', {}), found)
    else:
        packages = data.get('packages')
        if not isinstance(packages, dict):
            raise Problem(f'{LOCKFILE}: formato non supportato (lockfileVersion {level} '
                          'senza "packages")')
        for key, entry in packages.items():
            if key == f'node_modules/{PACKAGE}' or key.endswith(f'/node_modules/{PACKAGE}'):
                found.append(entry.get('version') if isinstance(entry, dict) else None)
    if not found:
        raise Problem(f'{LOCKFILE}: {PACKAGE} assente')
    versions = sorted({v if isinstance(v, str) else repr(v) for v in found})
    if len(versions) > 1:
        raise Problem(f'{LOCKFILE}: versioni discordanti di {PACKAGE}: {", ".join(versions)}')
    if not VERSION.fullmatch(versions[0]):
        raise Problem(f'{LOCKFILE}: la versione di {PACKAGE} ({versions[0]}) non è una '
                      'versione esatta di npm')
    return versions[0]


def record(cache, version, browsers, dry_run):
    """Il registro dell'installazione: le directory di ``cache`` che ``playwright install
    --dry-run`` di ``version`` nomina per ``browsers``."""
    if not VERSION.fullmatch(version):
        raise Problem(f'{version!r} non è una versione esatta di npm')
    cache = os.path.normpath(cache)
    locations = []
    for line in dry_run.splitlines():
        match = re.match(r'\s*Install location:\s*(.*?)\s*$', line)
        if not match or match.group(1) == '<system>':
            continue
        path = os.path.normpath(match.group(1))
        name = os.path.basename(path)
        if os.path.dirname(path) != cache or not LOCATION.fullmatch(name):
            raise Problem(f'playwright install --dry-run nomina {match.group(1)}, fuori dalla '
                          'cache di Playwright dell\'utente degli agent')
        if name not in locations:
            locations.append(name)
    if not locations:
        raise Problem('playwright install --dry-run non nomina nessuna directory della cache')
    return {'playwright_core': version, 'browsers': sorted(browsers), 'locations': locations}


def read_record(path):
    """I byte del registro ``path``. check-host.sh lo legge come root da ``$AGENT_HOME/.cache``,
    che l'utente degli agent scrive: senza seguire un link, senza bloccarsi su una FIFO, solo da un
    file regolare e solo fino a ``MAX_RECORD`` byte. ``Problem`` se non è un file regolare o è
    troppo grande; ``OSError`` (``FileNotFoundError`` se manca) se non si apre."""
    if os.path.islink(os.path.dirname(path) or '.'):
        raise Problem('la sua directory è un link')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise Problem('non è un file regolare')
        data = fh.read(MAX_RECORD + 1)
    if len(data) > MAX_RECORD:
        raise Problem(f'più di {MAX_RECORD} byte')
    return data


def _regular(path):
    """``path`` è un file regolare, non un link."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def check(record_path, cache, browsers, raw):
    """Le verifiche, come coppie (esito, testo): ``ok`` o ``fail``."""
    out = []
    try:
        wanted = lock_version(raw)
    except Problem as exc:
        return [('fail', f'{exc}: con [playwright] browsers il lockfile del ramo principale deve '
                         f'avere una sola versione esatta di {PACKAGE}')]
    out.append(('ok', f'{LOCKFILE} del ramo principale: {PACKAGE} {wanted}'))
    redo = ('eseguire il passo sull\'host, ops/host/playwright-browsers.sh (ops/host/migrate.md, '
            '«I browser di Playwright dell\'utente degli agent (#1065)»)')
    try:
        data = json.loads(read_record(record_path))
    except FileNotFoundError:
        return out + [('fail', f'nessun browser di Playwright installato dal passo per '
                               f'{", ".join(browsers)}: {redo}')]
    except OSError as exc:
        return out + [('fail', f'il registro dei browser non si legge ({exc.strerror}): {redo}')]
    except (Problem, ValueError) as exc:
        return out + [('fail', f'il registro dei browser non si legge ({exc}): {redo}')]
    if (not isinstance(data, dict) or not isinstance(data.get('playwright_core'), str)
            or not isinstance(data.get('browsers'), list)
            or not isinstance(data.get('locations'), list)
            or not all(isinstance(n, str) and LOCATION.fullmatch(n) for n in data['locations'])):
        return out + [('fail', f'il registro dei browser non ha il formato atteso: {redo}')]
    if data['playwright_core'] != wanted:
        return out + [('fail', f'i browser sono di {PACKAGE} {data["playwright_core"]}, il '
                               f'lockfile chiede {wanted}: {redo}')]
    missing = [b for b in browsers if b not in data['browsers']]
    if missing:
        return out + [('fail', f'il passo non ha installato {", ".join(missing)}: {redo}')]
    if os.path.islink(cache):
        return out + [('fail', f'la cache di Playwright dell\'utente degli agent è un link: '
                               f'{redo}')]
    broken = [n for n in data['locations']
              if not os.path.isdir(os.path.join(cache, n))
              or os.path.islink(os.path.join(cache, n))
              or not _regular(os.path.join(cache, n, COMPLETE))]
    if broken:
        return out + [('fail', f'revisioni assenti o incomplete nella cache di Playwright: '
                               f'{", ".join(broken)}: {redo}')]
    return out + [('ok', f'{", ".join(browsers)} di {PACKAGE} {wanted} nella cache di '
                         f'Playwright ({", ".join(data["locations"])})')]


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    command, args = argv[0], argv[1:]
    try:
        if command == 'option' and len(args) == 2:
            print(' '.join(option(*args)))
        elif command == 'version' and not args:
            print(lock_version(sys.stdin.buffer.read()))
        elif command == 'record' and len(args) >= 3:
            browsers = args[2:]
            if any(b not in BROWSERS for b in browsers):
                raise Problem(f'browser sconosciuto fra {browsers}')
            print(json.dumps(record(args[0], args[1], browsers, sys.stdin.read()),
                             sort_keys=True))
        elif command == 'check' and len(args) >= 3:
            for verdict, text in check(args[0], args[1], args[2:], sys.stdin.buffer.read()):
                print(f'{verdict}\t{text}')
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Problem as exc:
        print(exc, file=sys.stderr)
        return 2 if command == 'option' else 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
