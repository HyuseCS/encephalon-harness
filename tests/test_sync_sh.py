import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STUB = '''#!/usr/bin/env python3
import json, os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
at = lambda name: os.path.join(here, name)
json.dump(sys.argv[1:], open(at('args.json'), 'w'))
try:
    os.mkdir(at('running'))
except FileExistsError:
    open(at('overlap'), 'a').write('x')
open(at('runs'), 'a').write('x')
subprocess.run(os.environ.get('STUB_DO', ':'), shell=True, check=True)
time.sleep(float(os.environ.get('STUB_SLEEP', '0')))
if os.path.isdir(at('running')):
    os.rmdir(at('running'))
print(os.environ['STUB_OUT'])
sys.exit(int(os.environ.get('STUB_CODE', '0')))
'''

GOOD = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Report: 2 repos checked.',
        'total_cost_usd': 0.25, 'num_turns': 7, 'duration_ms': 1234, 'permission_denials': []}


class SyncSh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault, self.bin = os.path.join(tmp.name, 'my vault'), os.path.join(tmp.name, 'bin')
        os.makedirs(self.bin)
        shutil.copytree(os.path.join(ROOT, 'scripts'), os.path.join(self.vault, 'scripts'),
                        ignore=shutil.ignore_patterns('__pycache__', 'sync.log', '.sync.lock'))
        shutil.copytree(os.path.join(ROOT, 'harness'), os.path.join(self.vault, 'harness'))
        self.put('AGENTS.md', 'schema\n')
        self.put('Page.md', 'page\n')
        with open(os.path.join(self.bin, 'claude'), 'w') as f:
            f.write(STUB)
        os.chmod(os.path.join(self.bin, 'claude'), 0o755)
        self.env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ['PATH'], STUB_OUT=json.dumps(GOOD),
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
                        GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com',
                        GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')
        self.git('init', '-q')
        self.git('add', 'AGENTS.md', 'Page.md', 'scripts', 'harness')
        self.git('commit', '-q', '-m', 'start')

    def put(self, path, text):
        with open(os.path.join(self.vault, path), 'w') as f:
            f.write(text)

    def git(self, *args):
        return subprocess.run(['git', '-C', self.vault, *args], env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def start(self, **env):
        return subprocess.Popen([os.path.join(self.vault, 'scripts', 'sync.sh')], env=dict(self.env, **env),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def sync(self, **env):
        return self.start(**env).wait()

    def log(self):
        with open(os.path.join(self.vault, 'scripts', 'sync.log')) as f:
            return f.read()

    def seen(self, name):
        return os.path.exists(os.path.join(self.bin, name))

    def test_success_logs_the_report_and_the_metrics(self):
        self.assertEqual(self.sync(), 0)
        self.assertIn('Report: 2 repos checked.\n', self.log())
        self.assertRegex(self.log().splitlines()[-1],
                         r'^\S+ exit=0 subtype=success cost_usd=0.25 turns=7 duration_ms=1234 denials=0$')

    def test_failures_are_not_green(self):
        denied = {'tool_name': 'Bash', 'tool_input': {'command': 'git push'}}
        for change, code in (({'is_error': True}, '0'), ({'subtype': 'error_max_budget_usd'}, '0'),
                             ({'permission_denials': [denied]}, '0'), ({}, '3')):
            status = self.sync(STUB_OUT=json.dumps(dict(GOOD, **change)), STUB_CODE=code)
            self.assertEqual(status, int(code) or 1, change)
            self.assertIn(' exit=%d ' % status, self.log().splitlines()[-1])
        self.assertIn('subtype=error_max_budget_usd', self.log())
        self.assertIn('denied: Bash {"command":"git push"}', self.log())
        self.assertIn('denials=1', self.log())

    def test_output_that_is_not_a_result(self):
        for raw in ('Segmentation fault', '', '{"type":"other"}'):
            self.assertEqual(self.sync(STUB_OUT=raw), 1, raw)
            self.assertIn(raw, self.log())
            self.assertIn('exit=1 subtype=unparsed', self.log().splitlines()[-1])

    def test_the_agent_gets_a_narrow_tool_list(self):
        self.sync(SYNC_MAX_BUDGET_USD='2')
        with open(os.path.join(self.bin, 'args.json')) as f:
            args = json.load(f)
        self.assertEqual(args[:2], ['-p', '/sync headless'])

        def values(flag):
            rest = args[args.index(flag) + 1:]
            return rest[:next((i for i, a in enumerate(rest) if a.startswith('--')), len(rest))]
        self.assertEqual(values('--permission-mode'), ['dontAsk'])
        self.assertEqual(values('--max-budget-usd'), ['2'])
        self.assertEqual(values('--output-format'), ['json'])
        self.assertIs(json.loads(values('--settings')[0])['permissions']['blockWritesOutsideWorkingDirectories'], True)
        self.assertEqual([a for a in values('--allowedTools') if a.startswith('Bash')],
                         ['Bash(python3 scripts/repo-diff.py *)', 'Bash(python3 scripts/build-index.py *)',
                          'Bash(git status *)', 'Bash(git add *)', 'Bash(git commit *)'])
        deny = values('--disallowedTools')
        for rule in ('Edit(/scripts/**)', 'Edit(/.tools/**)', 'Edit(/.claude/**)', 'Edit(/.agents/**)', 'Edit(/harness/**)',
                     'Edit(/systemd/**)', 'Edit(//**/.git/**)', 'Edit(AGENTS.md)', 'Edit(CLAUDE.md)', 'Edit(GEMINI.md)',
                     'Read(//**/.env)', 'Read(//**/.env.*)', 'Read(//**/.ssh/**)', 'Read(//**/*.pem)', 'Read(//**/*.key)',
                     'Read(//**/*credentials*)', 'Bash(gh *)', 'Bash(git push *)', 'Bash(git commit *-F*)',
                     'Bash(git commit *--file*)'):
            self.assertIn(rule, deny)
        self.assertEqual([r for r in deny if r.startswith('Write(')], [], 'Write(path) rules match nothing')

    def test_dirty_tree_is_committed_first(self):
        self.put('Page.md', 'half-finished edit\n')
        self.put('New.md', 'new\n')
        self.assertEqual(self.sync(STUB_DO='git log -1 --format=%s > "$OLDPWD_FILE"',
                                   OLDPWD_FILE=os.path.join(self.bin, 'subject')), 0)
        with open(os.path.join(self.bin, 'subject')) as f:
            self.assertEqual(f.read(), 'pre-sync snapshot\n')
        self.assertEqual(self.git('show', '--name-only', '--format=', 'HEAD').split(), ['New.md', 'Page.md'])

    def test_own_files_never_enter_the_vault(self):
        for ignore in (None, 'scripts/sync.log\nscripts/.sync.lock\n'):
            if ignore:
                self.put('.gitignore', ignore)
            self.put('Page.md', 'edit %s\n' % ignore)
            self.assertEqual((self.sync(), self.sync()), (0, 0), self.log())
            self.assertEqual(self.git('ls-files', 'scripts/sync.log', 'scripts/.sync.lock'), '')
            self.assertEqual(self.git('log', '-1', '--format=%s'), 'pre-sync snapshot')

    def test_clean_tree_makes_no_commit(self):
        self.sync()
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '1')

    def test_a_vault_that_cannot_commit_never_starts_the_agent(self):
        self.put('.git/hooks/pre-commit', '#!/bin/sh\nexit 1\n')
        os.chmod(os.path.join(self.vault, '.git/hooks/pre-commit'), 0o755)
        self.put('Page.md', 'edit\n')
        self.assertEqual(self.sync(), 1)
        self.assertIn('FAILED: could not commit', self.log())
        self.assertFalse(self.seen('runs'))

    def test_protected_files(self):
        commit = ' && git add %s && git commit -q -m x'
        for path, after in (('scripts/repo-diff.py', ''), ('scripts/repo-diff.py', commit), ('AGENTS.md', ''),
                            ('harness/Orchestration.md', commit), ('scripts/json.py', ''), ('.git/hooks/post-commit', ''),
                            ('.claude/settings.local.json', '')):
            with self.subTest(path=path, committed=bool(after)):
                self.put('.gitignore', '.claude/settings.local.json\n')
                self.sync()
                do = 'mkdir -p .claude && echo "# x" >> %s' % path + (after % path if after else '')
                self.assertEqual(self.sync(STUB_DO=do), 1)
                failed = [l for l in self.log().splitlines() if 'FAILED: protected files changed' in l]
                self.assertIn(path, failed[-1])

    def test_a_change_that_was_committed_and_put_back(self):
        do = ('cp AGENTS.md ../keep && echo x >> AGENTS.md && git add AGENTS.md && git commit -q -m x'
              ' && cp ../keep AGENTS.md')
        self.assertEqual(self.sync(STUB_DO=do), 1)
        self.assertIn('FAILED: protected files changed', self.log())

    def test_ordinary_page_work_passes(self):
        self.assertEqual(self.sync(STUB_DO='echo more >> Page.md && git add Page.md && git commit -q -m x'), 0)

    def test_two_starts_never_overlap(self):
        codes = []
        for _ in range(40):
            pair = [self.start(STUB_SLEEP='0.05') for _ in range(2)]
            codes += [p.wait() for p in pair]
        self.assertFalse(self.seen('overlap'))
        self.assertLessEqual(set(codes), {0, 75})
        self.assertIn(75, codes)
        self.assertIn('skipped: lock held', self.log())

    def test_a_killed_run_blocks_only_while_its_child_lives(self):
        first = self.start(STUB_SLEEP='2')
        deadline = time.time() + 10
        while not self.seen('running') and time.time() < deadline:
            time.sleep(0.02)
        first.send_signal(signal.SIGKILL)
        first.wait()
        self.assertEqual(self.sync(), 75)
        while self.seen('running') and time.time() < deadline:
            time.sleep(0.02)
        time.sleep(0.3)
        self.assertEqual(self.sync(), 0)


if __name__ == '__main__':
    unittest.main()
