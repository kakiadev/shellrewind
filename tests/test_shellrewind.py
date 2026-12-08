import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import shellrewind as r  # noqa: E402


class Parsing(unittest.TestCase):
    def test_bash_with_and_without_timestamps(self):
        entries = r.parse_bash('#1767340800\ngit status\nls -la\n\n#1767344400\nnpm test\n')
        self.assertEqual([e.cmd for e in entries], ['git status', 'ls -la', 'npm test'])
        self.assertIsNotNone(entries[0].ts)
        self.assertIsNone(entries[1].ts)
        self.assertEqual(entries[2].ts, datetime.fromtimestamp(1767344400))

    def test_zsh_extended_and_continuations(self):
        entries = r.parse_zsh(': 1767340800:0;git status\n: 1767340900:3;docker run \\\n  -it ubuntu\nplain\n')
        self.assertEqual([e.cmd for e in entries], ['git status', 'docker run    -it ubuntu', 'plain'])
        self.assertEqual(entries[1].ts, datetime.fromtimestamp(1767340900))

    def test_fish(self):
        entries = r.parse_fish('- cmd: cargo build\n  when: 1767340800\n- cmd: ls\n  when: 1767340900\n  paths:\n    - foo\n')
        self.assertEqual([(e.cmd, e.ts.timestamp()) for e in entries], [('cargo build', 1767340800), ('ls', 1767340900)])

    def test_detect(self):
        self.assertEqual(r.detect_shell(Path('x'), ': 1:0;ls'), 'zsh')
        self.assertEqual(r.detect_shell(Path('fish_history'), ''), 'fish')
        self.assertEqual(r.detect_shell(Path('.bash_history'), 'ls'), 'bash')


class Commands(unittest.TestCase):
    def test_segments(self):
        self.assertEqual(r.split_segments('a | b && c; d || e & f'), ['a', 'b', 'c', 'd', 'e', 'f'])
        self.assertEqual(r.split_segments('echo "a | b" | wc'), ['echo "a | b"', 'wc'])
        self.assertEqual(r.split_segments('make 2>&1 | tee log'), ['make 2>&1', 'tee log'])
        self.assertEqual(r.split_segments('cmd &> out'), ['cmd &> out'])

    def test_program(self):
        self.assertEqual(r.program_and_args('sudo -E apt update')[0], 'apt')
        self.assertEqual(r.program_and_args('FOO=1 BAR=2 node app.js')[0], 'node')
        self.assertEqual(r.program_and_args('/usr/bin/git log')[0], 'git')
        self.assertEqual(r.program_and_args('# a comment')[0], None)
        self.assertEqual(r.git_subcommand(['-C', 'repo', 'commit', '-m', 'x']), 'commit')

    def test_redact(self):
        self.assertEqual(r.redact('export API_KEY=abc123'), 'export API_KEY=••••')
        self.assertEqual(r.redact('curl -H "Authorization: Bearer xyz" u'), 'curl -H "Authorization: ••••" u')
        self.assertEqual(r.redact('psql postgres://me:hunter2@db/x'), 'psql postgres://me:••••@db/x')
        self.assertEqual(r.redact('mysql --password hunter2'), 'mysql --password ••••')
        self.assertEqual(r.redact('git push origin main'), 'git push origin main')


class StatsAndSlides(unittest.TestCase):
    def history(self):
        base = 1767340800  # 2026-01-02 08:00 UTC
        lines = []
        cmds = ['git commit -m x', 'git push --force', 'gti status', 'sudo rm -rf build', 'cd ~/code', 'ls | grep a | wc -l', 'sudo !!']
        for i, c in enumerate(cmds * 3):
            lines += [f'#{base + i * 3600}', c]
        return r.parse_bash('\n'.join(lines))

    def test_compute(self):
        s = r.compute(self.history(), '2026')
        self.assertEqual(s.total, 21)
        self.assertEqual(s.git['commit'], 3)
        self.assertEqual(s.force_pushes, 3)
        self.assertEqual(s.typos['gti'], 3)
        self.assertEqual(s.rm_rf, 3)
        self.assertEqual(s.sudo, 6)
        self.assertEqual(s.bang_bang, 3)
        self.assertEqual(s.dirs['~/code'], 3)
        self.assertEqual(s.longest_chain[0], 3)
        self.assertTrue(s.timed)
        self.assertEqual(s.programs.most_common(1)[0][0], 'git')

    def test_period(self):
        entries = self.history() + [r.Entry('old', datetime(2024, 5, 1))]
        kept, period = r.choose_period(entries, 2024, False)
        self.assertEqual((period, [e.cmd for e in kept]), ('2024', ['old']))
        self.assertEqual(r.choose_period(entries, None, True)[1], 'all time')

    def test_slides_render_at_any_size(self):
        slides = r.build_slides(r.compute(self.history(), '2026'))
        for w, h in [(40, 12), (80, 24), (200, 60)]:
            for i, slide in enumerate(slides):
                frame = r.render(slide, i, len(slides), 1.0, w, h)
                self.assertEqual(frame.count('\r\n'), h - 1)

    def test_no_timestamps_still_works(self):
        s = r.compute(r.parse_bash('ls\ngit status\nvim x\n'), 'all time')
        slides = r.build_slides(s)
        text = '\n'.join(l.text for sl in slides for l in sl.build(1.0))
        self.assertIn('HISTTIMEFORMAT', text)
        self.assertNotIn('busiest', text.lower())

    def test_share_card_is_valid_xml_and_redacted(self):
        import xml.dom.minidom

        entries = self.history() + [r.Entry('export GITHUB_TOKEN=ghp_secret<&>')] * 50
        svg = r.share_svg(r.compute(entries, '2026'))
        xml.dom.minidom.parseString(svg)
        self.assertNotIn('ghp_secret', svg)


if __name__ == '__main__':
    unittest.main()
