import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, rmSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { engineDirectory, type RuntimePaths } from '../config/paths.js';
import { engineEnvironment } from './process.js';

export type BrowserMode = 'browser' | 'full-browser' | 'repair';

function checkBrowser(python: string, env: NodeJS.ProcessEnv, full: boolean): boolean {
  const args = ['-IB', join(engineDirectory, 'check_chromium_sandbox.py')];
  if (full) args.push('--full');

  const result = spawnSync(python, args, { env, encoding: 'utf8' });
  if (result.error) throw result.error;
  if (result.status === 0) return true;
  // The sandbox probe reserves exit 3 for a missing Playwright executable.
  if (result.status === 3) return false;

  const diagnostic = result.stderr.split('\n').find((line) => /^chromium_\w+ — /.test(line));
  throw new Error(diagnostic ?? "Chromium check failed. Run 'browser-to-mcp doctor'.");
}

function downloadBrowser(python: string, env: NodeJS.ProcessEnv, full: boolean): void {
  console.error(full ? 'Installing desktop Chromium…' : 'Installing Chromium headless shell…');
  const args = ['-IB', '-m', 'browser_to_mcp.chromium_install'];
  if (full) args.push('--full');
  const result = spawnSync(python, args, { env, encoding: 'utf8' });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    const diagnostic = result.stderr.split('\n').find((line) => /^chromium_\w+ — /.test(line));
    throw new Error(diagnostic ?? 'Chromium installation failed.');
  }
}

export function ensureChromium(paths: RuntimePaths, mode: BrowserMode): void {
  const env = engineEnvironment();
  const location = env.PLAYWRIGHT_BROWSERS_PATH || `default:${env.XDG_CACHE_HOME || homedir()}`;
  const key = createHash('sha256').update(location).digest('hex');
  const full = mode === 'full-browser';
  const stamp = join(paths.environment, '.browser-' + key);
  const ready = full ? stamp + '-full' : stamp;

  if (mode === 'repair') {
    rmSync(stamp, { force: true });
    rmSync(stamp + '-full', { force: true });
  } else if (existsSync(ready)) {
    return;
  }

  console.error('Checking sandboxed Chromium…');
  if (!checkBrowser(paths.python, env, full)) {
    downloadBrowser(paths.python, env, full);
    if (!checkBrowser(paths.python, env, full)) {
      throw new Error(
        'chromium_missing — Playwright finished but the required Chromium build is missing. Check PLAYWRIGHT_BROWSERS_PATH.',
      );
    }
  }
  writeFileSync(ready, '', { mode: 0o600 });
}
