import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';
import {
  affectsPackage,
  checksPassed,
  nextAlpha,
  verifyDownload,
} from '../scripts/release-plan.mjs';

const registry = {
  'dist-tags': { latest: '0.0.1-alpha.2' },
  versions: { '0.0.1-alpha.2': {} },
};

test('only successful push checks on the current main revision can stage', () => {
  const runs = ['test.yml', 'lint.yml', 'workflow-contract.yml'].map((file, id) => ({
    id,
    path: '.github/workflows/' + file,
    event: 'push',
    head_branch: 'main',
    head_sha: 'abc',
    status: 'completed',
    conclusion: 'success',
  }));
  assert.ok(checksPassed(runs, 'abc'));
  assert.ok(!checksPassed(runs, 'older'));
  assert.ok(!checksPassed(runs.slice(1), 'abc'));
  for (const change of [
    { event: 'pull_request' },
    { head_branch: 'fork' },
    { status: 'queued' },
    { conclusion: 'failure' },
    { conclusion: 'cancelled' },
  ]) {
    assert.ok(!checksPassed([{ ...runs[0], ...change }, ...runs.slice(1)], 'abc'));
  }
  assert.ok(!checksPassed([...runs, { ...runs[0], id: 10, status: 'in_progress' }], 'abc'));
});

test('version allocation skips staged numbers and never replaces stable releases', () => {
  assert.equal(nextAlpha('0.0.1-alpha.3', registry, []), '0.0.1-alpha.3');
  assert.equal(nextAlpha('0.0.1-alpha.1', registry, []), '0.0.1-alpha.3');
  assert.equal(
    nextAlpha('0.0.1-alpha.3', registry, ['0.0.1-alpha.10', '0.1.0-alpha.21']),
    '0.0.1-alpha.11',
  );
  assert.throws(() => nextAlpha('0.0.1', registry, []), /alpha/);
  assert.throws(() => nextAlpha('0.0.2-alpha.1', registry, []), /series/);
  const stable = { ...registry, 'dist-tags': { latest: '0.0.1' } };
  assert.throws(() => nextAlpha('0.0.1-alpha.3', stable, []), /series/);
});

test('unchanged builds, tests, docs and CI-only pushes do not consume a version', () => {
  assert.ok(!affectsPackage([]));
  assert.ok(
    !affectsPackage([
      'README.md',
      'packages/cli/test/cli.test.mjs',
      '.github/workflows/test.yml',
    ]),
  );
  for (const path of [
    'package-lock.json',
    'packages/cli/src/index.ts',
    'packages/cli/package.json',
    'src/browser_to_mcp/cli.py',
    'workflows/hn_search.yaml',
    'examples/catalog/books.yaml',
    'tests/fixtures/catalogs/shared-books-2026-11-01/plan.json',
  ]) {
    assert.ok(affectsPackage([path]), path);
  }
});

test('public install check requires an exact version, annotated tag and matching bytes', () => {
  const bytes = Buffer.from('test archive');
  const integrity = 'sha512-' + createHash('sha512').update(bytes).digest('base64');
  const version = '0.0.1-alpha.12';
  const data = { name: 'browser-to-mcp', version, integrity };
  const tag = `tag Staged browser-to-mcp@${version} with integrity ${integrity}`;
  verifyDownload(version, tag, data, bytes);
  for (const difference of [
    { name: 'other' },
    { version: '0.0.1-alpha.11' },
    { integrity: 'wrong' },
  ]) {
    assert.throws(() => verifyDownload(version, tag, { ...data, ...difference }, bytes));
  }
  assert.throws(() => verifyDownload(version, tag.replace('tag ', 'commit '), data, bytes));
  assert.throws(() => verifyDownload(version, tag.replace('.12', '.13'), data, bytes));
  assert.throws(() => verifyDownload(version, tag, data, Buffer.from('different')));
});
