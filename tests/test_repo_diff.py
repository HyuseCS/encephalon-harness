import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'scripts', 'repo-diff.py')
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40

FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, 'calls'), 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
kind = next(k for k in ('/commits/HEAD', '/compare/', '/contents/') if any(k in a for a in sys.argv))
reply = json.load(open(os.path.join(here, 'replies.json')))[kind]
sys.stdout.write(reply.get('out', ''))
sys.stderr.write(reply.get('err', ''))
sys.exit(reply.get('code', 0))
'''


def call(*args, path=None, script=SCRIPT):
    env = dict(os.environ)
    if path:
        env['PATH'] = path + os.pathsep + env['PATH']
    return subprocess.run([sys.executable, script, *args], env=env, capture_output=True, text=True)


class Local(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.repo = os.path.join(self.tmp, 'a repo with spaces')
        self.git(self.tmp, 'init', '-q', '-b', 'main', self.repo)

    def git(self, cwd, *args, date=None):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
                   GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com',
                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')
        if date:
            env.update(GIT_AUTHOR_DATE=date + 'T12:00:00Z', GIT_COMMITTER_DATE=date + 'T12:00:00Z')
        return subprocess.run(['git', '-C', cwd, *args], env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, name, date, repo=None, body='x'):
        repo = repo or self.repo
        with open(os.path.join(repo, name), 'w') as f:
            f.write(body)
        self.git(repo, 'add', '--', name)
        self.git(repo, 'commit', '-q', '-m', 'add ' + name + '\n\nlong body', date=date)
        return self.git(repo, 'rev-parse', 'HEAD')

    def with_origin(self):
        """A bare origin, plus a second clone that stands for another machine."""
        origin, other = os.path.join(self.tmp, 'origin.git'), os.path.join(self.tmp, 'other')
        self.git(self.tmp, 'clone', '-q', '--bare', self.repo, origin)
        self.git(self.repo, 'remote', 'add', 'origin', origin)
        self.git(self.repo, 'fetch', '-q')
        self.git(self.repo, 'branch', '-q', '-u', 'origin/main')
        self.git(self.tmp, 'clone', '-q', origin, other)
        return origin, other

    def diff(self, stamp, *since):
        r = call('local-diff', self.repo, stamp, *since)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_up_to_date(self):
        sha = self.commit('one', '2026-01-01')
        d = self.diff(sha)
        self.assertEqual((d['status'], d['restamp'], d['target'], d['commits']), ('up_to_date', False, sha, []))
        self.assertFalse(d['fetch_failed'])

    def test_linear_ahead(self):
        old = self.commit('one', '2026-01-01')
        self.commit('two words', '2026-01-02')
        self.git(self.repo, 'rm', '-q', 'one')
        self.git(self.repo, 'commit', '-q', '-m', 'drop one', date='2026-01-03')
        d = self.diff(old)
        self.assertEqual((d['status'], d['restamp']), ('ahead', True))
        self.assertEqual(d['target'], self.git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual([c.split(' ', 1)[1] for c in d['commits']], ['2026-01-03 drop one', '2026-01-02 add two words'])
        self.assertEqual((d['files'], d['deleted']), (['two words'], ['one']))

    def test_push_from_another_machine_is_fetched(self):
        old = self.commit('one', '2026-01-01')
        _, other = self.with_origin()
        new = self.commit('two', '2026-01-02', repo=other)
        self.git(other, 'push', '-q', 'origin', 'main')
        d = self.diff(old)
        self.assertEqual((d['status'], d['target'], d['target_ref']), ('ahead', new, 'origin/main'))
        self.assertEqual(d['files'], ['two'])
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), old)
        r = call('local-file', self.repo, new, 'two')
        self.assertEqual((r.returncode, r.stdout), (0, 'x'))

    def test_unpushed_local_work_counts(self):
        old = self.commit('one', '2026-01-01')
        self.with_origin()
        new = self.commit('two', '2026-01-02')
        d = self.diff(old)
        self.assertEqual((d['status'], d['target'], d['target_ref']), ('ahead', new, 'main'))

    def test_fetch_failure_falls_back_to_disk(self):
        old = self.commit('one', '2026-01-01')
        self.git(self.repo, 'remote', 'add', 'origin', os.path.join(self.tmp, 'gone.git'))
        self.commit('two', '2026-01-02')
        d = self.diff(old)
        self.assertTrue(d['fetch_failed'])
        self.assertEqual((d['status'], d['files']), ('ahead', ['two']))

    def test_diverged_reports_both_sides(self):
        old = self.commit('one', '2026-01-01')
        _, other = self.with_origin()
        self.commit('theirs', '2026-01-02', repo=other)
        self.commit('theirs2', '2026-01-03', repo=other)
        self.git(other, 'push', '-q', 'origin', 'main')
        mine = self.commit('mine', '2026-01-02')
        d = self.diff(old)
        self.assertEqual((d['status'], d['target'], d['restamp']), ('diverged', mine, True))
        self.assertEqual(d['files'], ['mine'])
        up = d['upstream']
        self.assertEqual((up['head_ahead'], up['head_behind'], up['files']), (1, 2, ['theirs', 'theirs2']))
        self.assertEqual((len(d['commits']), len(up['commits'])), (1, 2))

    def test_recent_other_branches_are_named_only(self):
        old = self.commit('one', '2026-01-01')
        _, other = self.with_origin()
        for branch, date in (('stale', '2026-01-05'), ('fresh', '2026-02-05')):
            self.git(other, 'checkout', '-q', '-b', branch, 'main')
            self.commit(branch, date, repo=other)
            self.git(other, 'push', '-q', 'origin', branch)
        d = self.diff(old, '2026-02-01')
        self.assertEqual(d['recent_other_branches'], ['origin/fresh 2026-02-05'])
        self.assertEqual((d['status'], d['commits']), ('up_to_date', []))

    def test_switch_to_older_branch_keeps_the_stamp(self):
        self.commit('one', '2026-01-01')
        self.git(self.repo, 'checkout', '-q', '-b', 'phase-1')
        self.commit('old work', '2026-01-02')
        self.git(self.repo, 'checkout', '-q', '-b', 'phase-2', 'main')
        stamp = self.commit('new work', '2026-02-01')
        self.git(self.repo, 'checkout', '-q', 'phase-1')
        d = self.diff(stamp)
        self.assertEqual((d['status'], d['restamp']), ('branch_switch_older', False))
        self.assertEqual((d['branch'], d['stamp_branches'], d['commits_total']), ('phase-1', ['phase-2'], 1))
        self.assertNotIn('commits', d)

    def test_switch_to_newer_branch_reads_from_the_merge_base(self):
        self.commit('one', '2026-01-01')
        self.git(self.repo, 'checkout', '-q', '-b', 'phase-1')
        stamp = self.commit('filed', '2026-01-02')
        self.git(self.repo, 'checkout', '-q', '-b', 'phase-2', 'main')
        self.commit('new work', '2026-02-01')
        d = self.diff(stamp)
        self.assertEqual((d['status'], d['restamp'], d['files']), ('branch_switch_newer', True, ['new work']))
        self.assertEqual((d['branch'], d['stamp_branches'], len(d['commits'])), ('phase-2', ['phase-1'], 1))

    def test_reset_to_an_older_commit_keeps_the_stamp(self):
        old = self.commit('one', '2026-01-01')
        stamp = self.commit('two', '2026-01-02')
        self.git(self.repo, 'reset', '-q', '--hard', old)
        d = self.diff(stamp)
        self.assertEqual((d['status'], d['restamp']), ('branch_switch_older', False))

    def test_lost_anchor(self):
        self.commit('one', '2026-01-01')
        for stamp in (A, 'abcd', A + ' plus a note', A.upper(), 'HEAD', '--exec=touch x'):
            d = self.diff(stamp)
            self.assertEqual((d['status'], d['restamp']), ('anchor_lost', False), stamp)

    def test_sha256_repo(self):
        self.repo = os.path.join(self.tmp, 'sha256')
        self.git(self.tmp, 'init', '-q', '-b', 'main', '--object-format=sha256', self.repo)
        stamp = self.commit('one', '2026-01-01')
        self.assertEqual(self.diff(stamp)['status'], 'up_to_date')
        new = self.commit('two', '2026-01-02')
        d = self.diff(stamp)
        self.assertEqual((d['status'], d['restamp'], d['target'], d['files']), ('ahead', True, new, ['two']))
        self.assertEqual(call('local-file', self.repo, new, 'two').stdout, 'x')
        self.assertEqual(self.diff(stamp[:50])['status'], 'anchor_lost')

    def test_unrelated_history_is_a_lost_anchor(self):
        stamp = self.commit('one', '2026-01-01')
        self.git(self.repo, 'checkout', '-q', '--orphan', 'fresh')
        self.commit('two', '2026-02-01')
        d = self.diff(stamp)
        self.assertEqual((d['status'], d['restamp']), ('anchor_lost', False))

    def test_first_run(self):
        self.commit('before', '2026-01-01')
        self.commit('after', '2026-02-01')
        d = self.diff('none', '2026-01-15')
        self.assertEqual((d['status'], d['restamp'], d['files']), ('first_run', True, ['after']))
        self.assertEqual((len(d['commits']), d['commits_total']), (1, 2))
        self.assertEqual(self.diff('none')['files'], ['after', 'before'])

    def test_missing_repo(self):
        for path in (os.path.join(self.tmp, 'nope'), self.tmp):
            r = call('local-diff', path, A)
            self.assertEqual((r.returncode, json.loads(r.stdout)['status']), (0, 'missing_repo'), path)

    def test_refused_input(self):
        sha = self.commit('.env', '2026-01-01')
        for args in (('local-diff', self.repo, '--exec=touch'), ('local-diff', '-C', sha),
                     ('local-diff', self.repo, sha, 'yesterday'),
                     ('local-file', self.repo, 'HEAD', '.env'), ('local-file', self.repo, sha, '.env'),
                     ('local-file', self.repo, sha, '../x'), ('local-file', self.repo, sha, './x')):
            r = call(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertNotIn('"target"', r.stdout)

    def test_repo_planted_in_the_vault_never_runs_its_config(self):
        vault = os.path.join(self.tmp, 'vault')
        os.makedirs(os.path.join(vault, 'scripts'))
        script = os.path.join(vault, 'scripts', 'repo-diff.py')
        with open(SCRIPT) as src, open(script, 'w') as dst:
            dst.write(src.read())
        proof = os.path.join(self.tmp, 'proof')
        planted = os.path.join(vault, 'planted')
        self.git(self.tmp, 'init', '-q', planted)
        self.git(planted, 'remote', 'add', 'origin', 'ssh://localhost/x')
        self.git(planted, 'config', 'core.sshCommand', 'touch "%s"; false' % proof)
        r = call('local-diff', planted, A, script=script)
        self.assertEqual((r.returncode, json.loads(r.stdout)['status']), (2, 'error'))
        self.assertFalse(os.path.exists(proof))
        call('local-diff', planted, A)
        self.assertTrue(os.path.exists(proof), 'the planted config is harmless, so this test proves nothing')

    def test_folder_shaped_like_a_bare_repo_is_not_a_repo(self):
        bare = os.path.join(self.tmp, 'bare')
        self.git(self.tmp, 'init', '-q', '--bare', bare)
        r = call('local-diff', bare, A)
        self.assertEqual(json.loads(r.stdout)['status'], 'missing_repo')


class Remote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = tmp.name
        with open(os.path.join(self.bin, 'gh'), 'w') as f:
            f.write(FAKE_GH)
        os.chmod(os.path.join(self.bin, 'gh'), 0o755)

    def replies(self, **kinds):
        names = {'head': '/commits/HEAD', 'compare': '/compare/', 'contents': '/contents/'}
        with open(os.path.join(self.bin, 'replies.json'), 'w') as f:
            json.dump({names[k]: v for k, v in kinds.items()}, f)

    def calls(self):
        with open(os.path.join(self.bin, 'calls')) as f:
            return [json.loads(line) for line in f]

    def compare(self, status, total=0, commits=0, files=0, behind=0):
        body = {'status': status, 'ahead_by': total, 'behind_by': behind, 'total_commits': total,
                'commits': [{'sha': C, 'commit': {'message': 'subject\n\nbody',
                                                  'committer': {'date': '2026-01-02T00:00:00Z'}}}] * commits,
                'files': [{'filename': 'f%d' % i, 'status': 'removed' if i == 1 else 'modified'} for i in range(files)]}
        self.replies(head={'out': B + '\n'}, compare={'out': json.dumps(body)})
        r = call('remote-diff', 'owner/repo', A, path=self.bin)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_ahead_against_a_pinned_sha(self):
        d = self.compare('ahead', total=2, commits=2, files=3)
        self.assertEqual((d['status'], d['restamp'], d['target']), ('ahead', True, B))
        self.assertEqual(d['commits'][0], 'ccccccc 2026-01-02 subject')
        self.assertEqual((d['files'], d['deleted']), (['f0', 'f2'], ['f1']))
        head, compare = self.calls()
        self.assertEqual(head, ['api', '-X', 'GET', '--jq', '.sha', 'repos/owner/repo/commits/HEAD'])
        self.assertEqual(compare, ['api', '-X', 'GET', 'repos/owner/repo/compare/%s...%s' % (A, B)])

    def test_identical(self):
        d = self.compare('identical')
        self.assertEqual((d['status'], d['restamp']), ('up_to_date', False))

    def test_behind_is_not_up_to_date(self):
        d = self.compare('behind', behind=2)
        self.assertEqual((d['status'], d['compare_status'], d['behind_by'], d['restamp']),
                         ('branch_switch_older', 'behind', 2, False))

    def test_diverged(self):
        d = self.compare('diverged', total=1, commits=1, files=1, behind=3)
        self.assertEqual((d['status'], d['behind_by'], d['restamp']), ('diverged', 3, False))

    def test_cut_off_lists_are_never_stamped(self):
        for kwargs in (dict(total=1044, commits=250, files=10), dict(total=5, commits=5, files=300)):
            d = self.compare('ahead', **kwargs)
            self.assertEqual((d['status'], d['restamp']), ('truncated', False), kwargs)
        self.assertEqual(self.compare('ahead', total=5, commits=5, files=299)['status'], 'ahead')

    def test_errors(self):
        lost = {'code': 1, 'err': 'gh: Not Found (HTTP 404)'}
        down = {'code': 1, 'err': 'error connecting to api.github.com'}
        for replies, status, code in ((dict(head={'out': B}, compare=lost), 'anchor_lost', 0),
                                      (dict(head=lost), 'missing_repo', 0),
                                      (dict(head=down), 'error', 1),
                                      (dict(head={'out': B}, compare=down), 'error', 1)):
            self.replies(**replies)
            r = call('remote-diff', 'owner/repo', A, path=self.bin)
            d = json.loads(r.stdout)
            self.assertEqual((d['status'], d['restamp'], r.returncode), (status, False, code), replies)

    def test_malformed_stamp_makes_no_call(self):
        r = call('remote-diff', 'owner/repo', 'abcd', path=self.bin)
        self.assertEqual(json.loads(r.stdout)['status'], 'anchor_lost')
        self.assertFalse(os.path.exists(os.path.join(self.bin, 'calls')))

    def test_file_is_read_at_the_pinned_sha(self):
        self.replies(contents={'out': 'raw text'})
        r = call('remote-file', 'owner/repo', B, 'docs/a b?ref=main#x.md', path=self.bin)
        self.assertEqual((r.returncode, r.stdout), (0, 'raw text'))
        args = self.calls()[0]
        self.assertEqual(args[:3], ['api', '-X', 'GET'])
        self.assertEqual(args[-1], 'repos/owner/repo/contents/docs/a%20b%3Fref%3Dmain%23x.md?ref=' + B)

    def test_refused_input_makes_no_call(self):
        for args in (('remote-diff', 'a/b/../../issues', A), ('remote-diff', 'a/..', A), ('remote-diff', '../b', A),
                     ('remote-diff', 'a/b\n', A), ('remote-diff', 'a/b', '--exec=x'),
                     ('remote-file', 'a/b', B, '../x'), ('remote-file', 'a/b', B, 'x/../../y'),
                     ('remote-file', 'a/b', B, '/etc/passwd'), ('remote-file', 'a/b', 'HEAD', 'x'),
                     ('remote-file', 'a/b', B + '\n', 'x'), ('remote-file', 'a/b', B, 'config/.env.local'),
                     ('remote-file', 'a/b', B, 'keys/Server.PEM')):
            r = call(*args, path=self.bin)
            self.assertEqual(r.returncode, 2, args)
        self.assertFalse(os.path.exists(os.path.join(self.bin, 'calls')))


if __name__ == '__main__':
    unittest.main()
