.PHONY: run fast test dashboards clean

run:
	python run_simulation.py

fast:
	python run_simulation.py --fast

test:
	python -m unittest discover -s tests -v

dashboards:
	python -c "import json; from dashboards.generate_dashboards import render_all; \
b=json.load(open('docs/results/baseline.json')); i=json.load(open('docs/results/improved.json')); \
render_all(b, i, 'dashboards/screenshots')"

clean:
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
