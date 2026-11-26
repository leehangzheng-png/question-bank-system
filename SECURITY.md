# Security Policy

## Supported versions

This is a self-hosted project. Security fixes are applied to the current `main` branch.

## Reporting a vulnerability

Please do **not** open a public issue containing credentials, database dumps, student data or a working exploit. Contact the maintainer privately through the repository's security advisory feature, or use the contact method published in the repository profile.

Include:

- affected version / commit;
- reproduction steps;
- impact;
- whether any secret or real data was exposed.

## Deployment baseline

- Never ship a default administrator password.
- Set a fixed, random `SECRET_KEY` in production.
- Keep `APP_ENV=production`, `DEBUG=false`.
- Do not expose the development server directly to the internet.
- Keep `.env`, `backend/data/`, `backend/uploads/` and `backend/backups/` out of Git.
- Rotate the administrator password after moving an installation or sharing a machine.
