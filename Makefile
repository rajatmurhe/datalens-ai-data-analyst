VENV ?= .venv
PY := $(VENV)/bin/python

.PHONY: setup dev api web test lint eval samples docker

setup:            ## create venv + install backend and frontend deps
	python3 -m venv $(VENV) && $(PY) -m pip install -r backend/requirements-dev.txt
	cd frontend && npm ci

api:              ## run the API on :8000 (auto-reload)
	cd backend && ../$(PY) -m uvicorn app.main:app --reload --port 8000

web:              ## run the Vite dev server on :5173 (proxies /api to :8000)
	cd frontend && npm run dev

test:             ## backend unit + integration tests
	cd backend && ../$(PY) -m pytest

lint:
	cd backend && ../$(PY) -m ruff check app tests evals ../scripts
	cd frontend && npx tsc -p tsconfig.json --noEmit

eval:             ## offline eval; `make eval ARGS=--llm` for the Claude agent
	cd backend && ../$(PY) -m evals.run_eval $(ARGS)

samples:          ## regenerate the sample datasets (deterministic)
	$(PY) scripts/generate_samples.py

docker:           ## build and run with Docker Compose on :8000
	docker compose up --build
