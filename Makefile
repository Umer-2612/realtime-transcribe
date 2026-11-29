.PHONY: install lock run example demo dev test lint clean

DEMO_PORT ?= 3000

install:
	python3.12 -m venv .venv
	.venv/bin/pip install -r requirements.txt -r requirements-dev.txt

# Re-pin after editing requirements.in or requirements-dev.in (needs uv).
lock:
	uv pip compile requirements.in --universal --python-version 3.12 -o requirements.txt
	uv pip compile requirements-dev.in --universal --python-version 3.12 -o requirements-dev.txt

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

clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
