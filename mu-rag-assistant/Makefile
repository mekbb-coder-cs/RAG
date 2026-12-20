.PHONY: venv install-offline download-wheels test coverage eval eval-mock generate-eval-candidates lint format run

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

coverage:
	pytest -v --cov=app --cov-report=term-missing --cov-report=html:reports/coverage_html --cov-report=json:reports/coverage.json

eval:
	$(PYTHON) -m eval.run_evaluation --mode live --dataset eval/rag_eval_dataset.json --out-md reports/eval_results.md --out-json reports/eval_results.json

eval-mock:
	$(PYTHON) -m eval.run_evaluation --mode mock --dataset eval/rag_eval_dataset.json --out-md reports/eval_results.md --out-json reports/eval_results.json

generate-eval-candidates:
	$(PYTHON) -m eval.generate_candidates --limit 50 --out eval/candidates_generated.json

lint:
	ruff check app tests

format:
	black app tests
	ruff check --fix app tests

run:
	uvicorn app.main:app --host 0.0.0.0 --port 8000
