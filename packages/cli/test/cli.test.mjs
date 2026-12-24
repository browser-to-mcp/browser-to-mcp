import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import {
  chmodSync,
  existsSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

import { setupMode } from '../dist/cli.js';
import { copyTemplates, selectTemplates } from '../dist/commands/templates.js';
import { ensurePrivateDirectory, readManifest, runtimePaths } from '../dist/config/paths.js';
import { ensureChromium, installDiagnostic } from '../dist/runtime/chromium.js';
import { resolveUv } from '../dist/runtime/uv.js';

function temporary(t) {
  const dir = mkdtempSync(join(tmpdir(), 'browser-to-mcp-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test('the CLI, runtime, lockfile and changelog agree on the npm version', () => {
  const { version } = JSON.parse(readFileSync('package.json', 'utf8'));
  const lock = JSON.parse(readFileSync('../../package-lock.json', 'utf8'));
  const notes = readFileSync('../../CHANGELOG.md', 'utf8');
  const cli = spawnSync(process.execPath, ['dist/index.js', '--version'], { encoding: 'utf8' });

  assert.equal(cli.status, 0, cli.stderr);
  assert.equal(cli.stdout.trim(), version);
  assert.equal(readManifest().version, version);
  assert.equal(lock.packages['packages/cli'].version, version);
  assert.ok(notes.includes(`## npm ${version} - `), 'Add release notes for the CLI version');
});

test('help, version, and template discovery work offline without creating a runtime', (t) => {
  const home = join(temporary(t), 'unused');
  for (const args of [['--version'], ['--help'], ['init', '-h'], ['templates']]) {
    const result = spawnSync(process.execPath, ['dist/index.js', ...args], {
      encoding: 'utf8',
      env: { ...process.env, BROWSER_TO_MCP_HOME: home, BROWSER_TO_MCP_UV: '/missing' },
    });
    assert.equal(result.status, 0, result.stderr);
    assert.ok(result.stdout.trim());
  }
  assert.equal(existsSync(home), false);
});

test('only browser-backed commands install Chromium', () => {
  for (const [command, ...args] of [
    ['doctor'],
    ['validate'],
    ['dry-run'],
    ['replay', '-h'],
    ['record', '--help'],
    ['connect', 'codex', '--dry-run'],
    ['connect', 'codex', '--only', 'jobs'],
    ['jobs', 'server'],
    ['library', 'list'],
  ]) {
    assert.equal(setupMode(command, args), 'engine');
  }
  for (const [command, ...args] of [
    ['ui'],
    ['discover'],
    ['replay'],
    ['connect', 'codex'],
    ['jobs', 'worker'],
    ['library', 'server'],
    ['library', 'enable'],
    ['server'],
  ]) {
    assert.equal(setupMode(command, args), 'browser');
  }
  assert.equal(setupMode('record', []), 'full-browser');
  assert.equal(setupMode('discover', ['--browser-channel', 'chromium']), 'full-browser');
  assert.equal(setupMode('discover', ['--browser-channel=chromium']), 'full-browser');
});

test('Chromium setup reports download and local failures without exposing installer output', () => {
  for (const [details, expected] of [
    ['Download failed: server returned code 502', /HTTP 502/],
    ['Download failed: ECONNRESET', /chromium_download.*HTTPS_PROXY/],
    ['EACCES: denied', /chromium_install.*cannot write/],
    ['ENOSPC', /chromium_install.*disk space/],
    ['unknown error', /chromium_install/],
  ]) {
    const message = installDiagnostic(details + ' https://user:secret@example.org/private');
    assert.match(message, expected);
    assert.doesNotMatch(message, /secret|private|example.org|403/);
  }
  const ffmpeg = installDiagnostic(
    'Downloading (playwright chromium v123)\nDownloading (playwright ffmpeg v456)\n' +
      'Download failed: server returned code 403',
  );
  assert.match(ffmpeg, /ffmpeg v456.*HTTP 403/);
  assert.doesNotMatch(ffmpeg, /v123/);
});

test('a failed sandbox check invalidates readiness without attempting a download', (t) => {
  const environment = temporary(t);
  const python = join(environment, 'python');
  const paths = { environment, python };
  writeFileSync(python, '#!/bin/sh\nexit 0\n', { mode: 0o700 });
  ensureChromium(paths, 'browser');

  writeFileSync(
    python,
    `#!/bin/sh
if [ "$2" = "-m" ]; then
  touch "$0.download"
  exit 1
fi
echo 'chromium_sandbox — Sandbox unavailable.' >&2
exit 1
`,
  );
  assert.throws(() => ensureChromium(paths, 'repair'), /chromium_sandbox/);
  assert.throws(() => ensureChromium(paths, 'browser'), /chromium_sandbox/);
  assert.equal(existsSync(python + '.download'), false);
});

test('runtime permissions and symlinks are checked without changing existing permissions', (t) => {
  const dir = temporary(t);
  const home = join(dir, 'private');
  ensurePrivateDirectory(home);
  assert.equal(statSync(home).mode & 0o777, 0o700);
  const link = join(dir, 'link');
  symlinkSync(home, link);
  assert.throws(() => ensurePrivateDirectory(link), /symlink/);
  chmodSync(home, 0o755);
  assert.throws(() => ensurePrivateDirectory(home), /0700/);
  assert.equal(statSync(home).mode & 0o777, 0o755);
});

test('two engine revisions cannot overwrite the same installed environment', () => {
  const engine = { version: '1.0.0', wheel: 'example.whl', revision: 'first' };
  const first = runtimePaths('/example', engine);
  const second = runtimePaths('/example', { ...engine, revision: 'second' });
  assert.notEqual(first.executable, second.executable);
});

test('reject unknown names and preserve existing files and symlink destinations', (t) => {
  assert.throws(() => selectTemplates(['../secret']), /Unknown template/);
  assert.deepEqual(selectTemplates(['books', 'books']), ['books']);
  const dir = temporary(t);
  const original = join(dir, 'books.yaml');
  writeFileSync(original, 'custom');
  symlinkSync(original, join(dir, 'clothing.yaml'));
  copyTemplates(dir, ['books', 'clothing']);
  assert.equal(readFileSync(original, 'utf8'), 'custom');
});

test('unverified downloads never reach extraction or the executable cache', async (t) => {
  const home = temporary(t);
  const override = process.env.BROWSER_TO_MCP_UV;
  delete process.env.BROWSER_TO_MCP_UV;
  t.after(() => {
    if (override !== undefined) {
      process.env.BROWSER_TO_MCP_UV = override;
    }
  });
  t.mock.method(globalThis, 'fetch', async () => new Response('untrusted'));
  await assert.rejects(resolveUv(home), /checksum mismatch/);
  assert.deepEqual(readdirSync(home), []);
});

test('template activation refuses unsupported selections before runtime setup', () => {
  for (const args of [
    ['../clothing'],
    ['hn_search'],
    ['clothing', '--approve', '--dry-run'],
    ['clothing', 'books'],
  ]) {
    const result = spawnSync(
      process.execPath,
      ['dist/index.js', 'templates', 'enable', ...args],
      {
        env: { ...process.env, BROWSER_TO_MCP_HOME: 'invalid-relative-path' },
        encoding: 'utf8',
      },
    );
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Unknown template|no bundled test plan|Usage:/);
    assert.doesNotMatch(result.stderr, /BROWSER_TO_MCP_HOME/);
  }
});
