import { spawn, spawnSync } from 'node:child_process';
import { resolve } from 'node:path';

export function engineEnvironment(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, PYTHONSAFEPATH: '1' };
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
}

export function runSetup(command: string, args: string[], options: SetupOptions = {}): void {
  // Preserve stdin and stdout for MCP, even on the first launch.
  const result = spawnSync(command, args, { ...options, stdio: ['ignore', 2, 2] });

  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(`${command} failed (${result.signal ?? result.status}).`);
  }
}

export function runEngine(executable: string, args: string[]): void {
  const child = spawn(executable, args, { stdio: 'inherit', env: engineEnvironment() });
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
