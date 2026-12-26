// A workspace checkout may not have built dist yet. Local installs and npx
// must never inspect a Codex profile.
if (
  process.env.npm_config_global === 'true' &&
  ['install', 'update'].includes(process.env.npm_command)
) {
  await import('../dist/postinstall.js');
}
