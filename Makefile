.PHONY: install dev dev-backend dev-frontend test lint build-frontend

install:
	cd backend && uv sync --all-extras
	cd frontend && npm install

dev:
	bash scripts/dev.sh

dev-backend:
	cd backend && uv run uvicorn aulab.api.app:app --reload --host 0.0.0.0 --port 8000

dev-frontend:
	cd frontend && npm run dev

test:
	cd backend && uv run pytest

lint:
	cd backend && uv run ruff check .

build-frontend:
	cd frontend && npm run typecheck && npm run build
