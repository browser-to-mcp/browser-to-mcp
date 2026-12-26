import { spawn, spawnSync } from 'node:child_process';
import { dirname, resolve } from 'node:path';
import { launcher, readManifest } from '../config/paths.js';
import { lease } from './history.js';

export function engineEnvironment(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    PYTHONSAFEPATH: '1',
    PYTHONDONTWRITEBYTECODE: '1',
  };
  delete env.PYTHONPATH;
  delete env.PYTHONHOME;
  delete env.VIRTUAL_ENV;

  // A client may launch the same engine from a different working directory.
  const browsers = env.PLAYWRIGHT_BROWSERS_PATH;
  if (browsers && browsers !== '0') {
    env.PLAYWRIGHT_BROWSERS_PATH = resolve(browsers);
  }
  return env;
}

interface SetupOptions {
  cwd?: string;
  env?: NodeJS.ProcessEnv;
  stdio?: 'ignore';
}

export function runSetup(command: string, args: string[], options: SetupOptions = {}): void {
  // Preserve stdin and stdout for MCP, even on the first launch.
  const result = spawnSync(command, args, { stdio: ['ignore', 2, 2], ...options });

  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(`${command} failed (${result.signal ?? result.status}).`);
  }
}

export function launcherEnvironment(): NodeJS.ProcessEnv {
  const env = engineEnvironment();
  // Absolute argv works in clients with a minimal PATH. The npm package path
  // stays the same across upgrades in the same prefix.
  env.BROWSER_TO_MCP_LAUNCHER = JSON.stringify([process.execPath, launcher]);
  env.BROWSER_TO_MCP_CLI_VERSION = readManifest().version;
  return env;
}

export function runEngine(executable: string, args: string[]): void {
  const env = launcherEnvironment();
  const child = spawn(executable, args, { stdio: 'inherit', env });
  const release = child.pid ? lease(dirname(dirname(executable)), child.pid) : undefined;
  const signals: NodeJS.Signals[] = ['SIGINT', 'SIGTERM', 'SIGHUP'];
  const forward = (signal: NodeJS.Signals) => child.kill(signal);

  for (const signal of signals) {
    process.on(signal, forward);
  }

  child.once('error', (error) => {
    console.error(error.message);
    process.exitCode = 1;
  });

  child.once('close', (code, signal) => {
    release?.();
    for (const name of signals) {
      process.off(name, forward);
    }

    if (signal) {
      process.kill(process.pid, signal);
    } else {
      process.exitCode = code ?? 1;
    }
  });
}
