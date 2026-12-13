# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security problems.

Report it privately through GitHub: on this repository, go to **Security** and click **Report a vulnerability**. We will reply there.

This covers the `voicehook-agent` CLI, the plugin bundles in `plugins/`, and the hosted MCP endpoint `https://voicehook.ai/mcp` they connect to.

## What the plugins do

The `voicehook-join` plugin contains one skill and one remote MCP server entry (`https://voicehook.ai/mcp`, HTTP). It runs no local commands, needs no API keys and stores no credentials. Access to a call is granted by the invite link the user shares.
