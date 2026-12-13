VENV := .venv/bin

.PHONY: check-ci
check-ci:
	$(VENV)/ruff format --check .
	$(VENV)/ruff check .
	$(VENV)/pyright
	$(VENV)/python -m pytest
	PRE_COMMIT_HOME="$${PRE_COMMIT_HOME:-$(CURDIR)/.venv/pre-commit}" $(VENV)/pre-commit run --files $$(git ls-files --cached --others --exclude-standard)
