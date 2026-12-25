import { randomUUID } from 'node:crypto';
import {
  mkdirSync,
  readdirSync,
  renameSync,
  rmdirSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

export function running(pid: number): boolean {
  if (!Number.isSafeInteger(pid) || pid <= 0) return true;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== 'ESRCH';
  }
}

// A contender can only unlink the exact token it observed. A new owner's
// non-empty directory cannot be removed by a late stale-lock recovery.
function release(lock: string, token: string): void {
  try {
    unlinkSync(join(lock, token));
    rmdirSync(lock);
  } catch (error) {
    if (!['ENOENT', 'ENOTEMPTY'].includes((error as NodeJS.ErrnoException).code ?? '')) {
      throw error;
    }
  }
}

function recover(lock: string): void {
  try {
    const tokens = readdirSync(lock);
    const token = tokens[0];
    if (!token || tokens.length !== 1 || !/^\d+-[a-f0-9-]{36}$/.test(token)) return;
    if (!running(Number(token.split('-')[0]))) release(lock, token);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
  }
}

// Codex starts the jobs and library servers concurrently. Serialize setup,
// state changes and lease acquisition, never the server sessions themselves.
export async function withSetupLock<T>(root: string, work: () => Promise<T>): Promise<T> {
  const lock = join(root, '.setup');
  const token = process.pid + '-' + randomUUID();
  const waiting = join(root, '.' + token);
  mkdirSync(waiting, { mode: 0o700 });
  writeFileSync(join(waiting, token), '');
  const deadline = Date.now() + 300_000;
  try {
    for (;;) {
      try {
        renameSync(waiting, lock);
        break;
      } catch (error) {
        if (!['ENOTEMPTY', 'EEXIST'].includes((error as NodeJS.ErrnoException).code ?? '')) {
          throw error;
        }
        if (Date.now() >= deadline) throw new Error('Another runtime setup is still running.');
        recover(lock);
        await delay(100);
      }
    }
  } catch (error) {
    release(waiting, token);
    throw error;
  }
  try {
    return await work();
  } finally {
    release(lock, token);
  }
}
