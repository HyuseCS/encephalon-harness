#!/usr/bin/env python3
"""Rebuild index.md from the wiki pages, or check the vault. Run from the vault root.

  build-index.py                       rewrite index.md
  build-index.py --check [--json]      change nothing; list mechanical problems (exit 1 on errors)
  build-index.py --ingests-since-lint  print one number, counted from log.md
"""
import argparse
import json
import os
import re
import sys
import tempfile

SKIP_ROOT_DIRS = {'raw', 'harness', 'scripts', 'systemd', 'adapters', 'evals', 'tests'}
SKIP_ROOT_FILES = {'AGENTS.md', 'CLAUDE.md', 'GEMINI.md', 'Gist.md', 'index.md', 'log.md', 'README.md'}
REQUIRED_KEYS = ('title', 'type', 'tags', 'status', 'source', 'updated')
REQUIRED_SECTIONS = ('## What it is', '## Related')
MAX_LINES = 400
SUMMARY_CHARS = 170

HARD = {'index_missing': 'pages missing from index.md',
        'index_stale': 'index.md entries with no page',
        'index_summary': 'index.md summaries that differ from the page',
        'index_layout': 'index.md order or headings out of date',
        'frontmatter': 'missing or malformed frontmatter',
        'sections': 'missing required sections',
        'synced_commit': 'synced_commit is not a full sha',
        'orphans': 'orphans: no other page links here (root pages excluded)'}
SOFT = {'open_conflicts': 'open conflicts: no "Resolved YYYY-MM-DD:" line',
        'long_pages': 'pages over %d lines' % MAX_LINES,
        'unresolved_links': 'to-do links: no page yet (not an error)'}


def read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except FileNotFoundError:
        return ''


class Page:
    def __init__(self, path):
        self.path = path
        self.folder = os.path.dirname(path) or '.'
        self.name = os.path.basename(path)[:-3]
        self.text = read(path)
        self.meta, self.body, self.problems = {}, self.text, []
        parts = re.match(r'---\n(.*?\n)?---[ \t]*(?:\n|\Z)', self.text, re.S)
        if parts:
            self.body = self.text[parts.end():]
            self.parse(parts.group(1) or '')
        else:
            self.problems.append('no frontmatter')
        self.prose = re.sub(r'^(```|~~~).*?^\1[^\n]*$|`[^`\n]*`', '', self.body, flags=re.S | re.M)

    def parse(self, block):
        key = None
        for line in block.splitlines():
            field = re.match(r'([A-Za-z_][\w-]*):(?:\s+(.*))?$', line)
            if field:
                key = field.group(1)
                self.meta[key] = (field.group(2) or '').split(' #')[0].strip()
            elif key and re.match(r'\s+\S|- ', line):
                self.meta[key] += ' ' + line.strip()
            elif line.strip() and not line.startswith('#'):
                self.problems.append('bad line: ' + line[:40])
        self.problems += ['no ' + k for k in REQUIRED_KEYS if not self.meta.get(k)]

    def summary(self):
        found = re.search(r'^##\s+What it is\s*\n(.*?)(?=\n##\s|\Z)', self.body, re.S | re.M)
        text = re.sub(r'\s+', ' ', found.group(1) if found else re.sub(r'\A\s*# .*', '', self.body)).strip()
        text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
        text = re.sub(r'\[\[([^\]|]+)\|([^\]]+)\]\]', r'\2', text)
        text = re.sub(r'\[\[([^\]]+)\]\]', r'\1', text).replace('`', '')
        first = re.split(r'(?<=[.!?])\s+', text)[0]
        if len(first) > SUMMARY_CHARS:
            first = first[:SUMMARY_CHARS - 3].rstrip() + '...'
        return first.strip()

    def links(self):
        targets = (t.split('|')[0].split('#')[0].rstrip('\\').strip()
                   for t in re.findall(r'\[\[([^\[\]]+)\]\]', self.prose))
        return {t for t in targets if t}

    def has_open_conflict(self):
        sections = re.split(r'^(?=#{1,2} )', self.prose, flags=re.M)
        return any(re.match(r'## Conflicts\b', s) and not re.search(r'Resolved \d{4}-\d{2}-\d{2}:', s)
                   for s in sections)


def scan():
    """Every page of the wiki, and the name of every file a link can point at."""
    pages, targets = [], set()
    for folder, dirs, files in os.walk('.'):
        root = folder == '.'
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != 'node_modules']
        parts = os.path.relpath(folder, '.').split(os.sep)
        for name in files:
            targets.add(name.lower())
            if name.endswith('.md') and parts[0] not in SKIP_ROOT_DIRS and not (root and name in SKIP_ROOT_FILES):
                pages.append(Page(os.path.relpath(os.path.join(folder, name), '.')))
    return sorted(pages, key=lambda p: ([] if p.folder == '.' else p.folder.split(os.sep), p.name)), targets


def render(pages):
    out = ['# Index', '',
           'The catalog. Every page in this wiki appears here exactly once, grouped by folder.',
           'Read this first, then drill into the pages it points at. See `AGENTS.md` for the rules.', '',
           '**%d pages** · rebuild with `python3 scripts/build-index.py`' % len(pages), '']
    folder = None
    for page in pages:
        if page.folder != folder:
            if folder is not None:
                out.append('')
            folder = page.folder
            depth = 0 if folder == '.' else folder.count(os.sep)
            out += ['#' * min(6, 2 + depth) + ' ' + ('Root' if folder == '.' else folder), '']
        out.append('- [[%s]] — %s' % (page.name, page.summary()))
    return '\n'.join(out) + '\n'


def write(text):
    mode = os.stat('index.md').st_mode & 0o777 if os.path.exists('index.md') else 0o644
    fd, tmp = tempfile.mkstemp(prefix='.index-', dir='.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, 'index.md')
    except BaseException:
        os.unlink(tmp)
        raise


def entries(text):
    return dict(re.findall(r'^- \[\[([^\]]+)\]\] — (.*)$', text, re.M))


def ingests_since_lint():
    count = 0
    for ops in re.findall(r'^## \[\d{4}-\d{2}-\d{2}\] ([a-z+]+) \|', read('log.md'), re.M):
        if 'lint' in ops.split('+'):
            count = 0
        elif 'ingest' in ops.split('+'):
            count += 1
    return count


def check(pages, targets):
    live_text, want_text = read('index.md'), render(pages)
    live, want = entries(live_text), entries(want_text)
    found = {k: [] for k in (*HARD, *SOFT)}
    found['index_missing'] = sorted(set(want) - set(live))
    found['index_stale'] = sorted(set(live) - set(want))
    found['index_summary'] = sorted(n for n in want if n in live and want[n] != live[n])
    if live_text != want_text and not any(found.values()):
        found['index_layout'] = ['index.md']

    inbound, missing = set(), {}
    for page in pages:
        for link in page.links():
            name = link.split('/')[-1].lower()
            name = name[:-3] if name.endswith('.md') else name
            if name != page.name.lower():
                inbound.add(name)
            if name not in targets and name + '.md' not in targets:
                missing.setdefault(link, []).append(page.path)
    found['unresolved_links'] = ['%s <- %s' % (l, ', '.join(p)) for l, p in sorted(missing.items())]

    for page in pages:
        if page.has_open_conflict():
            found['open_conflicts'].append(page.path)
        if page.text.count('\n') > MAX_LINES:
            found['long_pages'].append(page.path)
        if page.folder == '.':
            continue
        if page.problems:
            found['frontmatter'].append('%s: %s' % (page.path, '; '.join(page.problems)))
        absent = [s for s in REQUIRED_SECTIONS if not re.search('^%s[ \t]*$' % s, page.prose, re.M)]
        if absent:
            found['sections'].append('%s: %s' % (page.path, ', '.join(absent)))
        if 'synced_commit' in page.meta and not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', page.meta['synced_commit'].strip('"\'')):
            found['synced_commit'].append(page.path)
        if page.name.lower() not in inbound:
            found['orphans'].append(page.path)
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--ingests-since-lint', action='store_true')
    args = parser.parse_args()
    if args.ingests_since_lint:
        print(ingests_since_lint())
        return 0
    pages, targets = scan()
    if not args.check:
        write(render(pages))
        print('index.md rebuilt: %d pages' % len(pages))
        return 0
    found = check(pages, targets)
    failed = any(found[k] for k in HARD)
    if args.json:
        print(json.dumps(dict(found, pages=len(pages), ingests_since_lint=ingests_since_lint(), ok=not failed),
                         ensure_ascii=False, indent=1))
        return int(failed)
    print('%d pages, %d ingests since the last lint' % (len(pages), ingests_since_lint()))
    for label, group in (('ERROR', HARD), ('note', SOFT)):
        for key, title in group.items():
            if found[key]:
                print('\n%s %s (%d)' % (label, title, len(found[key])))
                print('\n'.join('  ' + item for item in found[key]))
    print('\n' + ('FAILED' if failed else 'OK'))
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
