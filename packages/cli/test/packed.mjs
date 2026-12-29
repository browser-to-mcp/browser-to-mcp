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
import { join, resolve } from 'node:path';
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

async function checkBrowserSetup(cli, options, dir) {
  const requests = [];
  const denied = createServer((req, res) => {
    requests.push(req.url);
    res.writeHead(403).end('private error page');
  });
  denied.listen(0, '127.0.0.1');
  await once(denied, 'listening');
  try {
    const host = `http://127.0.0.1:${denied.address().port}/private-mirror`;
    const env = {
      ...options.env,
      NO_PROXY: '127.0.0.1',
      no_proxy: '127.0.0.1',
      PLAYWRIGHT_DOWNLOAD_HOST: host,
      PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST: host,
    };
    const missing = {
      ...options,
      env: { ...env, PLAYWRIGHT_BROWSERS_PATH: join(dir, 'empty cache') },
    };
    const execute = promisify(execFile);
    await assert.rejects(execute(cli, ['init'], missing), (error) => {
      assert.equal(error.code, 1);
      assert.equal(error.stdout, '');
      assert.match(error.stderr, /chromium_download.*chromium-headless-shell v\d+.*HTTP 403/);
      assert.match(error.stderr, /PLAYWRIGHT_BROWSERS_PATH/);
      assert.match(error.stderr, /PLAYWRIGHT_DOWNLOAD_HOST/);
      assert.doesNotMatch(error.stderr, /private-mirror|private error page|127\.0\.0\.1/);
      return true;
    });
    assert.ok(requests.length > 0);
    requests.length = 0;

    await assert.rejects(execute(cli, ['doctor'], missing), (error) => {
      assert.equal(error.code, 2);
      assert.equal(JSON.parse(error.stderr).category, 'chromium_missing');
      return true;
    });
    const tools = await listTools(
      { command: cli, args: ['server', '--workflow-dir', 'starters'], env: missing.env },
      options.cwd,
    );
    assert.ok(tools.length);
    assert.deepEqual(requests, [], 'doctor and tool discovery must stay off the CDN');
    await assert.rejects(
      execute(
        cli,
        ['replay', 'starters/wikipedia_search.yaml', '--input', 'query=local'],
        missing,
      ),
      (error) => {
        assert.match(error.stderr, /chromium_download.*HTTP 403/);
        assert.doesNotMatch(error.stderr, /private-mirror|private error page/);
        return true;
      },
    );
    assert.ok(requests.length > 0);
    requests.length = 0;
    const retry = await execute(cli, ['init', '--template', 'books'], { ...options, env });
    assert.match(retry.stdout, /Kept existing/);
    assert.doesNotMatch(retry.stderr, /Installing Chromium/);
    assert.deepEqual(requests, [], 'doctor and a cached install must stay off the CDN');
  } finally {
    denied.close();
  }
}

function pack(dir) {
  execFileSync('npm', ['pack', '--silent', '--pack-destination', dir]);
  return join(
    dir,
    readdirSync(dir).find((name) => name.endsWith('.tgz')),
  );
}

test('install and exercise the release outside the checkout', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'browser-to-mcp release '));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const archive = process.env.BROWSER_TO_MCP_TEST_TARBALL || pack(dir);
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
  t.diagnostic(
    `Chromium ${health.chromium} started with sandboxing on ${process.platform}/${process.arch}.`,
  );
  await checkBrowserSetup(cli, options, dir);
  t.diagnostic('Verified HTTP 403 reporting and cache reuse without a browser download.');

  const starters = readdirSync(join(cwd, 'starters'));
  assert.equal(starters.length, 5);
  for (const starter of starters) {
    assert.equal(JSON.parse(run('validate', join('starters', starter))).status, 'valid');
  }
  const plan = JSON.parse(run('suggest-tests', join('starters', 'wikipedia_search.yaml')));
  assert.equal(plan.proposed_for.generator, 'workflow-v1');
  assert.equal(plan.mode, null);
  assert.ok(plan.cases.length > 0 && plan.cases.every((item) => item.expected === null));
  const invalid = spawnSync(cli, ['validate', 'missing.yaml'], options);
  assert.equal(invalid.status, 2);
  assert.equal(JSON.parse(invalid.stderr).status, 'invalid');

  await replayStarter(cli, options);
  t.diagnostic('Verified local browser replay through the CLI and MCP tools/call.');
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
  const browsers = options.env.PLAYWRIGHT_BROWSERS_PATH;
  if (browsers) {
    assert.equal(
      config['browser-to-mcp'].env.PLAYWRIGHT_BROWSERS_PATH,
      browsers === '0' ? browsers : resolve(cwd, browsers),
    );
  }
  const jobServer = config['browser-to-mcp-jobs'];
  assert.deepEqual(jobServer.args.slice(-2), ['server', '--managed']);
  const jobs = await mcpRequest(jobServer, dir, 'tools/list', {});
  const start = jobs.tools.find((tool) => tool.name === 'start_task_build_job');
  assert.ok(start);
  for (const option of ['retrieve', 'count', 'static_only', 'temporary']) {
    assert.ok(start.inputSchema.properties[option], option);
  }
  const library = config['browser-to-mcp'];
  assert.deepEqual(await listTools(library, dir), ['run_saved_task']);
  const lookup = await mcpRequest(library, dir, 'tools/call', {
    name: 'run_saved_task',
    arguments: {
      lookup_only: true,
      task: {
        start_url: 'https://books.toscrape.com/catalogue/category/books/travel_2/index.html',
        fields: { title: {}, price_text: {}, product_url: { link_path_prefix: '/catalogue/' } },
        allowed_domains: ['books.toscrape.com', 'ajax.googleapis.com'],
        unique_by: 'product_url',
      },
    },
  });
  assert.equal(lookup.structuredContent.status, 'no_match');
  assert.deepEqual(lookup.structuredContent.review_commands, [
    'browser-to-mcp templates enable books --dry-run',
  ]);
  assert.equal(existsSync(join(dir, '.browser-to-mcp-library')), false);
});
