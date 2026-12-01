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

## Automated scanning

- Dependabot alerts are enabled; reviewed and accepted advisories are listed above.
- Secret scanning and push protection are enabled on this repository. If a push is blocked, please remove the credential instead of bypassing the protection; report the exposure privately if it was ever committed.
- `.github/workflows/ci.yml` contains two obviously fake credentials (`ci-only-…`). They are only passed to an ephemeral container during the smoke test and are not production credentials. If push protection flags them on a workflow edit, allow that exact string for this repository.

## Deployment baseline

- Never ship a default administrator password.
- Set a fixed, random `SECRET_KEY` in production.
- Keep `APP_ENV=production`, `DEBUG=false`.
- Do not expose the development server directly to the internet.
- Keep `.env`, `backend/data/`, `backend/uploads/` and `backend/backups/` out of Git.
- Rotate the administrator password after moving an installation or sharing a machine.

## Dependency alerts: reviewed and accepted

Dependabot reports once per manifest, so a single advisory appears once for every file that
pins the package (`runtime.in`, `dev.in`, `requirements.txt`, `requirements-dev.txt` and the
optional `math-ocr.in` / `requirements-math-ocr.txt`). The groups below were reviewed and
dismissed deliberately — not suppressed. Re-check them before a release:

```bash
pip-audit -r backend/requirements.txt --no-deps         # what ships in the image
pip-audit -r backend/requirements-dev.txt --no-deps     # test tooling
npm audit --omit=dev && npm audit                      # frontend: production, then all
```

| Group | Alerts | Why it is accepted |
|---|---|---|
| `python-jose` 3.5.0 — algorithm confusion guard bypassed by DER-encoded public keys (PYSEC-2026-4298) | 4 | Tokens are HS256 only: signed and verified with this deployment's own symmetric `SECRET_KEY`, and no externally supplied asymmetric key ever reaches `jwt.decode`. Upstream has no fixed version (checked 3.5.0). |
| `ecdsa` 0.19.2 — Minerva timing attack on P-256 (PYSEC-2026-1325) | 2 | Transitive dependency of `python-jose`. The application never uses ECDSA keys or its signing API. Upstream treats the side channel as out of scope, so no fixed release exists. |
| `transformers` 4.57.6 — model-loading code paths in the optional math OCR extra | 10 | Present only in `requirements/math-ocr.in`, a local-only optional extra that neither the Docker image nor CI installs. The OCR models the app uses are local ONNX files; nothing is downloaded from a model hub at runtime. A transformers 5.x upgrade cannot be verified by this repository's CI. |
| `vite` / `launch-editor` / `esbuild` / `minimatch` / `vue-tsc` — development server and type checker | 10 | Development-only tooling. These paths run on a developer machine (`npm run dev`, `npm run typecheck`) and never ship: `frontend/dist/` contains none of them, and production serves prebuilt static files from the backend. |

If any assumption above stops holding — a future change starts accepting asymmetric keys,
loads a model from a remote hub, or ships the development tooling — the matching alerts must
be re-opened and fixed instead of dismissed again.
