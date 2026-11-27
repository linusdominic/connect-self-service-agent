# Everything here runs against a local emulator with dummy credentials.
# No target can reach real AWS: see scripts/preflight.sh and infra/envs/local/provider.tf.

SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

-include .env

EMULATOR_PORT ?= 45690
GATEWAY_PORT  ?= 45691
LAMBDA_ARCH   ?= $(shell docker info --format '{{.Architecture}}' 2>/dev/null | sed -e 's/aarch64/arm64/' -e 's/amd64/x86_64/')

# --- the sandbox ------------------------------------------------------------------
# Dummy credentials, an explicit loopback endpoint, empty credential files, and no
# profile. Exported to every recipe; preflight.sh re-checks them before each use.
SANDBOX := $(CURDIR)/.run/sandbox
unexport AWS_PROFILE AWS_DEFAULT_PROFILE AWS_SESSION_TOKEN AWS_ROLE_ARN AWS_WEB_IDENTITY_TOKEN_FILE AWS_SECURITY_TOKEN
export AWS_ACCESS_KEY_ID           := test
export AWS_SECRET_ACCESS_KEY       := test
export AWS_REGION                  := us-east-1
export AWS_DEFAULT_REGION          := us-east-1
export AWS_SHARED_CREDENTIALS_FILE := $(SANDBOX)/credentials
export AWS_CONFIG_FILE             := $(SANDBOX)/config
export AWS_EC2_METADATA_DISABLED   := true
export SELFSERVICE_ENDPOINT_URL    := http://localhost:$(EMULATOR_PORT)
export AWS_ENDPOINT_URL            := $(SELFSERVICE_ENDPOINT_URL)
export EMULATOR_PORT
# Progress lines appear as they happen, also when output is piped (CI logs).
export PYTHONUNBUFFERED            := 1

COMPOSE   := docker compose
TERRAFORM := $(COMPOSE) run --rm -T terraform
TF_VARS   := -var lambda_architecture=$(LAMBDA_ARCH)
PY        := uv run python
TOOL      := $(PY) -m contact_agent

.PHONY: help
help: ## List targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

.PHONY: setup sandbox preflight
setup: ## Install the Python environment from uv.lock
	uv sync --frozen

sandbox:
	@mkdir -p $(SANDBOX) && : > $(SANDBOX)/credentials && : > $(SANDBOX)/config

preflight: sandbox ## Check that nothing can reach real AWS
	@./scripts/preflight.sh

# --- no Docker needed ---------------------------------------------------------------

.PHONY: simulate
simulate: ## Play every scenario in one process (in-memory storage, no Docker)
	$(TOOL).simulate $(ARGS)

# --- emulator ---------------------------------------------------------------------

.PHONY: up down clean logs
up: preflight ## Start the emulator and wait until it is healthy
	$(COMPOSE) up -d --wait floci
	@curl -fsS $(SELFSERVICE_ENDPOINT_URL)/_floci/health | $(PY) -c "import json,sys; d=json.load(sys.stdin); print('emulator: floci', d['version'], d['edition'])"

down: ## Stop the emulator. Its state is in memory, so this deletes everything deployed
	$(COMPOSE) --profile tools down --remove-orphans
	@./scripts/remove_emulator_volumes.sh
	@rm -rf infra/envs/local/terraform.tfstate infra/envs/local/terraform.tfstate.backup .run

clean: down ## down, plus the Terraform provider cache volume and the build directory
	$(COMPOSE) --profile tools down -v --remove-orphans
	@rm -rf build

logs: ## Tail emulator logs
	$(COMPOSE) logs -f floci

# --- build and deploy -------------------------------------------------------------

.PHONY: build deploy destroy outputs seed
build: ## Build the Lambda package (build/tools.zip)
	$(PY) scripts/build_lambdas.py

deploy: preflight build ## terraform apply against the emulator, then seed accounts
	$(TERRAFORM) init -input=false
	$(TERRAFORM) apply -input=false -auto-approve $(TF_VARS)
	@$(MAKE) --no-print-directory outputs seed

outputs: preflight
	@mkdir -p .run
	@$(TERRAFORM) output -json > .run/outputs.json

seed: preflight ## Write the verification pepper and the fixture accounts; clear sessions and requests
	$(TOOL).seed

destroy: preflight ## terraform destroy against the emulator
	$(TERRAFORM) destroy -input=false -auto-approve $(TF_VARS)

# --- the proof --------------------------------------------------------------------

.PHONY: e2e demo eval report gateway
e2e: preflight ## Play five contacts through the deployed stack and follow them into Athena
	$(TOOL).demo

demo: e2e ## Same as e2e

eval: preflight ## Play every scenario, check each contact, the database and the lake; write results/
	$(TOOL).evaluate

report: preflight ## Print the containment and escalation report from Athena
	$(TOOL).report

gateway: preflight ## Serve the tools over MCP on localhost:$(GATEWAY_PORT), backed by the deployed functions
	$(TOOL).gateway --port $(GATEWAY_PORT)

# --- quality ----------------------------------------------------------------------

.PHONY: test lint fmt schemas tf-fmt tf-validate check
test: ## Unit tests (no Docker)
	uv run pytest

lint: ## ruff (lint and format check) and mypy --strict
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

fmt: ## Format Python and Terraform
	uv run ruff format .
	uv run ruff check --fix .
	$(COMPOSE) run --rm -T -w /workspace/infra terraform fmt -recursive

schemas: ## Regenerate the files derived from the tool contract (infra/tool_schemas.json, flows/ai-agent/)
	$(TOOL).export

tf-fmt: ## terraform fmt -check
	$(COMPOSE) run --rm -T -w /workspace/infra terraform fmt -check -recursive -diff

tf-validate: build ## terraform validate on both roots (no credentials, no backend)
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/local terraform init -backend=false -input=false >/dev/null
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/local terraform validate
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform init -backend=false -input=false >/dev/null
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform validate

check: lint test tf-fmt tf-validate ## Everything that does not need the emulator
