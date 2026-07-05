# Security Policy

## Supported versions

Only the latest minor release receives security fixes.

| Version | Supported |
|---|---|
| 0.2.x | ✅ |
| < 0.2 | ❌ (pre-release POC) |

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Instead, use
GitHub's private vulnerability reporting on this repository
(*Security → Report a vulnerability*), including:

- affected version / commit,
- reproduction steps or a proof of concept,
- your assessment of impact.

You should get an initial response within a week. Please allow a reasonable
window for a fix and release before public disclosure.

## Scope notes

Pigents' threat model — including what the skill sandbox deliberately does
*not* defend against — is documented in [docs/security.md](docs/security.md).
Reports that fall under the documented non-goals (e.g. "a skill can access
the network") are appreciated but will likely be triaged as by-design;
reports that *break* a documented guarantee (secrets readable from a skill,
auth bypass, plaintext secret at rest) are exactly what we want to hear
about.
