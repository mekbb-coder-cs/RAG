.PHONY: venv install-offline download-wheels test lint format run

PYTHON := python
VENV := .venv

venv:
	$(PYTHON) -m venv $(VENV)

download-wheels:
	mkdir -p wheels
	pip download -r requirements.txt -d ./wheels --python-version 3.11 --only-binary=:all: || pip download -r requirements.txt -d ./wheels

install-offline:
	pip install --no-index --find-links=./wheels -r requirements.txt

test:
	pytest -v

lint:
	ruff check app tests

format:
	black app tests
	ruff check --fix app tests

run:
	uvicorn app.main:app --host 0.0.0.0 --port 8000
