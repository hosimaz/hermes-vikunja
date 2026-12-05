# Security policy

This plugin holds a credential for your Vikunja and lets an AI agent change
tasks on a board people rely on, so security reports are taken seriously.

## Reporting a vulnerability

Please report privately through GitHub's
[security advisory form](../../security/advisories/new) for this repository
rather than in a public issue. Include what an attacker can do, the steps that
reproduce it, and the Hermes and Vikunja versions.

You should get an acknowledgement within a week. Fixes are released as a patch
version with a CHANGELOG entry that credits the reporter, unless you prefer not
to be named.

## Scope

In scope: anything that lets one Hermes profile use another profile's Vikunja
account; that exposes the API token, password or session (tool results, command
lines, the agent's shell environment, errors, logs, redirects); that bypasses the
project allowlists, the read-only mode or the version check; that deletes
anything; or that makes the plugin call a host other than the configured server.

Out of scope: what the agent's Vikunja user may do through Vikunja itself (share
only what it needs); an agent with shell access reading its own profile's files,
including the saved password session; and people who can talk to the agent
asking it to use the access it was given.
