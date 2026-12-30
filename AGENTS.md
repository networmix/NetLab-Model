# NetLab-Model

The package implements the NetLab modelling language and must install without
any engine. It prepares requests for callers to solve and checks the answers
they return. Keep solver code and dependencies outside Model. Python 3.11 is
the minimum supported version.

Use this worktree's own `.venv`. Install the package and its development tools
with `.venv/bin/python -m pip install -e '.[dev]'` when an index is available.
Run `make check-ci` before handing off a change. It checks Ruff formatting and
lint, Pyright, pytest with per-test timeouts, and local pre-commit hooks. To
install the hooks in an ordinary development clone, use
`.venv/bin/pre-commit install`.

The [language reference](docs/language.md) describes the model fields, and
[Results and outcomes](docs/results.md) describes requests and answers.
Planned and deferred work is listed in [the roadmap](docs/roadmap.md).
