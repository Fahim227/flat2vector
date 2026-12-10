# Flat to Vector

- Layout is feature-first (docs/design.md, "Project structure"): `app/shared/` is the shared kernel; each feature is `app/features/<feature>/` with `api.py`, `schemas.py`, `domain.py`, `ports.py`, `service.py`/`runner.py`, `tasks.py` and `adapters/`; Celery lives in `app/workers/`; `app/container.py` is the composition root.
- Boundaries: features never import each other (only the `jobs` core); `app/shared` imports no feature; `domain.py` and `ports.py` import no framework or SDK (FastAPI, SQLAlchemy, Celery, boto3, Gemini); only `app/container.py` imports adapters and wires them. No business logic in routers or Celery tasks.
- Use `uv` at the repo root for everything Python. No pip. The old pip environment is `.venv-legacy/`; don't use it.
- Run `make check` (ruff + lint-imports, mypy strict, pytest without Docker tests) before finishing; it must be green. Run `make test-integration` (needs Docker) when changing adapters, migrations or workers.
- Never commit secrets or `.env`. Stage files explicitly; never `git add -A`.
- Specs: `docs/build-guide.md` (what to build, slice by slice) and `docs/design.md` (architecture). One slice = one branch `slice/bN-name`; commit, merge to `master`, tag `bN`.
- `docs/api.md` is the reference for the API as built. Any slice that adds or changes an endpoint, field, error code or limit updates it (endpoint table, section, changelog, "Last updated") in the same commit, with request/response examples taken from a real run.
- Legacy root files (`sketch2vector*.py`, images, `requirements.txt`, `.venv-legacy/`) stay untouched until slice B2 moves the vectoriser into `packages/sketch2vector`.
