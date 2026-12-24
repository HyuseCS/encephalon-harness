import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROLES = ['ingester', 'linter', 'quickfix']

# Written in pieces so that this file does not match its own patterns.
LEAKS = ['coursework ' + 'repos', '00–' + '06', 'vault-' + 'scout', 'Encephalon ' + 'vault', '/ho' + 'me/', '/Use' + 'rs/']


def read(path):
    with open(os.path.join(ROOT, path), encoding='utf-8') as f:
        return f.read()


def tracked():
    out = subprocess.run(['git', '-C', ROOT, 'ls-files', '-co', '--exclude-standard', '-z'], check=True, capture_output=True)
    return [p for p in out.stdout.decode().split('\0') if p and os.path.exists(os.path.join(ROOT, p))]


class Hygiene(unittest.TestCase):
    def test_no_personal_layout_or_paths(self):
        files = tracked()
        self.assertIn('README.md', files)
        found = ['%s: %s' % (p, leak) for p in files for leak in LEAKS if leak.lower() in (p + '\n' + read(p)).lower()]
        self.assertEqual(found, [])

    def test_manifests(self):
        for path in ('.claude-plugin/marketplace.json', 'adapters/gemini/settings.json'):
            json.loads(read(path))
        self.assertEqual(json.loads(read('.claude-plugin/plugin.json'))['version'], '0.2.0')

    def test_every_role_has_an_agent_in_each_adapter(self):
        self.assertEqual(sorted(os.listdir(os.path.join(ROOT, 'harness/roles'))), [r + '.md' for r in ROLES])
        for folder in ('agents', 'adapters/opencode/agent', 'adapters/antigravity/agents'):
            self.assertEqual(sorted(os.listdir(os.path.join(ROOT, folder))), ['vault-%s.md' % r for r in ROLES], folder)
            for role in ROLES:
                self.assertIn('harness/roles/%s.md' % role, read('%s/vault-%s.md' % (folder, role)))

    def test_every_status_is_explained_in_the_skill(self):
        code, skill = read('scripts/repo-diff.py'), read('skills/sync/SKILL.md')
        statuses = {'up_to_date', 'ahead', 'diverged', 'branch_switch_newer', 'branch_switch_older', 'anchor_lost',
                    'truncated', 'missing_repo', 'first_run', 'error'}
        self.assertEqual(set(re.findall(r'^   \| `(\w+)` \|', skill, re.M)) - {'status'}, statuses)
        for status in statuses:
            self.assertIn("'%s'" % status, code)

    def test_the_skill_names_every_headless_command(self):
        allow = read('scripts/sync.sh').split('ALLOW=(')[1].split('DENY=(')[0]
        commands = re.findall(r'Bash\((.+?) \*\)', allow)
        self.assertEqual(len(commands), 5)
        line = next(l for l in read('skills/sync/SKILL.md').split('\n') if l.startswith('- `headless`'))
        self.assertEqual([c for c in commands if '`%s`' % c not in line], [])

    def test_readme_install_steps(self):
        steps = next(b for b in re.findall(r'```sh\n(.*?)```', read('README.md'), re.S) if 'cp -r' in b)
        with tempfile.TemporaryDirectory() as tmp:
            vault = os.path.join(tmp, 'vault')
            os.mkdir(vault)
            for _ in range(2):  # the README says to run it again after an update
                subprocess.run(['sh', '-ec', steps.replace('/path/to/your/vault', vault)], cwd=ROOT, check=True,
                               capture_output=True)
            self.assertEqual(sorted(os.listdir(vault)), ['harness', 'index.md', 'scripts'])
            self.assertFalse(os.path.exists(os.path.join(vault, 'harness', 'harness')))
            for args in (['scripts/build-index.py', '--check'], ['scripts/repo-diff.py', '--help']):
                r = subprocess.run([sys.executable, *args], cwd=vault, capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''), args)
            self.assertTrue(os.access(os.path.join(vault, 'scripts', 'sync.sh'), os.X_OK))

    @unittest.skipUnless(shutil.which('bash'), 'needs bash')
    def test_shell_syntax(self):
        subprocess.run(['bash', '-n', os.path.join(ROOT, 'scripts/sync.sh')], check=True)


if __name__ == '__main__':
    unittest.main()
