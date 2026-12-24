import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, rmSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { engineDirectory, type RuntimePaths } from '../config/paths.js';
import { engineEnvironment } from './process.js';

export type BrowserMode = 'browser' | 'full-browser' | 'repair';

function checkBrowser(python: string, env: NodeJS.ProcessEnv, full: boolean): boolean {
  const args = ['-I', join(engineDirectory, 'check_chromium_sandbox.py')];
  if (full) args.push('--full');

  const result = spawnSync(python, args, { env, encoding: 'utf8' });
  if (result.error) throw result.error;
  if (result.status === 0) return true;
  // The sandbox probe reserves exit 3 for a missing Playwright executable.
  if (result.status === 3) return false;

  const diagnostic = result.stderr.split('\n').find((line) => /^chromium_\w+ — /.test(line));
  throw new Error(diagnostic ?? "Chromium check failed. Run 'browser-to-mcp doctor'.");
}

function downloadDiagnostic(output: string, status?: string): string {
  // Playwright can fetch FFmpeg after Chromium. Only copy known names and numbers.
  const builds = output.matchAll(
    /\(playwright (chromium(?:-headless-shell)?|ffmpeg) (v\d{1,8})\)/g,
  );
  const build = [...builds].at(-1);
  const target = build ? `${build[1]} ${build[2]}` : 'Playwright browser files';
  const reason = status === '403' ? 'HTTP 403 access denied' : `HTTP ${status}`;
  const failure = status ? `Download failed (${reason})` : 'Download failed';
  return [
    `chromium_download — ${target}. ${failure}.`,
    'Check CDN access, HTTPS_PROXY or an approved PLAYWRIGHT_DOWNLOAD_HOST mirror.',
    'To reuse a compatible cache, set PLAYWRIGHT_BROWSERS_PATH to its root.',
    build?.[1] === 'chromium'
      ? 'Retry the command to install desktop Chromium.'
      : "Retry 'browser-to-mcp init', then run 'browser-to-mcp doctor'.",
  ].join(' ');
}

export function installDiagnostic(output: string): string {
  // Never forward raw output. Either stream can contain signed URLs or response bodies.
  const status = output.match(/server returned code (\d{3})\b/i)?.[1];
  if (status) return downloadDiagnostic(output, status);

  if (/ENOSPC/i.test(output)) {
    return 'chromium_install — No space left for Chromium. Free disk space and retry setup.';
  }
  if (/EACCES|EPERM|EROFS/i.test(output)) {
    return 'chromium_install — Playwright cannot write to its cache. Set PLAYWRIGHT_BROWSERS_PATH to a writable directory.';
  }
  if (/Download failed|Failed to download/i.test(output)) return downloadDiagnostic(output);
  return 'chromium_install — Playwright could not install Chromium. Check cache permissions, disk space and system dependencies.';
}

function downloadBrowser(python: string, env: NodeJS.ProcessEnv, full: boolean): void {
  console.error(full ? 'Installing desktop Chromium…' : 'Installing Chromium headless shell…');
  const variant = full ? '--no-shell' : '--only-shell';
  const result = spawnSync(
    python,
    ['-I', '-m', 'playwright', 'install', '--no-progress', variant, 'chromium'],
    { env, encoding: 'utf8' },
  );
  if (result.error && !('code' in result.error && result.error.code === 'ENOBUFS')) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(installDiagnostic(result.stdout + '\n' + result.stderr));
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
