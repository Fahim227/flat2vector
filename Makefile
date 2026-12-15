CAIRO_ENV := DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib:$$DYLD_FALLBACK_LIBRARY_PATH
.PHONY: fmt lint type test test-integration test-golden check up down migrate openapi openapi-check load-test check-infra deploy rollback smoke backup
fmt:     ; uv run ruff format . && uv run ruff check --fix .
lint:    ; uv run ruff check . && uv run lint-imports
type:    ; uv run mypy app
test:    ; $(CAIRO_ENV) uv run pytest -m "not integration and not live and not golden" --cov=app --cov-report=term-missing
test-integration: ; $(CAIRO_ENV) uv run pytest -m integration
# cairosvg needs libcairo: brew install cairo (macOS; the fallback path covers Homebrew), libcairo2 (Debian)
# poppler: brew install poppler / apt poppler-utils
test-golden: ; $(CAIRO_ENV) uv run pytest -m golden
check:   lint type test
up:      ; docker compose up --build
down:    ; docker compose down
migrate: ; uv run alembic upgrade head

# docs/openapi.json is the input for the web app's TypeScript client; a test fails when it is stale.
openapi:       ; uv run python scripts/export_openapi.py
openapi-check: ; uv run python scripts/export_openapi.py --check

# Production (docker-compose.prod.yml). See docs/runbook.md.
#   make deploy TAG=2026-12-14     make rollback TAG=2026-12-13     make smoke URL=https://api.example.com
deploy:   ; @test -n "$(TAG)" || { echo "usage: make deploy TAG=<image tag>"; exit 2; }; TAG=$(TAG) scripts/deploy.sh deploy
rollback: ; @test -n "$(TAG)" || { echo "usage: make rollback TAG=<previous image tag>"; exit 2; }; TAG=$(TAG) scripts/deploy.sh rollback
smoke:    ; @test -n "$(URL)" || { echo "usage: make smoke URL=<base url> [SMOKE_FLAGS=--insecure]"; exit 2; }; python3 scripts/smoke_test.py $(URL) $(SMOKE_FLAGS)
backup:   ; @test -n "$(TAG)" || { echo "usage: make backup TAG=<running image tag>"; exit 2; }; TAG=$(TAG) scripts/backup_postgres.sh

# Load test against a running stack: make load-test HOST=http://localhost:8002 USERS=10 RUN=2m
HOST ?= http://localhost:8002
USERS ?= 10
RUN ?= 2m
load-test: ; uv run locust -f tests/load/locustfile.py --headless --host $(HOST) -u $(USERS) -r 2 -t $(RUN) --stop-timeout 60 --only-summary

# Alert rules and proxy config checked with the pinned Prometheus and Caddy images (needs Docker).
PROM_IMAGE := prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c
CADDY_IMAGE := caddy:2.11-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
check-infra:
	docker run --rm -v $(CURDIR)/docker/prometheus:/etc/prometheus --entrypoint promtool $(PROM_IMAGE) check config /etc/prometheus/prometheus.yml
	docker run --rm -v $(CURDIR)/docker/prometheus:/etc/prometheus --entrypoint promtool $(PROM_IMAGE) test rules /etc/prometheus/alerts_test.yml
	docker run --rm -e SITE_ADDRESS=localhost -v $(CURDIR)/docker/Caddyfile:/etc/caddy/Caddyfile:ro $(CADDY_IMAGE) caddy validate --config /etc/caddy/Caddyfile
