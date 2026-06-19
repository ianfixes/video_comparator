#!/bin/sh
poetry run isort . \
  && poetry run black . \
  && poetry run mypy . \
  && RUN_GUI_INTEGRATION=1 timeout -v 300 poetry run pytest -vs tests
