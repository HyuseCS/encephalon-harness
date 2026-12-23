import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'scripts', 'build-index.py')

META = {'title': 'x', 'type': 'reference', 'tags': '[a]', 'status': 'active', 'source': 'x', 'updated': '2026-01-01'}

EXPECTED = '''# Index

The catalog. Every page in this wiki appears here exactly once, grouped by folder.
Read this first, then drill into the pages it points at. See `AGENTS.md` for the rules.

**5 pages** · rebuild with `python3 scripts/build-index.py`

## Root

- [[Home]] — Start here.

## 00 First

- [[Alpha]] — Alpha is first.

### 00 First/Sub

- [[Beta]] — Beta uses Alpha text and code.

## 00 First Aid

- [[Gamma]] — Gamma is here.

## 01 Second

- [[Delta]] — Delta is last.
'''


def page(what='It is a page.', related='[[Home]]', extra='', **meta):
    meta = {k: v for k, v in dict(META, **meta).items() if v is not None}
    front = ''.join('%s: %s\n' % kv for kv in meta.items())
    return '---\n%s---\n# T\n\n## What it is\n%s\n%s\n## Related\n%s\n' % (front, what, extra, related)


class BuildIndex(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = tmp.name
        self.put('Home.md', '# Home\n\nStart here. [[Alpha]] [[Beta]] [[Gamma]] [[Delta]]\n')
        self.put('00 First/Alpha.md', page('Alpha is first. Second sentence.'))
        self.put('00 First/Sub/Beta.md', page('**Beta** uses [[Alpha|Alpha text]]\nand `code`. More.'))
        self.put('00 First Aid/Gamma.md', page('Gamma is here.'))
        self.put('01 Second/Delta.md', page('Delta is last.'))

    def put(self, path, text):
        full = os.path.join(self.vault, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w', encoding='utf-8') as f:
            f.write(text)

    def read(self, path='index.md'):
        with open(os.path.join(self.vault, path), encoding='utf-8') as f:
            return f.read()

    def run_script(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.vault, capture_output=True, text=True)

    def build(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)

    def check(self, ok):
        before = {p: os.stat(os.path.join(self.vault, p)).st_mtime_ns for p in os.listdir(self.vault)}
        r = self.run_script('--check', '--json')
        self.assertEqual(r.stderr, '')
        self.assertEqual(before, {p: os.stat(os.path.join(self.vault, p)).st_mtime_ns for p in os.listdir(self.vault)})
        found = json.loads(r.stdout)
        self.assertEqual((r.returncode, found['ok']), (0, True) if ok else (1, False), found)
        return found

    def test_exact_output(self):
        for path in ('raw/a.md', 'harness/b.md', 'scripts/c.md', '.hidden/d.md', 'node_modules/e.md',
                     'AGENTS.md', 'log.md', 'README.md', '00 First/not-a-page.txt'):
            self.put(path, page('Never listed.'))
        self.build()
        self.assertEqual(self.read(), EXPECTED)
        self.assertEqual([f for f in os.listdir(self.vault) if f.startswith('.index')], [])

    def test_harness_folder_names_are_only_special_at_the_root(self):
        self.put('01 Second/scripts/Deploy.md', page('Deploy notes.'))
        self.build()
        self.assertIn('- [[Deploy]] — Deploy notes.', self.read())

    def test_second_build_changes_nothing(self):
        self.build()
        first = self.read()
        os.chmod(os.path.join(self.vault, 'index.md'), 0o640)
        self.build()
        self.assertEqual(self.read(), first)
        self.assertEqual(os.stat(os.path.join(self.vault, 'index.md')).st_mode & 0o777, 0o640)

    def test_heading_depth_is_capped(self):
        self.put('a/b/c/d/e/f/Deep.md', page())
        self.build()
        self.assertIn('\n###### a/b/c/d/e/f\n', self.read())
        self.assertNotIn('#######', self.read())

    def test_long_summary_is_cut_visibly(self):
        self.put('01 Second/Delta.md', page('word ' * 60 + 'end.'))
        self.build()
        line = next(l for l in self.read().splitlines() if '[[Delta]]' in l)
        self.assertTrue(line.endswith('...'))
        self.assertLessEqual(len(line.split(' — ')[1]), 170)

    def test_clean_vault_passes(self):
        self.build()
        self.check(ok=True)

    def test_index_drift(self):
        self.build()
        self.put('01 Second/New.md', page(related='[[New2]] [[Home]]'))
        os.remove(os.path.join(self.vault, '00 First Aid/Gamma.md'))
        self.put('01 Second/Delta.md', page('Delta changed. [[New]]'))
        found = self.check(ok=False)
        self.assertEqual((found['index_missing'], found['index_stale'], found['index_summary']),
                         (['New'], ['Gamma'], ['Delta']))
        self.build()
        self.put('index.md', self.read().replace('## 01 Second', '## Wrong'))
        self.assertEqual(self.check(ok=False)['index_layout'], ['index.md'])

    def problem(self, key, text, expect):
        self.put('01 Second/Delta.md', text)
        self.build()
        found = self.check(ok=False)
        self.assertEqual(len(found[key]), 1, found)
        self.assertIn('Delta.md', found[key][0])
        self.assertIn(expect, found[key][0])

    def test_no_frontmatter(self):
        self.problem('frontmatter', page().split('---\n', 2)[2], 'no frontmatter')

    def test_missing_or_empty_key(self):
        self.problem('frontmatter', page(status=None), 'no status')
        self.problem('frontmatter', page(status=''), 'no status')

    def test_malformed_frontmatter_line(self):
        self.problem('frontmatter', page().replace('status: active', 'status: active\nnot a key'), 'bad line')

    def test_list_values_are_fine(self):
        self.put('01 Second/Delta.md', page('Delta is last.', tags='\n  - a\n  - b', source='\n- one\n- two'))
        self.build()
        self.check(ok=True)

    def test_missing_sections(self):
        self.problem('sections', page().replace('## Related', '## Links'), '## Related')
        self.problem('sections', page().replace('## What it is', '```\n## What it is\n```'), '## What it is')

    def test_synced_commit(self):
        for bad in ('abcd', 'a' * 50, 'a' * 40 + ' and a note', 'A' * 40):
            self.problem('synced_commit', page(synced_commit=bad), 'Delta.md')
        for good in ('a' * 40, 'a' * 64):
            self.put('01 Second/Delta.md', page('Delta is last.', synced_commit=good))
            self.build()
            self.check(ok=True)

    def test_orphan(self):
        self.put('Home.md', self.read('Home.md').replace('[[Delta]]', '`[[Delta]]`'))
        self.problem('orphans', page('See [[Delta]] itself.'), 'Delta.md')

    def test_conflicts(self):
        opened = '## Conflicts\nA says 1. B says 2.\n\n## Next\nResolved 2026-01-01: other section.\n'
        self.put('01 Second/Delta.md', page(extra=opened))
        self.build()
        self.assertEqual(self.check(ok=True)['open_conflicts'], ['01 Second/Delta.md'])
        self.put('01 Second/Delta.md', page(extra=opened.replace('B says 2.', 'B says 2.\nResolved 2026-01-02: B holds.')))
        self.assertEqual(self.check(ok=True)['open_conflicts'], [])

    def test_long_page_is_a_note(self):
        self.put('01 Second/Delta.md', page('Delta is last.', extra='line\n' * 401))
        self.build()
        self.assertEqual(self.check(ok=True)['long_pages'], ['01 Second/Delta.md'])

    def test_unresolved_links_are_to_do_items(self):
        self.put('raw/ingested/paper.pdf', '')
        links = '[[Not Yet]] [[alpha#Part|x]] [[raw/ingested/paper.pdf]] [[#Here]] [[00 First/Alpha]] `[[code]]`'
        self.put('01 Second/Delta.md', page('Delta is last.', related=links))
        self.build()
        self.assertEqual(self.check(ok=True)['unresolved_links'], ['Not Yet <- 01 Second/Delta.md'])

    def test_ingests_since_lint(self):
        def count(*ops):
            self.put('log.md', '# Log\n' + ''.join('\n## [2026-01-01] %s | x\ntext about ingest | lint\n' % o for o in ops))
            return self.run_script('--ingests-since-lint').stdout.strip()
        self.assertEqual(count('ingest', 'lint', 'ingest', 'sync', 'sync+ingest', 'query'), '2')
        self.assertEqual(count('ingest', 'ingest', 'sync+lint'), '0')
        self.assertEqual(count('ingest', 'ingest+build'), '2')
        os.remove(os.path.join(self.vault, 'log.md'))
        self.assertEqual(self.run_script('--ingests-since-lint').stdout.strip(), '0')

    def test_text_report(self):
        self.build()
        self.put('01 Second/New.md', page())
        r = self.run_script('--check')
        self.assertEqual(r.returncode, 1)
        self.assertIn('ERROR pages missing from index.md (1)\n  New', r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith('FAILED'))


if __name__ == '__main__':
    unittest.main()
