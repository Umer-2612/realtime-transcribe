.PHONY: install lock run example demo dev test lint eval eval-data clean

DEMO_PORT ?= 3000

install:
	python3.12 -m venv .venv
	.venv/bin/pip install -r requirements.txt -r requirements-dev.txt

# Re-pin after editing requirements.in or requirements-dev.in (needs uv).
lock:
	uv pip compile requirements.in --universal --python-version 3.12 -o requirements.txt
	uv pip compile requirements-dev.in --universal --python-version 3.12 -o requirements-dev.txt
	uv pip compile requirements-eval.in --universal --python-version 3.12 -o requirements-eval.txt

run:
	.venv/bin/python main.py

example:
	.venv/bin/python -m http.server $(DEMO_PORT) -d examples/browser

demo:
	@echo "Demo UI: http://localhost:$(DEMO_PORT)/?demo  (scripted text, no model or microphone needed)"
	python3 -m http.server $(DEMO_PORT) -d examples/browser

dev:
	@trap 'kill 0' EXIT INT TERM; \
	.venv/bin/python main.py & \
	.venv/bin/python -m http.server $(DEMO_PORT) -d examples/browser & \
	wait

test:
	.venv/bin/python -m pytest -q

lint:
	.venv/bin/ruff check .

EVAL_DATA := evals/data
EVAL_N ?= 200
EVAL_TURN_N ?= 100

# LibriSpeech test-clean (346 MB) from openslr.org, checked against its published MD5.
eval-data:
	mkdir -p $(EVAL_DATA)
	test -f $(EVAL_DATA)/test-clean.tar.gz || curl -fL -o $(EVAL_DATA)/test-clean.tar.gz https://www.openslr.org/resources/12/test-clean.tar.gz
	.venv/bin/python -c "import hashlib,sys; h=hashlib.md5(open('$(EVAL_DATA)/test-clean.tar.gz','rb').read()).hexdigest(); sys.exit(0 if h=='32fa31d27d2e1cad72775fee3f4849a9' else 'md5 mismatch: '+h)"
	test -d $(EVAL_DATA)/LibriSpeech/test-clean || tar -xzf $(EVAL_DATA)/test-clean.tar.gz -C $(EVAL_DATA)

# Needs the eval extras: .venv/bin/pip install -r requirements-eval.txt
eval: eval-data
	.venv/bin/python -m evals.run --data $(EVAL_DATA)/LibriSpeech/test-clean --n $(EVAL_N) --turn-n $(EVAL_TURN_N)

clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
