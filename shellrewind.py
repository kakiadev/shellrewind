#!/usr/bin/env python3
"""
shellrewind: your year in the terminal, Wrapped-style.

Reads your shell history (bash, zsh or fish), works out what you did, and plays it back as
full-screen story slides. Everything stays on your machine: no network, no dependencies.

    shellrewind                   play your rewind (← → or space to move, q to quit)
    shellrewind --print           print every slide (also used when not on a terminal)
    shellrewind --share card.svg  write a story-sized card you can post

https://github.com/kakiadev/shellrewind
"""
from __future__ import annotations

import argparse
import math
import os
import re
import shutil
import signal
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

VERSION = '0.1.0'
URL = 'github.com/kakiadev/shellrewind'

# ---- reading history ------------------------------------------------------------------------


@dataclass
class Entry:
    cmd: str
    ts: datetime | None = None


def parse_bash(text: str) -> list[Entry]:
    """Bash history; with HISTTIMEFORMAT set, each command is preceded by a '#<epoch>' line."""
    out: list[Entry] = []
    ts: datetime | None = None
    for line in text.splitlines():
        m = re.fullmatch(r'#(\d{9,11})', line.strip())
        if m:
            ts = datetime.fromtimestamp(int(m.group(1)))
            continue
        if line.strip():
            out.append(Entry(line.strip(), ts))
        ts = None
    return out


def parse_zsh(text: str) -> list[Entry]:
    """Zsh history, plain or EXTENDED_HISTORY (': <epoch>:<duration>;command'), with '\\' continuations."""
    out: list[Entry] = []
    pending: Entry | None = None
    for line in text.splitlines():
        if pending is not None:
            pending.cmd += '\n' + line
            if not line.endswith('\\'):
                out.append(pending)
                pending = None
            continue
        m = re.match(r'^: (\d+):\d+;(.*)$', line)
        entry = Entry(m.group(2), datetime.fromtimestamp(int(m.group(1)))) if m else Entry(line)
        if entry.cmd.endswith('\\'):
            pending = entry
        elif entry.cmd.strip():
            out.append(entry)
    if pending is not None:
        out.append(pending)
    for e in out:
        e.cmd = e.cmd.replace('\\\n', ' ').strip()
    return out


def parse_fish(text: str) -> list[Entry]:
    """Fish history: YAML-ish '- cmd: …' / '  when: <epoch>' records."""
    out: list[Entry] = []
    for line in text.splitlines():
        if line.startswith('- cmd: '):
            cmd = line[7:].replace('\\n', '\n').replace('\\\\', '\\')
            out.append(Entry(cmd.strip()))
        elif line.startswith('  when: ') and out:
            try:
                out[-1].ts = datetime.fromtimestamp(int(line[8:].strip()))
            except ValueError:
                pass
    return [e for e in out if e.cmd]


def detect_shell(path: Path, text: str) -> str:
    name = path.name
    if 'fish' in name or text.startswith('- cmd: '):
        return 'fish'
    if 'zsh' in name or re.match(r'^: \d+:\d+;', text):
        return 'zsh'
    return 'bash'


def default_history_file() -> Path | None:
    home = Path.home()
    candidates = [os.environ.get('HISTFILE'), home / '.bash_history', home / '.zsh_history', home / '.local/share/fish/fish_history']
    for c in candidates:
        if c and Path(c).expanduser().is_file():
            return Path(c).expanduser()
    return None


def load_history(path: Path, shell: str | None = None) -> tuple[list[Entry], str]:
    text = path.read_bytes().decode('utf-8', errors='replace')
    shell = shell or detect_shell(path, text)
    parser = {'bash': parse_bash, 'zsh': parse_zsh, 'fish': parse_fish}[shell]
    return parser(text), shell


# ---- understanding commands -----------------------------------------------------------------


def split_segments(cmd: str) -> list[str]:
    """Split on | || && ; & outside quotes. Redirections like 2>&1 and &> are not separators."""
    segs: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
            elif c == '\\' and quote == '"' and i + 1 < n:
                cur.append(cmd[i + 1])
                i += 1
        elif c in '\'"':
            quote = c
            cur.append(c)
        elif c == '\\' and i + 1 < n:
            cur.append(c + cmd[i + 1])
            i += 1
        elif c in '|;' or (c == '&' and not (i > 0 and cmd[i - 1] in '<>') and cmd[i + 1 : i + 2] != '>'):
            segs.append(''.join(cur))
            cur = []
            if i + 1 < n and cmd[i + 1] in '|&':
                i += 1
        else:
            cur.append(c)
        i += 1
    segs.append(''.join(cur))
    return [s.strip() for s in segs if s.strip()]


WRAPPERS = {'sudo', 'doas', 'time', 'nohup', 'env', 'exec', 'command', 'builtin', 'nice', 'caffeinate', 'noglob'}


def words(segment: str) -> list[str]:
    return segment.split()


def program_and_args(segment: str) -> tuple[str | None, list[str]]:
    """The program a segment runs, skipping VAR=value prefixes and wrappers like sudo."""
    toks = words(segment)
    i = 0
    while i < len(toks):
        t = toks[i].lstrip('({').removeprefix('$(')
        if not t or t.startswith('#'):
            return None, []
        if re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', t):
            i += 1
            continue
        if t in WRAPPERS:
            i += 1
            while i < len(toks) and toks[i].startswith('-'):
                i += 1
            continue
        name = t.rsplit('/', 1)[-1] if not t.startswith('./') else t
        return name, toks[i + 1 :]
    return None, []


def git_subcommand(args: list[str]) -> str | None:
    i = 0
    while i < len(args):
        a = args[i]
        if a in ('-C', '-c', '--git-dir', '--work-tree'):
            i += 2
            continue
        if a.startswith('-'):
            i += 1
            continue
        return a
    return None


TYPOS = {
    'gti': 'git', 'got': 'git', 'gut': 'git', 'gi': 'git', 'tig': 'git', 'gitt': 'git',
    'sl': 'ls', 'ks': 'ls', 'lls': 'ls', 'cd..': 'cd ..', 'claer': 'clear', 'clera': 'clear', 'cler': 'clear',
    'pyhton': 'python', 'pytohn': 'python', 'pyton': 'python', 'grpe': 'grep', 'gerp': 'grep', 'mkae': 'make', 'amke': 'make',
    'dokcer': 'docker', 'dcoker': 'docker', 'docekr': 'docker', 'nmp': 'npm', 'npn': 'npm', 'vmi': 'vim', 'ivm': 'vim', 'vom': 'vim',
    'suod': 'sudo', 'sduo': 'sudo', 'sudp': 'sudo', 'cta': 'cat', 'tial': 'tail', 'exti': 'exit', 'eixt': 'exit', 'ecit': 'exit',
    'kubeclt': 'kubectl', 'kubetcl': 'kubectl', 'kuebctl': 'kubectl', 'yran': 'yarn', 'carg': 'cargo', 'crago': 'cargo',
    'brwe': 'brew', 'bwer': 'brew', 'ehco': 'echo', 'ecoh': 'echo', 'mkdri': 'mkdir', 'mkidr': 'mkdir', 'touhc': 'touch',
}

CATEGORIES: dict[str, tuple[str, set[str]]] = {
    'git': ('Version Control', {'git', 'gh', 'tig', 'lazygit', 'hg', 'svn'}),
    'containers': ('Containers & Cloud', {'docker', 'docker-compose', 'podman', 'kubectl', 'k9s', 'helm', 'minikube', 'kind', 'terraform', 'aws', 'gcloud', 'az', 'fly', 'vercel', 'wrangler'}),
    'js': ('JavaScript', {'npm', 'npx', 'node', 'yarn', 'pnpm', 'bun', 'deno', 'tsc', 'vite', 'next'}),
    'python': ('Python', {'python', 'python3', 'pip', 'pip3', 'uv', 'poetry', 'pytest', 'ipython', 'jupyter', 'conda', 'pyenv'}),
    'editors': ('Editors', {'vim', 'nvim', 'vi', 'emacs', 'nano', 'code', 'hx', 'micro', 'subl', 'zed'}),
    'remote': ('Remote', {'ssh', 'scp', 'rsync', 'mosh', 'sftp', 'curl', 'wget', 'ping'}),
    'rust': ('Rust', {'cargo', 'rustc', 'rustup'}),
    'go': ('Go', {'go'}),
    'navigation': ('Wandering Around', {'cd', 'ls', 'll', 'la', 'pwd', 'tree', 'z', 'exa', 'eza', 'find', 'fd'}),
    'text': ('Text Wrangling', {'cat', 'less', 'grep', 'rg', 'sed', 'awk', 'head', 'tail', 'jq', 'wc', 'sort', 'uniq', 'bat', 'cut', 'tr'}),
    'system': ('System Tinkering', {'top', 'htop', 'btop', 'ps', 'kill', 'killall', 'systemctl', 'journalctl', 'df', 'du', 'free', 'chmod', 'chown', 'apt', 'apt-get', 'brew', 'pacman', 'dnf', 'yum'}),
    'build': ('Building Things', {'make', 'cmake', 'gcc', 'clang', 'mvn', 'gradle', 'swift', 'xcodebuild', 'dotnet', 'java', 'javac'}),
}

PERSONAS = {
    'git': ('The Time Traveller', 'You live in commit history. Branches fear you.'),
    'containers': ('The Container Captain', 'Why run it once when you can run it in a box?'),
    'js': ('The JavaScript Juggler', 'node_modules weighs more than your laptop, and you are fine with that.'),
    'python': ('The Snake Charmer', 'import antigravity, then actually ship it.'),
    'editors': ('The Editor Devotee', 'You open files like other people open tabs.'),
    'remote': ('The Remote Wanderer', 'Half your life happens on other machines.'),
    'rust': ('The Crab Whisperer', 'The borrow checker said no. You said "watch me".'),
    'go': ('The Gopher', 'if err != nil, but make it a lifestyle.'),
    'navigation': ('The Restless Explorer', 'cd, ls, cd, ls. Just checking everything is still there.'),
    'text': ('The Text Alchemist', 'Pipes are your love language.'),
    'system': ('The Sysadmin at Heart', 'You know which process is eating the RAM. You always know.'),
    'build': ('The Builder', 'Compiling is your cardio.'),
}

# ---- privacy --------------------------------------------------------------------------------

_SECRET_PATTERNS = [
    (re.compile(r'(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|PASS|API_?KEY|AUTH|CREDENTIALS?)[A-Z0-9_]*)=([^\s\'"]+)'), r'\1=••••'),
    (re.compile(r'(?i)(--?(?:password|passwd|token|secret|api-key|apikey|auth)(?:=|\s+))([^\s\'"]+)'), r'\1••••'),
    (re.compile(r'(?i)(bearer\s+)[^\s\'"]+'), r'\1••••'),
    (re.compile(r'(?i)(authorization:\s*)(?!••••)[^\'"]+'), r'\1••••'),
    (re.compile(r'(://[^/\s:@]+:)[^@\s]+@'), r'\1••••@'),
    (re.compile(r'\b(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}\b'), '••••'),
]


def redact(cmd: str) -> str:
    """Hide things that look like secrets, so a screenshot of your rewind is safe to post."""
    for pattern, repl in _SECRET_PATTERNS:
        cmd = pattern.sub(repl, cmd)
    return cmd


# ---- stats ----------------------------------------------------------------------------------


@dataclass
class Stats:
    period: str
    total: int = 0
    unique: int = 0
    days: int | None = None
    programs: Counter = field(default_factory=Counter)
    full_commands: Counter = field(default_factory=Counter)
    git: Counter = field(default_factory=Counter)
    force_pushes: int = 0
    dirs: Counter = field(default_factory=Counter)
    typos: Counter = field(default_factory=Counter)
    categories: Counter = field(default_factory=Counter)
    sudo: int = 0
    rm_rf: int = 0
    bang_bang: int = 0
    longest: str = ''
    longest_chain: tuple[int, str] = (0, '')
    hours: list[int] = field(default_factory=lambda: [0] * 24)
    weekdays: list[int] = field(default_factory=lambda: [0] * 7)
    busiest_day: tuple[str, int] | None = None
    streak: int = 0
    first: Entry | None = None
    latest_night: Entry | None = None
    timed: bool = False


def choose_period(entries: list[Entry], year: int | None, all_time: bool) -> tuple[list[Entry], str]:
    timed = [e for e in entries if e.ts]
    if all_time or not timed:
        return entries, 'all time'
    if year is None:
        this_year = datetime.now().year
        year = this_year if any(e.ts.year == this_year for e in timed) else max(e.ts.year for e in timed)
    return [e for e in entries if e.ts and e.ts.year == year], str(year)


def compute(entries: list[Entry], period: str) -> Stats:
    s = Stats(period=period, total=len(entries))
    s.unique = len({e.cmd for e in entries})
    for e in entries:
        cmd = e.cmd
        s.full_commands[cmd] += 1
        if len(cmd) > len(s.longest):
            s.longest = cmd
        segs = split_segments(cmd)
        if len(segs) > s.longest_chain[0]:
            s.longest_chain = (len(segs), cmd)
        if re.search(r'(^|\s)!!(\s|$)', cmd):
            s.bang_bang += 1
        for seg in segs:
            first = seg.split()[0] if seg.split() else ''
            if first in ('sudo', 'doas'):
                s.sudo += 1
            prog, args = program_and_args(seg)
            if not prog:
                continue
            if prog in TYPOS or first in TYPOS:
                s.typos[prog if prog in TYPOS else first] += 1
            s.programs[prog] += 1
            for key, (_, members) in CATEGORIES.items():
                if prog in members:
                    s.categories[key] += 1
            if prog == 'git':
                sub = git_subcommand(args)
                if sub:
                    s.git[sub] += 1
                if sub == 'push' and any(a in ('-f', '--force', '--force-with-lease') or a.startswith('--force') for a in args):
                    s.force_pushes += 1
            elif prog == 'cd':
                target = next((a for a in args if not a.startswith('-')), '~')
                s.dirs[target] += 1
            elif prog == 'rm' and any(re.fullmatch(r'-[a-zA-Z]*(rf|fr)[a-zA-Z]*', a) for a in args):
                s.rm_rf += 1

    timed = [e for e in entries if e.ts]
    if timed:
        s.timed = True
        for e in timed:
            s.hours[e.ts.hour] += 1
            s.weekdays[e.ts.weekday()] += 1
        s.first = min(timed, key=lambda e: e.ts)
        by_day = Counter(e.ts.date() for e in timed)
        day, count = max(by_day.items(), key=lambda kv: (kv[1], kv[0]))
        s.busiest_day = (day.strftime('%A, %B %-d'), count)
        days = sorted(by_day)
        s.days = (days[-1] - days[0]).days + 1
        best = run = 1
        for a, b in zip(days, days[1:]):
            run = run + 1 if b - a == timedelta(days=1) else 1
            best = max(best, run)
        s.streak = best
        night = [e for e in timed if e.ts.hour < 5]
        if night:
            s.latest_night = max(night, key=lambda e: (e.ts.hour, e.ts.minute, e.ts.second))
    return s


def persona(s: Stats) -> tuple[str, str]:
    if not s.categories:
        return ('The Minimalist', 'A few commands, chosen with care.')
    return PERSONAS[s.categories.most_common(1)[0][0]]


def clock_persona(s: Stats) -> tuple[str, str] | None:
    if not s.timed:
        return None
    peak = max(range(24), key=lambda h: s.hours[h])
    if peak >= 22 or peak < 5:
        return ('Night Owl', 'Your terminal glows brightest after dark.')
    if peak < 9:
        return ('Early Bird', 'Shipping before the coffee is ready.')
    if peak < 17:
        return ('Nine-to-Fiver', 'Business hours, business commands.')
    return ('Evening Hacker', 'The real work starts after dinner.')


# ---- drawing --------------------------------------------------------------------------------

FONT = {
    '0': ['███', '█ █', '█ █', '█ █', '███'], '1': [' █ ', '██ ', ' █ ', ' █ ', '███'],
    '2': ['███', '  █', '███', '█  ', '███'], '3': ['███', '  █', '███', '  █', '███'],
    '4': ['█ █', '█ █', '███', '  █', '  █'], '5': ['███', '█  ', '███', '  █', '███'],
    '6': ['███', '█  ', '███', '█ █', '███'], '7': ['███', '  █', '  █', '  █', '  █'],
    '8': ['███', '█ █', '███', '█ █', '███'], '9': ['███', '█ █', '███', '  █', '███'],
    ',': ['  ', '  ', '  ', ' █', '█ '], '.': [' ', ' ', ' ', ' ', '█'], ':': [' ', '█', ' ', '█', ' '],
    '%': ['█ █', '  █', ' █ ', '█  ', '█ █'], ' ': ['  '] * 5,
}


def big_text(text: str) -> list[str] | None:
    if any(c not in FONT for c in text):
        return None
    rows = ['' for _ in range(5)]
    for c in text:
        for r in range(5):
            rows[r] += FONT[c][r] + ' '
    return [r.rstrip() for r in rows]


@dataclass
class Line:
    text: str = ''
    bold: bool = False
    accent: bool = False
    dim: bool = False
    big: bool = False  # draw with the block font when it fits
    table: bool = False  # part of a left-aligned block (bar charts, lists)


Palette = tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]  # bg top, bg bottom, text, accent

PALETTES: list[Palette] = [
    ((18, 18, 18), (40, 40, 40), (255, 255, 255), (30, 215, 96)),
    ((219, 39, 119), (88, 28, 135), (255, 255, 255), (253, 224, 71)),
    ((234, 88, 12), (153, 27, 27), (255, 247, 237), (254, 240, 138)),
    ((30, 64, 175), (15, 23, 42), (255, 255, 255), (132, 204, 22)),
    ((22, 163, 74), (20, 83, 45), (240, 253, 244), (250, 204, 21)),
    ((124, 58, 237), (30, 27, 75), (255, 255, 255), (244, 114, 182)),
    ((250, 204, 21), (234, 88, 12), (28, 25, 23), (88, 28, 135)),
    ((14, 116, 144), (8, 47, 73), (255, 255, 255), (253, 186, 116)),
]


@dataclass
class Slide:
    palette: Palette
    build: object  # (t: float) -> list[Line]; t goes 0 → 1 while the slide animates in
    animated: bool = False


def fmt(n: float) -> str:
    return f'{int(round(n)):,}'


def bars(items: list[tuple[str, int]], width: int = 22, label_w: int = 14) -> list[Line]:
    if not items:
        return []
    top = items[0][1]
    lines = []
    for i, (name, n) in enumerate(items, 1):
        fill = max(1, round(width * n / top))
        name = name if len(name) <= label_w else name[: label_w - 1] + '…'
        lines.append(Line(f'{i}  {name:<{label_w}} {"█" * fill:<{width}} {fmt(n):>7}', bold=(i == 1), table=True))
    return lines


def sparkline(values: list[int]) -> str:
    ticks = ' ▁▂▃▄▅▆▇█'
    top = max(values) or 1
    return ''.join(ticks[min(8, math.ceil(8 * v / top))] if v else ticks[0] for v in values)


def short(cmd: str, n: int = 60) -> str:
    cmd = redact(cmd).replace('\n', ' ⏎ ')
    return cmd if len(cmd) <= n else cmd[: n - 1] + '…'


def build_slides(s: Stats) -> list[Slide]:
    slides: list[Slide] = []
    pal = iter(PALETTES * 4)
    add = lambda build, animated=False: slides.append(Slide(next(pal), build, animated))  # noqa: E731
    when = 'this year' if s.period.isdigit() else 'so far'
    title = f'Your {s.period}' if s.period.isdigit() else 'Your history'

    add(lambda t: [Line('shellrewind', accent=True, bold=True), Line(), Line(f'{title}', bold=True), Line('in the terminal', bold=True), Line(), Line('press → to start', dim=True)])

    def total(t):
        lines = [Line(f'You ran', dim=True), Line(fmt(s.total * t), big=True, bold=True), Line(f'commands {when}', bold=True), Line()]
        lines.append(Line(f'{fmt(s.unique)} of them were different.', dim=True))
        if s.days:
            lines.append(Line(f'That is about {fmt(s.total / s.days)} a day.', dim=True))
        return lines

    add(total, animated=True)

    top = s.programs.most_common(5)
    if top:
        top_name, top_n = top[0]
        share = round(100 * top_n / max(1, sum(s.programs.values())))
        add(lambda t: [Line('Your #1 command', dim=True), Line(), Line(top_name, bold=True, accent=True), Line(), Line(f'You ran it {fmt(top_n)} times.', bold=True), Line(f'That is {share}% of everything you typed.', dim=True)])
        add(lambda t: [Line('Your top commands', bold=True), Line(), *bars(top)])

    genres = s.categories.most_common(3)
    if genres:
        total_cat = sum(s.categories.values())
        add(lambda t: [Line('Your top genres', bold=True), Line(), *[Line(f'{i}. {CATEGORIES[k][0]:<18} {round(100 * v / total_cat):>3}%', bold=(i == 1), accent=(i == 1), table=True) for i, (k, v) in enumerate(genres, 1)]])

    if s.git:
        commits = s.git.get('commit', 0)

        def git_slide(t):
            lines = [Line('You and git', dim=True), Line(fmt(commits * t), big=True, bold=True), Line('commits', bold=True), Line()]
            facts = [(s.git.get('push', 0), 'pushes'), (s.git.get('status', 0), 'times asking "git status?"'), (s.git.get('rebase', 0), 'rebases'), (s.git.get('stash', 0), 'stashes')]
            lines += [Line(f'{fmt(n)} {what}') for n, what in facts if n]
            if s.force_pushes:
                lines += [Line(), Line(f'…and {fmt(s.force_pushes)} force pushes. We saw that.', accent=True)]
            return lines

        add(git_slide, animated=True)

    clock = clock_persona(s)
    if s.timed and clock:
        peak = max(range(24), key=lambda h: s.hours[h])
        day = ['Mondays', 'Tuesdays', 'Wednesdays', 'Thursdays', 'Fridays', 'Saturdays', 'Sundays'][max(range(7), key=lambda d: s.weekdays[d])]

        def clock_slide(t):
            return [
                Line('You are a', dim=True), Line(clock[0], bold=True, accent=True), Line(clock[1]), Line(),
                Line(sparkline(s.hours), accent=True), Line('0h' + ' ' * 9 + '12h' + ' ' * 9 + '23h', dim=True), Line(),
                Line(f'Peak hour: {peak:02d}:00   ·   Favourite day: {day}', bold=True),
            ]

        add(clock_slide)
        lines_fn = lambda t: [  # noqa: E731
            Line('Your busiest day', dim=True), Line(s.busiest_day[0], bold=True, accent=True), Line(f'{fmt(s.busiest_day[1])} commands. Whatever happened, you fixed it.'), Line(),
            Line(f'Longest streak: {s.streak} days in a row', bold=True),
            *([Line(), Line(f'Latest night: {s.latest_night.ts:%H:%M}', dim=True), Line(short(s.latest_night.cmd), dim=True)] if s.latest_night else []),
        ]
        add(lines_fn)

    if s.longest_chain[0] > 2 or len(s.longest) > 80:
        add(lambda t: [
            Line('Your magnum opus', dim=True), Line(), Line(f'{s.longest_chain[0]} commands chained together', bold=True, accent=True), Line(short(s.longest_chain[1], 70)), Line(),
            Line(f'Your longest command: {len(s.longest)} characters', bold=True), Line(short(s.longest, 70), dim=True),
        ])

    oops = []
    if s.typos:
        typo, n = s.typos.most_common(1)[0]
        oops.append(Line(f'You typed "{typo}" {fmt(n)} times. You meant "{TYPOS[typo]}".', bold=True))
    if s.sudo:
        oops.append(Line(f'sudo: {fmt(s.sudo)} times. Power, used responsibly. Probably.'))
    if s.bang_bang:
        oops.append(Line(f'!!: {fmt(s.bang_bang)} times. "Do that again, but like I mean it."'))
    if s.rm_rf:
        oops.append(Line(f'rm -rf: {fmt(s.rm_rf)} times. Everything is fine.', accent=True))
    if oops:
        add(lambda t: [Line('Oops, and other moments', bold=True), Line(), *[x for l in oops for x in (l, Line())][:-1]])

    if s.dirs:
        add(lambda t: [Line('Places you kept going back to', bold=True), Line(), *bars([(redact(d), n) for d, n in s.dirs.most_common(5)], label_w=24)])

    if s.first:
        add(lambda t: [Line(f'Your first command of {s.period}' if s.period.isdigit() else 'Your first recorded command', dim=True), Line(), Line(short(s.first.cmd), bold=True, accent=True), Line(), Line(f'{s.first.ts:%B %-d, %H:%M}. And so it began.', dim=True)])

    name, tagline = persona(s)
    add(lambda t: [Line('Your terminal personality', dim=True), Line(), Line(name, bold=True, accent=True), Line(), Line(tagline)])

    def summary(t):
        rows = [('Commands', fmt(s.total)), ('Top command', top[0][0] if top else '—'), ('Personality', name)]
        if genres:
            rows.append(('Top genre', CATEGORIES[genres[0][0]][0]))
        if clock:
            rows.append(('Clock', clock[0]))
        if s.git.get('commit'):
            rows.append(('Commits', fmt(s.git['commit'])))
        w = max(len(k) for k, _ in rows)
        lines = [Line(f'shellrewind · {s.period}', bold=True, accent=True), Line()]
        lines += [Line(f'{k:<{w}}   {v}', bold=(i == 0), table=True) for i, (k, v) in enumerate(rows)]
        lines += [Line(), Line('Top 5', dim=True)] + [Line(f'{i}. {p}', table=True) for i, (p, _) in enumerate(top, 1)]
        lines += [Line(), Line('screenshot this, or: shellrewind --share card.svg', dim=True), Line(URL, dim=True)]
        if not s.timed:
            lines += [Line(), Line('Tip: export HISTTIMEFORMAT="%F %T " for time stats next year.', dim=True)]
        return lines

    add(summary)
    return slides


# ---- terminal player ------------------------------------------------------------------------

CSI = '\x1b['


def rgb(c, bg=False):
    return f'{CSI}{48 if bg else 38};2;{c[0]};{c[1]};{c[2]}m'


def mix(a, b, f):
    return tuple(round(a[i] + (b[i] - a[i]) * f) for i in range(3))


def layout(lines: list[Line], width: int) -> list[Line]:
    """Expand big lines with the block font (when it fits) and keep blocks of bar lines aligned."""
    out: list[Line] = []
    for ln in lines:
        rows = big_text(ln.text) if ln.big else None
        if rows and len(rows[0]) <= width - 4:
            out += [Line(), *[Line(r, bold=True, accent=ln.accent, table=True) for r in rows], Line()]
        else:
            text = ln.text if len(ln.text) <= width - 2 else ln.text[: width - 3] + '…'
            out.append(Line(text, ln.bold, ln.accent or ln.big, ln.dim, table=ln.table))
    # A run of table lines shares a left edge: pad them all to the widest.
    i = 0
    while i < len(out):
        j = i
        while j < len(out) and out[j].table:
            j += 1
        if j > i:
            w = max(len(l.text) for l in out[i:j])
            for l in out[i:j]:
                l.text = l.text.ljust(w)
        i = j + 1 if j == i else j
    return out


def render(slide: Slide, index: int, count: int, t: float, width: int, height: int) -> str:
    top, bottom, fg, accent = slide.palette
    dimc = mix(fg, mix(top, bottom, 0.5), 0.45)
    lines = layout(slide.build(t), width)
    start = max(2, (height - len(lines)) // 2)
    buf = [f'{CSI}H']
    seg = max(1, (width - 4 - (count - 1)) // count)
    for row in range(height):
        bg = rgb(mix(top, bottom, row / max(1, height - 1)), bg=True)
        if row == 0:
            text = ' '.join(('━' * seg) for _ in range(count))
            progress = ''.join(rgb(fg if i <= index else dimc) + '━' * seg + (' ' if i < count - 1 else '') for i in range(count))
            buf.append(bg + '  ' + progress + ' ' * max(0, width - 2 - len(text)))
        elif row == height - 1:
            hint = '← → space  ·  q quit'
            buf.append(bg + rgb(dimc) + hint.center(width)[:width])
        elif start <= row < start + len(lines):
            ln = lines[row - start]
            block = ln.text
            pad = max(0, (width - len(block)) // 2)
            color = accent if ln.accent else dimc if ln.dim else fg
            style = (f'{CSI}1m' if ln.bold else '') + rgb(color)
            buf.append(bg + ' ' * pad + style + block + f'{CSI}22m' + ' ' * max(0, width - pad - len(block)))
        else:
            buf.append(bg + ' ' * width)
        if row < height - 1:
            buf.append('\r\n')
    buf.append(f'{CSI}0m')
    return ''.join(buf)


def keyboard() -> int | None:
    """The terminal to read keys from. Not stdin: with `curl … | python3 -`, stdin is the script."""
    if sys.stdin.isatty():
        return sys.stdin.fileno()
    try:
        return os.open('/dev/tty', os.O_RDONLY)
    except OSError:
        return None


def read_key(fd: int) -> str:
    ch = os.read(fd, 1)
    if ch == b'\x1b':
        seq = os.read(fd, 2)
        return {b'[C': 'right', b'[D': 'left', b'[A': 'left', b'[B': 'right'}.get(seq, 'esc')
    return {b' ': 'right', b'\r': 'right', b'\n': 'right', b'l': 'right', b'h': 'left', b'q': 'quit', b'\x03': 'quit', b'Q': 'quit'}.get(ch, '')


def play(slides: list[Slide], fd: int) -> None:
    import termios
    import tty

    saved = termios.tcgetattr(fd)
    out = sys.stdout
    index = 0

    def draw(t=1.0):
        w, h = shutil.get_terminal_size((80, 24))
        out.write(render(slides[index], index, len(slides), t, w, h))
        out.flush()

    signal.signal(signal.SIGWINCH, lambda *_: draw())
    try:
        tty.setraw(fd)
        out.write(f'{CSI}?1049h{CSI}?25l')
        while True:
            if slides[index].animated:
                for i in range(1, 19):
                    draw(1 - (1 - i / 18) ** 3)
                    time.sleep(0.03)
            else:
                draw()
            key = read_key(fd)
            if key == 'quit' or (key == 'right' and index == len(slides) - 1):
                break
            if key == 'right':
                index += 1
            elif key == 'left':
                index = max(0, index - 1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        out.write(f'{CSI}0m{CSI}?25h{CSI}?1049l')
        out.flush()


def print_slides(slides: list[Slide], color: bool) -> None:
    for i, slide in enumerate(slides):
        _, _, fg, accent = slide.palette
        for ln in layout(slide.build(1.0), 100):
            if color:
                style = (f'{CSI}1m' if ln.bold else '') + (f'{CSI}2m' if ln.dim else '') + (rgb(accent) if ln.accent else '')
                print(f'  {style}{ln.text}{CSI}0m')
            else:
                print(f'  {ln.text}')
        if i < len(slides) - 1:
            print('\n' + ('─' * 40 if not color else f'{CSI}2m' + '─' * 40 + f'{CSI}0m') + '\n')


# ---- share card -----------------------------------------------------------------------------


def share_svg(s: Stats) -> str:
    from xml.sax.saxutils import escape as x

    name, tagline = persona(s)
    top = s.programs.most_common(5)
    clock = clock_persona(s)
    genres = s.categories.most_common(1)
    rows = []
    y = 920
    for i, (p, n) in enumerate(top, 1):
        rows.append(f'<text x="120" y="{y}" class="row"><tspan class="num">{i}</tspan>  {x(short(p, 22))}</text><text x="960" y="{y}" class="row dim" text-anchor="end">{fmt(n)}</text>')
        y += 92
    facts = [('Commands', fmt(s.total))]
    if genres:
        facts.append(('Top genre', CATEGORIES[genres[0][0]][0]))
    if clock:
        facts.append(('Clock', clock[0]))
    if s.git.get('commit'):
        facts.append(('Commits', fmt(s.git['commit'])))
    facts_svg = ''.join(
        f'<text x="{120 + 440 * (i % 2)}" y="{1480 + 150 * (i // 2)}" class="label">{x(k)}</text>'
        f'<text x="{120 + 440 * (i % 2)}" y="{1540 + 150 * (i // 2)}" class="fact">{x(v)}</text>'
        for i, (k, v) in enumerate(facts[:4])
    )
    import textwrap

    tag = ''.join(f'<text x="120" y="{710 + 46 * i}" class="t">{x(l)}</text>' for i, l in enumerate(textwrap.wrap(tagline, 46)[:2]))
    heading = ('My year in', 'the terminal') if s.period.isdigit() else ('My life in', 'the terminal')
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1920" viewBox="0 0 1080 1920">
<defs><linearGradient id="g" x1="0" y1="0" x2="0.6" y2="1"><stop offset="0" stop-color="#db2777"/><stop offset="0.55" stop-color="#581c87"/><stop offset="1" stop-color="#111"/></linearGradient>
<style>text{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;fill:#fff}}.k{{font-size:40px;fill:#fde047;font-weight:700}}
.h{{font-size:92px;font-weight:800}}.p{{font-size:64px;font-weight:800;fill:#fde047}}.t{{font-size:32px;fill:#f5d0fe}}.row{{font-size:54px;font-weight:700}}
.num{{fill:#fde047}}.dim{{fill:#e9d5ff;font-weight:400}}.label{{font-size:32px;fill:#e9d5ff}}.fact{{font-size:42px;font-weight:800}}</style></defs>
<rect width="1080" height="1920" fill="url(#g)"/>
<text x="120" y="200" class="k">shellrewind · {x(s.period)}</text>
<text x="120" y="360" class="h">{heading[0]}</text><text x="120" y="470" class="h">{heading[1]}</text>
<text x="120" y="640" class="p">{x(name)}</text>{tag}
<text x="120" y="830" class="label">TOP COMMANDS</text>
{''.join(rows)}
{facts_svg}
<text x="120" y="1820" class="label">get yours: {URL}</text>
</svg>
'''


# ---- main -----------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='shellrewind', description='Your year in the terminal, Wrapped-style. Fully offline.')
    ap.add_argument('-f', '--file', type=Path, help='history file (default: $HISTFILE, ~/.bash_history, ~/.zsh_history, fish)')
    ap.add_argument('--shell', choices=['bash', 'zsh', 'fish'], help='history format (default: detected)')
    ap.add_argument('--year', type=int, help='which year to rewind (needs timestamps; default: this year)')
    ap.add_argument('--all', action='store_true', help='use all of your history')
    ap.add_argument('--print', action='store_true', help='print the slides instead of playing them')
    ap.add_argument('--share', type=Path, metavar='FILE.svg', help='write a story-sized share card')
    ap.add_argument('--version', action='version', version=f'shellrewind {VERSION}')
    args = ap.parse_args(argv)

    path = args.file or default_history_file()
    if not path or not path.is_file():
        print('No history file found. Try: shellrewind --file ~/.bash_history', file=sys.stderr)
        return 1
    entries, _shell = load_history(path, args.shell)
    entries, period = choose_period(entries, args.year, args.all)
    if not entries:
        print(f'Nothing to rewind in {path} for {period}.', file=sys.stderr)
        return 1
    stats = compute(entries, period)
    slides = build_slides(stats)

    if args.share:
        args.share.write_text(share_svg(stats))
        print(f'Wrote {args.share}')
        if not args.print:
            return 0
    fd = keyboard() if sys.stdout.isatty() and not args.print else None
    if fd is not None:
        play(slides, fd)
    else:
        print_slides(slides, color=sys.stdout.isatty() and 'NO_COLOR' not in os.environ)
    return 0


def cli() -> None:
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:  # e.g. shellrewind --print | head
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)


if __name__ == '__main__':
    cli()
