#!/usr/bin/env node
import { run } from './cli.js';

try {
  await run(process.argv.slice(2));
} catch (error) {
  const message = error instanceof Error ? error.message : String(error);
  console.error(`browser-to-mcp: ${message}`);
  process.exitCode = 1;
}
