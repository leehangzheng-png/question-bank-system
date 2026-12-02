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
- **Push protection verified 2026-12-02.** Pushing a commit that contained a *revoked* fine-grained personal access token was rejected with `remote: error: GH013 … Push cannot contain secrets`; GitHub located it as *GitHub Personal Access Token* at `pp-probe.txt:1` and the commit never reached the remote. Re-verify by pushing a revoked token to a throwaway branch: expect `GH013` and `! [remote rejected]`, then delete the branch. Notes for whoever repeats this: (a) the token must be a **real, then revoked** token — synthetic strings of the right shape are not detected at all (six shapes were tried, none raised an alert); (b) never open the `unblock-secret` URL the rejection prints — that is the bypass.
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

## Code scanning: reviewed

CodeQL default setup scans Python, JavaScript/TypeScript and Actions on every push and pull
request. Its findings are **reported but not a required check**: requiring them while the
backlog is non-empty would block every pull request. Re-check before a release:

```bash
gh api "repos/{owner}/{repo}/code-scanning/alerts?state=open" --paginate
```

| Alert | Rule | Location | Why it is not exploitable here | Re-open if |
|---|---|---|---|---|
| #1 | `py/polynomial-redos` | `services/answer_format.py` — `^([A-Ha-h])\s*[.、)）]\s*(.*)$` | Anchored, no nested quantifier, and applied to a single answer token after the answer has already been split | answer normalisation starts running on whole documents |
| #2 | `py/polynomial-redos` | `services/question_blocks.py` — `不是.*题` | The caller passes one line and `.` does not cross a newline, so the scan is bounded by the line | the signal check starts running on multi-line text |
| #5 | `py/polynomial-redos` | `services/smart_parse_service.py` — `(\d+)°` rewrite | One linear substitution over a single text field | the rewrite starts parsing nested or user-supplied brackets first |
| #6 #7 | `py/path-injection` | `services/asset_paths.py` — symlink check and `resolve()` around the root check | `validate_asset_path` rejects NUL, backslashes, absolute paths, drive letters, `..`, non-canonical forms and anything outside `q/` before a filesystem call; the code then checks every path component for symlinks and requires the resolved path to be `is_relative_to(upload_root)`. The residual risk is a TOCTOU window, which needs a second local user able to write into `backend/uploads/` | uploads become writable by other local users, or the service is exposed beyond `127.0.0.1` |
| #8 | `py/path-injection` | `api/imports.py` — `Path(body.corpus_root)` | Admin-only endpoint (`get_admin_user`); reading a server directory the administrator names is what the batch importer is for | the endpoint becomes reachable without administrator rights |
| #9 | `py/weak-sensitive-data-hashing` | `services/embedding_service.py` — sha256 over the embedding API key | The digest is a cache namespace, not stored credential material: the key itself is never persisted, the digest only separates entries in the local embedding cache (`<database>.embeddings.sqlite3`, a separate file that no backup package includes), and a high-entropy API key is not brute-forceable | the digest is written into a backup, an export or a repository, or a user-chosen password is hashed this way |

Alerts #3 and #4 (`py/polynomial-redos` in `services/solution_sections.py`) were **fixed**
rather than dismissed: the literal scan no longer rescans the tail for every unpaired opener,
so 100k unpaired quoting marks take 22ms instead of 2.7s ([#2](https://github.com/leehangzheng-png/question-bank-system/pull/2)). The trade-off is documented in that change: ordinary text costs about 6x, roughly 4ms per 100KB document.

If any assumption above stops holding, re-open the matching alert and fix it instead of
dismissing it again.