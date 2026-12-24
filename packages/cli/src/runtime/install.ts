import { existsSync } from 'node:fs';
import {
  engineDirectory,
  ensurePrivateDirectory,
  readManifest,
  runtimeHome,
  runtimePaths,
  type RuntimePaths,
} from '../config/paths.js';
import { type BrowserMode, ensureChromium } from './chromium.js';
import { engineEnvironment, runSetup } from './process.js';
import { resolveUv } from './uv.js';

export type SetupMode = 'engine' | BrowserMode;

async function installEngine(paths: RuntimePaths): Promise<void> {
  const uv = await resolveUv(paths.home);
  const env = { ...engineEnvironment(), UV_PROJECT_ENVIRONMENT: paths.environment };
  const options = { cwd: engineDirectory, env };

  console.error('Setting up Python and locked dependencies…');
  // Resolve only the locked wheels. The engine itself was built at pack time.
  runSetup(
    uv,
    [
      'sync',
      '--frozen',
      '--no-install-project',
      '--no-dev',
      '--no-build',
      '--inexact',
      '--no-config',
      '--python',
      '3.11',
      '--quiet',
    ],
    options,
  );
  runSetup(
    uv,
    [
      'pip',
      'install',
      '--python',
      paths.python,
      '--no-deps',
      '--no-config',
      '--no-index',
      '--quiet',
      paths.wheel,
    ],
    options,
  );
}

export async function ensureRuntime(mode: SetupMode): Promise<string> {
  const paths = runtimePaths(runtimeHome(), readManifest());
  ensurePrivateDirectory(paths.home);

  if (mode === 'repair' || !existsSync(paths.executable) || !existsSync(paths.python)) {
    await installEngine(paths);
  }

  if (mode !== 'engine') {
    ensureChromium(paths, mode);
  }
  return paths.executable;
}
