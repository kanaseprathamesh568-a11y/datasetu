# Contributing to DataSetu

Thank you for your interest in contributing to DataSetu! We are an open-source project that cleans Indian government tables and checks their districts.

## Getting Started

1. Fork and clone the repository:
   ```bash
   git clone https://github.com/kanaseprathamesh568-a11y/datasetu.git
   cd datasetu
   ```
2. Create and activate a Python virtual environment:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```
3. Install development dependencies:
   ```bash
   pip install -e ".[dev]"
   ```

## Development Workflow

- Run tests:
  ```bash
  pytest -v
  ```
- Run code quality linter:
  ```bash
  ruff check .
  ```
- Try it on the made-up example:
  ```bash
  datasetu inspect datasetu/data/samples/messy_example.csv
  ```

## Two rules for changes

- **Never guess.** If two districts could fit, the row goes to review. Add a test to `tests/test_tricky_lgd_cases.py`.
- **Never show made-up figures as real.** Invented rows belong in `tests/fixtures/made_up` or in a sample that says so.

To add an older district name, edit `scripts/aliases.json` with a source in your pull request, then run `scripts/build_lgd.py`.

## Commit Guidelines

We follow Conventional Commits:
- `feat:` New capability or algorithm improvement
- `fix:` Bug fix in parser or query engine
- `test:` Additional test cases
- `docs:` Documentation improvements
- `chore:` Maintenance, dependency bumps

## Code of Conduct

All contributors are expected to uphold the [MLH Code of Conduct](CODE_OF_CONDUCT.md). Please be welcoming, respectful, and collaborative.
