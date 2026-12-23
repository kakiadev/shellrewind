<div align="center">

# shellrewind

**Spotify Wrapped, but for your terminal.**

[![PyPI](https://img.shields.io/pypi/v/shellrewind)](https://pypi.org/project/shellrewind/)

Your year in commands: top commands, genres, git habits, peak hours, typos, and your terminal personality.<br>
Bash, zsh and fish. One file, no dependencies, and fully offline: nothing leaves your machine.

<img src="docs/demo.gif" alt="shellrewind playing story slides in a terminal" width="760">

</div>

## Try it

```bash
uvx shellrewind
```

No uv? Any of these work too:

```bash
pipx run shellrewind
```

```bash
curl -fsSL https://raw.githubusercontent.com/kakiadev/shellrewind/main/shellrewind.py | python3 -
```

Use ← → or space to move between slides, and q to quit. It needs Python 3.10+ on macOS or Linux.

## Share it

```bash
shellrewind --share rewind.svg
```

This writes a 1080×1920 story card. Post it with **#shellrewind**.

<img src="docs/card.png" alt="A shellrewind share card" width="320">

## What you get

- **Commands:** how many, how many were different, and your daily average
- **Your #1 command** and your top 5
- **Your top genres:** Version Control, Containers & Cloud, JavaScript, Python, Rust…
- **You and git:** commits, pushes, how often you asked `git status`, and the force pushes we all saw
- **Your clock:** Night Owl, Early Bird, Nine-to-Fiver or Evening Hacker, plus your peak hour and favourite day
- **Your busiest day,** your longest streak and your latest-night command
- **Your magnum opus:** your longest pipeline and your longest command
- **Oops:** `gti`, `sl`, `claer`, `sudo !!`, `rm -rf`
- **Places you kept going back to**
- **Your terminal personality:** The Time Traveller, The Container Captain, The Snake Charmer, The Crab Whisperer…

## Options

```text
--file PATH        history file (default: $HISTFILE, ~/.bash_history, ~/.zsh_history, fish)
--shell NAME       bash | zsh | fish (default: detected)
--year 2026        which year (needs timestamps; default: this year)
--all              all of your history
--print            print the slides instead of playing them
--share FILE.svg   write a story card to post
```

## No time stats?

Plain bash history has no times, so the clock, busiest day and streak slides are skipped. To get them next year, add this to `~/.bashrc`:

```bash
export HISTTIMEFORMAT="%F %T "
export HISTSIZE=100000 HISTFILESIZE=100000
shopt -s histappend
```

zsh with `setopt EXTENDED_HISTORY` and fish already record times.

Bash writes history when a shell exits, so run `history -a` first if you want today included.

## Privacy

- shellrewind makes no network requests. It reads your history file and draws in your terminal.
- Anything that looks like a secret is shown as `••••` on the slides and on the share card. That covers `*_TOKEN=`, `--password`, bearer tokens, `user:pass@` in URLs and long random-looking strings.
- Still look before you post.

## Contributing

**We only accept LLM-generated changes.** We do not accept human-written code, including tests.
See the [contribution guide](CONTRIBUTING.md) for the required authorship declaration and PR
checklist.

New personalities, typos and genres are the easiest way in. They're plain dictionaries near the top of [`shellrewind.py`](shellrewind.py).

```bash
python3 -m unittest discover -s tests
```

MIT licensed.

