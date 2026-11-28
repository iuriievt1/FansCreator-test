OUTAGE ?= timeout

.PHONY: up down logs test test-backend test-frontend lint samples workload crash-demo real-files-demo

up:
	docker compose up --build -d --wait

down:
	docker compose down

logs:
	docker compose logs -f api worker model-service

test: test-backend test-frontend

test-backend:
	docker compose --profile test run --rm --build tests

test-frontend:
	cd frontend && npm ci && npm test

lint:
	cd backend && uv run ruff check app tests scripts migrations && uv run ruff format --check app tests scripts migrations
	cd mock-provider && uv run ruff check app && uv run ruff format --check app
	cd model-service && uv run ruff check app && uv run ruff format --check app
	cd frontend && npm run format:check && npm run typecheck

samples:
	docker compose run --rm --no-deps -v ./samples:/samples:ro api python scripts/run-samples.py --samples /samples

workload:
	docker compose run --rm --no-deps api python scripts/workload.py --outage-mode $(OUTAGE)

crash-demo:
	infra/scripts/demo.sh crash

real-files-demo:
	infra/scripts/demo.sh real-files
