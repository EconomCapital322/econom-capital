.PHONY: configure up down logs calculate spectrum-up spectrum-down build-spectrum-ui check check-factor-analysis
SPECTRUM_TEST_PYTHON ?= $(if $(wildcard .venv/bin/python),$(abspath .venv/bin/python),python3)
CALCULATOR_PYTHON ?= $(if $(wildcard calculator/.venv/bin/python),$(abspath calculator/.venv/bin/python),$(SPECTRUM_TEST_PYTHON))
SPECTRUM_COMPOSE = docker compose -f docker-compose.yaml -f factor-analysis/compose.yaml
SPECTRUM_MOEX_CA ?= $(wildcard factor-analysis/.local/certs/moex-ca.pem)
ifneq ($(wildcard factor-analysis/.env.local),)
spectrum-up: export COMPOSE_ENV_FILES ?= factor-analysis/.env.local
endif
ifneq ($(strip $(SPECTRUM_MOEX_CA)),)
export SPECTRUM_MOEX_CA
SPECTRUM_COMPOSE += -f factor-analysis/compose.moex-ca.yaml
endif
configure:
	@test -f curves-module/.env || cp curves-module/.env.example curves-module/.env
up: configure
	docker compose --profile calculator build calculator
	docker compose up -d --build --wait
calculate: configure
	docker compose --profile calculator run --rm calculator $(ARGS)
spectrum-up: configure
	$(SPECTRUM_COMPOSE) up -d --build --wait spectrum
spectrum-down:
	$(SPECTRUM_COMPOSE) down
build-spectrum-ui:
	npm --prefix curves-module/frontend ci --no-audit --no-fund
	npm --prefix curves-module/frontend run build:embedded
down:
	docker compose --profile calculator down
logs:
	docker compose logs -f --tail=100
check:
	$(MAKE) -C curves-module check
	cmake -S calculator -B calculator/build -DCMAKE_BUILD_TYPE=Release -DCFCORE_WITH_ARROW=ON -DCFCORE_PYARROW_PYTHON="$(CALCULATOR_PYTHON)"
	cmake --build calculator/build -j2
	ctest --test-dir calculator/build --output-on-failure
	PYTHONPATH="$(CURDIR)/calculator/cf-normalizer/src" CFCORE_BIN="$(CURDIR)/calculator/build/core/cfcore" "$(CALCULATOR_PYTHON)" -m pytest calculator/cf-normalizer/tests -q
	$(MAKE) check-factor-analysis
check-factor-analysis:
	@test -n "$$SPECTRUM_CFCORE" || test -x calculator/build/core/cfcore || test -x factor-analysis/.local/bin/cfcore || \
		(cmake -S calculator -B calculator/build -DCMAKE_BUILD_TYPE=Release && cmake --build calculator/build --target cfcore_cli -j 2)
	cd factor-analysis && SPECTRUM_REQUIRE_CORE_IN_TESTS=1 "$(SPECTRUM_TEST_PYTHON)" -m unittest discover -s tests -p 'test_*.py' -v
	cd factor-analysis && node --test tests/integration.test.mjs
