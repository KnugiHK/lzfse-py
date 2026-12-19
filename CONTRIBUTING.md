# Contributing

Thanks for helping improve `lzfse`!

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Running Tests

```bash
# Build the reference C implementation used by optional interoperability tests
./scripts/setup_reference_lzfse.sh

# Smoke test only
pytest -v -m smoke

# Full test suite
pytest -v
```

## Pull Requests

- Keep changes focused and add tests for new behavior or bug fixes.
- Ensure `pytest -v` passes with zero warnings before opening a PR.
- Keep user-facing docs concise and easy to scan.
