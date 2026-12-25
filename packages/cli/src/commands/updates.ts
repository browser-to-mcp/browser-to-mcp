// Only the release formats published by this project are eligible for notices.
function parts(version: string): number[] | undefined {
  const match = /^(\d+)\.(\d+)\.(\d+)(?:-alpha\.(\d+))?$/.exec(version);
  if (!match) return;
  const numbers = match.slice(1, 4).map(Number);
  numbers.push(match[4] === undefined ? Number.MAX_SAFE_INTEGER : Number(match[4]));
  return numbers.every(Number.isSafeInteger) ? numbers : undefined;
}

function newer(latest: string, installed: string): boolean {
  const next = parts(latest);
  const current = parts(installed);
  if (!next || !current) return false;
  for (const [i, value] of next.entries()) {
    const previous = current[i]!;
    if (value !== previous) return value > previous;
  }
  return false;
}

export async function updateNotice(installed: string): Promise<void> {
  if (
    process.env.BROWSER_TO_MCP_UPDATE_CHECK !== '1' ||
    !process.stdout.isTTY ||
    !process.stderr.isTTY ||
    !process.stdin.isTTY ||
    process.env.npm_config_offline ||
    process.env.CI
  )
    return;

  try {
    const response = await fetch(
      'https://registry.npmjs.org/-/package/browser-to-mcp/dist-tags',
      {
        redirect: 'error',
        signal: AbortSignal.timeout(1200),
      },
    );
    if (!response.ok) return;
    const { latest } = (await response.json()) as { latest?: unknown };
    if (typeof latest === 'string' && newer(latest, installed)) {
      console.error(
        `Browser to MCP ${latest} is available. To update a global install, run npm install -g browser-to-mcp@latest.`,
      );
    }
  } catch {
    // Optional help text never changes the result of a command.
  }
}
