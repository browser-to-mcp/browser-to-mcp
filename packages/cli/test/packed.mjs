import assert from 'node:assert/strict';
import { execFile, execFileSync, spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { test } from 'node:test';
import { promisify } from 'node:util';

async function mcpRequest({ command, args, env }, cwd, method, params) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, timeout: 30_000 });
  const closed = once(child, 'close');
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const send = (request) =>
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', ...request }) + '\n');
  try {
    send({
      id: 1,
      method: 'initialize',
      params: {
        protocolVersion: '2025-06-18',
        capabilities: {},
        clientInfo: { name: 'test', version: '1' },
      },
    });
    const initialized = JSON.parse((await lines.next()).value);
    assert.equal(initialized.id, 1);
    assert.ok(initialized.result.capabilities.tools);
    send({ method: 'notifications/initialized' });
    send({ id: 2, method, params });
    const response = JSON.parse((await lines.next()).value);
    assert.equal(response.id, 2);
    assert.equal(response.error, undefined);
    return response.result;
  } finally {
    child.stdin.end();
    await closed;
  }
}

async function listTools(server, cwd) {
  const result = await mcpRequest(server, cwd, 'tools/list', {});
  return result.tools.map((tool) => tool.name);
}

async function checkDashboard(command, options) {
  const child = spawn(command, ['ui'], { ...options, timeout: 30_000 });
  const closed = once(child, 'close');
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  try {
    const url = new URL((await lines.next()).value);
    const page = await fetch(url.origin);
    assert.match(await page.text(), /Local tools/);
    const status = await fetch(new URL('/api', url), {
      method: 'POST',
      headers: {
        Origin: url.origin,
        'Content-Type': 'application/json',
        Authorization: 'Bearer ' + url.hash.slice(1),
      },
      body: JSON.stringify({ operation: 'status', arguments: {} }),
    });
    assert.equal(status.status, 200);
    assert.equal((await status.json()).worker_ready, true);
  } finally {
    child.kill('SIGINT');
    const [code] = await closed;
    assert.equal(code, 0);
  }
}

async function replayStarter(command, options) {
  const site = createServer((req, res) => {
    res.setHeader('Content-Type', 'text/html');
    res.end('<main>One local result</main>');
  });
  site.listen(0, '127.0.0.1');
  await once(site, 'listening');
  try {
    const source = readFileSync(join(options.cwd, 'starters/wikipedia_search.yaml'), 'utf8');
    const local = source
      .replace('https://en.wikipedia.org', `http://127.0.0.1:${site.address().port}`)
      .replace('en.wikipedia.org', '127.0.0.1');
    const workflows = join(options.cwd, 'workflows');
    mkdirSync(workflows);
    writeFileSync(join(workflows, 'local.yaml'), local);
    const result = await promisify(execFile)(
      command,
      ['replay', 'workflows/local.yaml', '--input', 'query=test'],
      options,
    );
    const replay = JSON.parse(result.stdout);
    assert.equal(replay.outputs.results, 'One local result');

    const call = await mcpRequest(
      { command, args: ['server', '--workflow-dir', 'workflows'], env: options.env },
      options.cwd,
      'tools/call',
      { name: 'wikipedia_search', arguments: { query: 'test' } },
    );
    assert.equal(call.isError, false);
    assert.deepEqual(call.structuredContent.outputs, replay.outputs);
    assert.equal(call.structuredContent.manifest_digest, replay.manifest_digest);
    assert.notEqual(call.structuredContent.trace_path, replay.trace_path);
    const trace = JSON.parse(
      readFileSync(join(options.cwd, call.structuredContent.trace_path)),
    );
    assert.equal(trace.status, 'completed');
  } finally {
    site.close();
  }
}

test('install and exercise the release outside the checkout', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'browser-to-mcp release '));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  execFileSync('npm', ['pack', '--silent', '--pack-destination', dir]);
  const archive = join(
    dir,
    readdirSync(dir).find((name) => name.endsWith('.tgz')),
  );
  const cwd = join(dir, 'consumer project');
  const prefix = join(dir, 'global');
  const home = join(dir, 'runtime');
  const options = {
    cwd,
    encoding: 'utf8',
    timeout: 300_000,
    env: { ...process.env, BROWSER_TO_MCP_HOME: home, CODEX_HOME: join(dir, 'codex') },
  };
  mkdirSync(cwd);
  execFileSync(
    'npm',
    [
      'install',
      '--global',
      '--prefix',
      prefix,
      '--offline',
      '--ignore-scripts',
      '--no-audit',
      '--no-fund',
      archive,
    ],
    options,
  );
  const cli = join(prefix, 'bin/browser-to-mcp');
  const run = (...args) => execFileSync(cli, args, options);
  assert.equal(run('--version').trim(), JSON.parse(readFileSync('package.json')).version);
  assert.equal(existsSync(home), false);
  assert.match(
    execFileSync(
      'npx',
      ['--offline', '--yes', '--package', archive, 'browser-to-mcp', 'templates'],
      options,
    ),
    /wikipedia_search/,
  );

  run('init');
  const health = JSON.parse(run('doctor'));
  assert.equal(health.status, 'ready');
  assert.equal(health.sandbox, true);
  const missing = spawnSync(cli, ['doctor'], {
    ...options,
    env: { ...options.env, PLAYWRIGHT_BROWSERS_PATH: join(dir, 'missing') },
  });
  assert.equal(missing.status, 2);
  assert.equal(JSON.parse(missing.stderr).category, 'chromium_missing');

  const starters = readdirSync(join(cwd, 'starters'));
  assert.equal(starters.length, 5);
  for (const starter of starters) {
    assert.equal(JSON.parse(run('validate', join('starters', starter))).status, 'valid');
  }
  assert.match(run('init', '--template', 'books'), /Kept existing/);
  const invalid = spawnSync(cli, ['validate', 'missing.yaml'], options);
  assert.equal(invalid.status, 2);
  assert.equal(JSON.parse(invalid.stderr).status, 'invalid');

  await replayStarter(cli, options);
  await checkDashboard(cli, options);
  const directoryTools = await listTools(
    {
      command: cli,
      args: ['server', '--workflow-dir', 'starters'],
      env: options.env,
    },
    cwd,
  );
  assert.equal(directoryTools.length, starters.length);
  assert.ok(directoryTools.includes('practice_clothing'));

  for (const name of ['clothing', 'books', 'laptops']) {
    const review = JSON.parse(run('templates', 'enable', name, '--dry-run'));
    assert.equal(review.status, 'preview');
    assert.ok(review.checks.length >= 3);
    assert.ok(existsSync(review.plan));
    assert.ok(!review.workflow.startsWith(cwd));
  }
  const refused = spawnSync(cli, ['templates', 'enable', 'clothing'], options);
  assert.equal(refused.status, 2);
  assert.match(refused.stderr, /--approve/);
  assert.deepEqual(JSON.parse(run('library', 'list')), []);
  const imported = JSON.parse(
    run('library', 'import', 'starters/clothing.yaml', '--origin', 'test'),
  );
  assert.equal(imported.version.state, 'draft');
  const config = JSON.parse(run('connect', 'codex', '--dry-run')).mcpServers;
  const jobs = await listTools(config['browser-to-mcp-jobs'], dir);
  assert.ok(jobs.includes('start_task_build_job'));
  assert.deepEqual(await listTools(config['browser-to-mcp'], dir), []);
  assert.equal(existsSync(join(dir, '.browser-to-mcp-library')), false);
});
