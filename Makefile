.PHONY: dev run clean

PYTHON = $(shell \
	command -v python3.14 || \
	command -v python3.13 || \
	command -v python3 )

ifeq ($(USER),ownblinks)
VIRTUAL_ENV=$(HOME)/venv
else
VIRTUAL_ENV=$(HOME)/tmp/ownblinks/venv
export LOG_DIR=$(HOME)/tmp/ownblinks/logs
export RUN_DIR=$(HOME)/tmp/ownblinks/run
endif

dev:: venv
	$(VIRTUAL_ENV)/bin/fastapi dev main.py

run:: venv
	$(VIRTUAL_ENV)/bin/uvicorn main:app --host 127.0.0.1 --port 8000

static/favicon.ico: ownblinks.svg
	convert -background none $< -define icon:auto-resize=64,48,32,16 $@

static/ownblinks.svg: ownblinks.svg
	cp $< $@

venv: Makefile requirements.txt static/favicon.ico static/ownblinks.svg
	rm -rf $(VIRTUAL_ENV)
	$(PYTHON) -m venv $(VIRTUAL_ENV)
	$(VIRTUAL_ENV)/bin/python -m pip install --upgrade pip
	$(VIRTUAL_ENV)/bin/python -m pip install --upgrade -r requirements.txt
	rm -f venv && touch venv

clean::
	rm -f venv
	rm -rf $(VIRTUAL_ENV)
	rm -rf __pycache__
