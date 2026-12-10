.PHONY: fmt lint type test test-integration test-golden check up down migrate
fmt:     ; uv run ruff format . && uv run ruff check --fix .
lint:    ; uv run ruff check . && uv run lint-imports
type:    ; uv run mypy app
test:    ; uv run pytest -m "not integration and not live and not golden" --cov=app --cov-report=term-missing
test-integration: ; uv run pytest -m integration
# cairosvg needs libcairo: brew install cairo (macOS; the fallback path covers Homebrew), libcairo2 (Debian)
test-golden: ; DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib:$$DYLD_FALLBACK_LIBRARY_PATH uv run pytest -m golden
check:   lint type test
up:      ; docker compose up --build
down:    ; docker compose down
migrate: ; uv run alembic upgrade head
