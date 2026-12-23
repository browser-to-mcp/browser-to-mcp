import { createHash } from 'node:crypto';
import { existsSync, mkdtempSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { runSetup } from './process.js';

// SHA-256 from the official release at https://github.com/astral-sh/uv/releases/tag/0.14.0
const version = '0.14.0';

interface Archive {
  target: string;
  sha256: string;
}

const archives: Record<string, Archive> = {
  'darwin-arm64': {
    target: 'aarch64-apple-darwin',
    sha256: '9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1',
  },
  'darwin-x64': {
    target: 'x86_64-apple-darwin',
    sha256: '07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45',
  },
  'linux-arm64': {
    target: 'aarch64-unknown-linux-gnu',
    sha256: '8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef',
  },
  'linux-x64': {
    target: 'x86_64-unknown-linux-gnu',
    sha256: '5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9',
  },
};

async function download(archive: Archive): Promise<Buffer> {
  const url = `https://github.com/astral-sh/uv/releases/download/${version}/uv-${archive.target}.tar.gz`;
  let data: Buffer;
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(120_000) });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    data = Buffer.from(await response.arrayBuffer());
  } catch (cause) {
    throw new Error(
      'Could not download uv. Check GitHub access or set BROWSER_TO_MCP_UV to a trusted uv executable.',
      { cause },
    );
  }

  if (createHash('sha256').update(data).digest('hex') !== archive.sha256) {
    throw new Error('uv checksum mismatch. Refusing to extract this download.');
  }
  return data;
}

export async function resolveUv(home: string): Promise<string> {
  if (process.env.BROWSER_TO_MCP_UV) {
    return process.env.BROWSER_TO_MCP_UV;
  }

  const archive = archives[`${process.platform}-${process.arch}`];
  if (!archive) {
    throw new Error('Use macOS or Linux (glibc) on arm64 or x64.');
  }

  const binary = join(home, `uv-${version}-${archive.target}`);
  if (existsSync(binary)) {
    return binary;
  }

  console.error(`Downloading uv ${version} from Astral…`);
  const data = await download(archive);
  const temporary = mkdtempSync(join(home, 'download-'));
  try {
    const path = join(temporary, 'uv.tar.gz');
    const member = `uv-${archive.target}/uv`;
    writeFileSync(path, data);
    runSetup('tar', ['-xzf', path, '-C', temporary, member]);
    renameSync(join(temporary, member), binary);
  } finally {
    rmSync(temporary, { recursive: true, force: true });
  }
  return binary;
}
