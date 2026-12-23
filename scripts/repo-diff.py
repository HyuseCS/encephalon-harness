#!/usr/bin/env python3
"""Read-only repository diffs for /sync. Run from the vault root.

  repo-diff.py local-diff  <repo-path> <synced_commit|none> [since YYYY-MM-DD]
  repo-diff.py local-file  <repo-path> <sha> <repo-relative-path>
  repo-diff.py remote-diff <owner/repo> <synced_commit>
  repo-diff.py remote-file <owner/repo> <sha> <repo-relative-path>

The diff commands print one JSON object. The file commands print the raw file.
The only write is `git fetch` in a local repo.
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

VAULT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
SHA = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
SLUG = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
DATE = re.compile(r'\d{4}-\d{2}-\d{2}')
SECRETS = ('.env', '.env.*', '.ssh', '*.pem', '*.key', '*credentials*')
FILE_CAP = 300  # GitHub's compare API never returns more files than this
FIRST_RUN_COMMITS = 50

# safe.bareRepository: a folder written to look like a bare repo carries a config
# that git would obey, so only real checkouts are accepted.
ENV = dict(os.environ, LC_ALL='C', GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0',
           SSH_ASKPASS_REQUIRE='never', GH_PROMPT_DISABLED='1', GIT_CONFIG_COUNT='2',
           GIT_CONFIG_KEY_0='safe.bareRepository', GIT_CONFIG_VALUE_0='explicit',
           GIT_CONFIG_KEY_1='core.quotePath', GIT_CONFIG_VALUE_1='false')


class Refused(Exception):
    pass


def run(args, timeout=60):
    try:
        return subprocess.run(args, env=ENV, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, b'', b'timed out')


def text(raw):
    return raw.decode('utf-8', 'replace').strip()


def checked_sha(value):
    if not SHA.fullmatch(value):
        raise Refused('not a full lowercase sha')
    return value


def checked_slug(value):
    if not SLUG.fullmatch(value) or {'.', '..'} & set(value.split('/')):
        raise Refused('not an owner/repo name')
    return value


def checked_file(value):
    parts = value.split('/')
    if {'', '.', '..'} & set(parts):
        raise Refused('not a plain repo-relative path')
    if any(fnmatch.fnmatchcase(p.lower(), s) for p in parts for s in SECRETS):
        raise Refused('secret-shaped file name')
    return value


def checked_repo(value):
    """The repo path, or None when no git repo is there."""
    if value.startswith('-'):
        raise Refused('not a repo path')
    real = os.path.realpath(value)
    if real == VAULT or real.startswith(VAULT + os.sep):
        raise Refused('source repos live outside the vault')
    if not os.path.isdir(real) or run(['git', '-C', real, 'rev-parse', '--git-dir']).returncode:
        return None
    return real


class Repo:
    def __init__(self, path):
        self.path = path

    def git(self, *args, timeout=60):
        return run(['git', '-C', self.path, *args], timeout)

    def out(self, *args):
        r = self.git(*args)
        if r.returncode:
            raise RuntimeError(text(r.stderr) or 'git %s failed' % args[0])
        return text(r.stdout)

    def commit(self, name):
        r = self.git('rev-parse', '--verify', '--quiet', name + '^{commit}')
        return text(r.stdout) if r.returncode == 0 else None

    def is_ancestor(self, a, b):
        code = self.git('merge-base', '--is-ancestor', a, b).returncode
        if code == 124:
            raise RuntimeError('git timed out')
        return code

    def commits(self, span, *opts):
        out = self.out('log', '--no-show-signature', '--format=%h %cs %s', *opts, span, '--')
        return out.splitlines()

    def changes(self, base, target):
        r = self.git('diff', '--no-ext-diff', '--no-renames', '--name-status', '-z', base, target, '--')
        fields = r.stdout.decode('utf-8', 'replace').split('\0')
        pairs = list(zip(fields[::2], fields[1::2]))
        return {'files': [p for s, p in pairs if s != 'D'],
                'deleted': [p for s, p in pairs if s == 'D']}

    def span(self, base, target):
        return dict(commits=self.commits(base + '..' + target), **self.changes(base, target))


def other_branches(repo, target, upstream, since):
    rows = repo.out('for-each-ref', '--sort=-committerdate',
                    '--format=%(refname:short) %(committerdate:short) %(objectname) %(symref)',
                    'refs/remotes').splitlines()
    found = []
    for name, date, sha, *symref in (r.split(' ') for r in rows):
        if not any(symref) and sha != target and name != upstream and (not since or date > since):
            found.append(name + ' ' + date)
    return found[:5]


def local_diff(path, stamp, since=None):
    if since and not DATE.fullmatch(since):
        raise Refused('since is not YYYY-MM-DD')
    real = checked_repo(path)
    if not real:
        return {'status': 'missing_repo', 'restamp': False}
    repo = Repo(real)
    fetch_failed = repo.git('fetch', '--quiet', '--all', timeout=90).returncode != 0

    head = repo.commit('HEAD')
    if not head:
        return {'status': 'error', 'restamp': False, 'message': 'the repo has no commits'}
    branch = repo.out('rev-parse', '--abbrev-ref', 'HEAD')
    up = repo.commit('@{upstream}')
    up_name = repo.out('rev-parse', '--abbrev-ref', '@{upstream}') if up else None

    target, target_ref, diverged = head, branch, False
    if up and up != head:
        if repo.is_ancestor(head, up) == 0:
            target, target_ref = up, up_name
        else:
            diverged = repo.is_ancestor(up, head) != 0

    result = {'status': None, 'restamp': False, 'target': target, 'target_ref': target_ref,
              'branch': branch, 'fetch_failed': fetch_failed,
              'recent_other_branches': other_branches(repo, target, up_name, since)}
    if diverged:
        ahead, behind = repo.out('rev-list', '--left-right', '--count', head + '...' + up, '--').split()
        result['upstream'] = {'ref': up_name, 'sha': up, 'head_ahead': int(ahead), 'head_behind': int(behind)}

    if stamp == 'none':
        limit = ['--since=%sT00:00:00' % since] if since else ['-n', str(FIRST_RUN_COMMITS)]
        files = repo.out('log', '--no-show-signature', '--no-renames', '--name-only', '--format=', *limit, target, '--')
        return dict(result, status='first_run', restamp=True, commits=repo.commits(target, *limit),
                    commits_total=int(repo.out('rev-list', '--count', target, '--')),
                    files=sorted(set(files.splitlines()) - {''}))

    related = repo.is_ancestor(stamp, target) if SHA.fullmatch(stamp) else 128
    if related not in (0, 1):
        return dict(result, status='anchor_lost', message='the stamp is not a commit in this repo')

    if related == 0:
        result.update(repo.span(stamp, target))
        if diverged:
            result['upstream'].update(repo.span(repo.out('merge-base', stamp, up), up))
            return dict(result, status='diverged', restamp=True)
        moved = stamp != target
        return dict(result, status='ahead' if moved else 'up_to_date', restamp=moved)

    base = repo.git('merge-base', stamp, target)
    if base.returncode:
        return dict(result, status='anchor_lost', message='the stamp shares no history with the target')
    base = text(base.stdout).splitlines()[0]
    result['stamp_branches'] = repo.out('for-each-ref', '--count=5', '--contains', stamp,
                                        '--format=%(refname:short)', 'refs/heads', 'refs/remotes').splitlines()
    stamped = int(repo.out('log', '-1', '--no-show-signature', '--format=%ct', stamp, '--'))
    times = repo.out('log', '--no-show-signature', '--format=%ct', base + '..' + target, '--').split()
    if not any(int(t) > stamped for t in times):
        return dict(result, status='branch_switch_older', commits_total=len(times))
    return dict(result, status='branch_switch_newer', restamp=True, base=base, **repo.span(base, target))


def gh(path, *opts):
    return run(['gh', 'api', '-X', 'GET', *opts, path])


def remote_diff(slug, stamp):
    checked_slug(slug)
    if not SHA.fullmatch(stamp):
        return {'status': 'anchor_lost', 'restamp': False, 'message': 'the stamp is not a commit sha'}
    head = gh('repos/%s/commits/HEAD' % slug, '--jq', '.sha')
    if head.returncode:
        missing = b'HTTP 404' in head.stderr
        return {'status': 'missing_repo' if missing else 'error', 'restamp': False, 'message': text(head.stderr)}
    target = checked_sha(text(head.stdout))
    result = {'status': None, 'restamp': False, 'target': target}
    r = gh('repos/%s/compare/%s...%s' % (slug, stamp, target))
    if r.returncode:
        lost = b'HTTP 404' in r.stderr
        return dict(result, status='anchor_lost' if lost else 'error', message=text(r.stderr))
    data = json.loads(r.stdout)
    commits, files = data.get('commits') or [], data.get('files') or []
    result.update(
        compare_status=data['status'], ahead_by=data['ahead_by'], behind_by=data['behind_by'],
        commits_total=data['total_commits'], commits_returned=len(commits), files_returned=len(files),
        commits=['%s %s %s' % (c['sha'][:7], c['commit']['committer']['date'][:10],
                               (c['commit']['message'].splitlines() or [''])[0]) for c in commits],
        files=[f['filename'] for f in files if f.get('status') != 'removed'],
        deleted=[f['filename'] for f in files if f.get('status') == 'removed'])
    if data['status'] == 'identical':
        return dict(result, status='up_to_date')
    if data['status'] == 'behind':
        return dict(result, status='branch_switch_older')
    if data['status'] == 'diverged':
        return dict(result, status='diverged')
    if len(commits) < data['total_commits'] or len(files) >= FILE_CAP:
        return dict(result, status='truncated')
    return dict(result, status='ahead', restamp=True)


def local_file(path, sha, name):
    checked_sha(sha), checked_file(name)
    real = checked_repo(path)
    if not real:
        raise Refused('no git repo at that path')
    return Repo(real).git('cat-file', 'blob', sha + ':' + name)


def remote_file(slug, sha, name):
    checked_slug(slug), checked_sha(sha), checked_file(name)
    return gh('repos/%s/contents/%s?ref=%s' % (slug, quote(name), sha),
              '-H', 'Accept: application/vnd.github.raw')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    for name, fields in (('local-diff', ('repo_path', 'synced_commit')), ('local-file', ('repo_path', 'sha', 'path')),
                         ('remote-diff', ('slug', 'synced_commit')), ('remote-file', ('slug', 'sha', 'path'))):
        p = sub.add_parser(name)
        for field in fields:
            p.add_argument(field)
        if name == 'local-diff':
            p.add_argument('since_date', nargs='?')
    args = vars(parser.parse_args())
    command = {'local-diff': local_diff, 'local-file': local_file,
               'remote-diff': remote_diff, 'remote-file': remote_file}[args.pop('command')]
    try:
        result = command(*args.values())
    except (Refused, RuntimeError, ValueError, KeyError, OSError) as e:
        print(json.dumps({'status': 'error', 'restamp': False, 'message': str(e)}))
        return 2
    if isinstance(result, dict):
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 1 if result['status'] == 'error' else 0
    if result.returncode:
        print(json.dumps({'status': 'error', 'message': text(result.stderr)}))
        return 1
    sys.stdout.buffer.write(result.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())
