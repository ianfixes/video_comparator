#!/bin/sh
poetry run isort . \
  && poetry run black . \
  && poetry run mypy . \
  && RUN_GUI_INTEGRATION=1 poetry run pytest -v tests
