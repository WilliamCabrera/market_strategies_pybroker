# Dataset de minute aggregates de Massive (US stocks) -> Parquet (1min + resamples)
#
# El fichero del día N se publica el día N+1 a partir de las 12:00.
#
#   make setup                     crea el virtualenv e instala dependencias
#   make full                      descarga completa de los últimos YEARS años, en paralelo
#   make daily                     trae el día anterior (y cualquier día reciente que falte)
#   make day DATE=2026-11-19       proceso completo de un día concreto
#   make day DATE=2026-11-19 FORCE=1   rehace ese día desde cero
#   make list PERIOD=2026-11       lista los ficheros disponibles en S3
#   make stats                     estadísticas diarias por ticker (cierre previo, premarket...)
#   make holdout-update            pone al día los holdouts pybroker (config/daily_py_broker.toml) [DRY=1] [FORCE=1]
#   make walk-forward-windows START=2021-12-01 [DEV=3 IS=12 OOS=6 STEP=6]   plan de fechas
#   make py-broker-day [DATE=...] [TICKER=ABCD] [TF=15min] [PB_STRATEGY=vertical_spike_py_broker] [STOPS=intrabar] [PLOT=1]
#                                  variantes pybroker, un día (PLOT solo con TICKER)
#   make orb TICKER=TQQQ [RANGES="5min 15min 1h"] [PHASE=all|both|is|oos|holdout] [RANGE_START=09:30] [LAST_ENTRY=13:00] [CLOSE_TIME=15:59]
#                                  Opening Range Breakout (pybroker, 1min) sobre un activo
#   make noise-band TICKER=TQQQ [LOOKBACK="14 20"] [ENTRY=touch|close] [EXIT=minute|check] [PHASE=...]
#                                  banda de ruido alrededor del open (pybroker, 1min) sobre un activo
#   make overnight-orb TICKER=TQQQ [RANGES="15min 1h"] [CLOSE_TIME=03:00] [LAST_ENTRY=01:00] [WEEKEND=1] [PHASE=...]
#                                  ORB de la sesión overnight (rango desde 16:00, cierre 03:00) sobre un activo
#   make equity EQUITY=25000 (RISK_PCT=1 | RISK_USD=100) [SIZING=compound|fixed] [PB_STRATEGY=...]
#               [PARAMS=gap50_risk35_tp100] [PERIOD=HOLDOUT|FULL|W01_OOS] [PLOT=1]
#                                  curva de equity y stats en $ sobre los trades py_broker de 1 acción
#   make mean-reversion [DATE=...] [TICKER="AAPL MSFT"] [TF="3min 5min"] [PHASE=all|both|is|oos|holdout]
#                                  mean reversion big caps (pybroker); con DATE, un día
#   make mean-reversion-chart TICKER=AAPL DATE=2026-11-24 [TF=3min] [ATR="1.5"]
#                                  corre la estrategia en ese ticker-día y abre el gráfico (entrada, salida, stop)
#   make chart TICKER=ABCD [DATE=2026-11-24] [TF=15min] [PREV=1]
#                                  velas de un ticker (+ PREV días anteriores) en el navegador
#   make api [HOST=127.0.0.1] [PORT=8000]   API (FastAPI) de trades/stats py_broker para el dashboard (/docs)
#   make daily-run                 cron: descarga lo nuevo + holdout-update (solo pybroker)
#   make docker-up / docker-down / docker-logs / docker-shell   versión Docker (jobs + ofelia + api)
#   make api-docker-up / api-docker-down / api-docker-logs      solo la API en Docker [API_PORT=8010]
#   make dashboard-docker-up / dashboard-docker-down     dashboard React + API en Docker [DASHBOARD_PORT=8011]
#   make dashboard-dev                                   dashboard en modo desarrollo (Vite, :5173)
#
# Variables: WORKERS (3), YEARS (5), TIMEFRAMES (15min), DAYS_BACK (7),
#            TF (el del config)

SHELL      := /bin/bash
.SHELLFLAGS := -o pipefail -c
VENV       := .venv
# Dentro de Docker (IN_DOCKER=1) se usa el Python de la imagen, sin virtualenv
ifeq ($(IN_DOCKER),1)
PY         := python
STAMP      :=
else
PY         := $(VENV)/bin/python
STAMP      := $(VENV)/.installed
endif
WORKERS    ?= 3
YEARS      ?= 5
TIMEFRAMES ?= 15min
DAYS_BACK  ?= 7
LOG_DIR    := logs
BUILD      := $(PY) build_dataset.py --timeframes $(TIMEFRAMES)
FORCE_FLAG := $(if $(FORCE),--force,)

.PHONY: help setup full daily day list stats holdout-update \
        walk-forward-windows daily-run chart mean-reversion mean-reversion-chart py-broker-day orb noise-band overnight-orb equity api

help:
	@sed -n '2,46p' Makefile | sed 's/^# \{0,1\}//'

ifneq ($(STAMP),)
$(STAMP): requirements.txt
	python3 -m venv $(VENV)
	$(VENV)/bin/pip install -q --upgrade pip
	$(VENV)/bin/pip install -q -r requirements.txt
	@touch $(STAMP)
endif

setup: $(STAMP)

$(LOG_DIR):
	@mkdir -p $(LOG_DIR)

## Descarga completa en paralelo (reanudable: si se corta, vuelve a lanzarlo)
full: $(STAMP) | $(LOG_DIR)
	$(BUILD) --years $(YEARS) --workers $(WORKERS) 2>&1 | tee -a $(LOG_DIR)/full.log

## Día anterior. Revisa los últimos DAYS_BACK días y procesa los ya publicados que falten,
## así un lunes trae el viernes y se recuperan días perdidos si el cron no corrió.
daily: $(STAMP) | $(LOG_DIR)
	@echo "=== $$(date '+%F %T') daily ===" >> $(LOG_DIR)/daily.log
	$(BUILD) --start $$(date -d '-$(DAYS_BACK) days' +%F) --end $$(date -d 'yesterday' +%F) \
		--workers $(WORKERS) 2>&1 | tee -a $(LOG_DIR)/daily.log

## Un día concreto: make day DATE=YYYY-MM-DD [FORCE=1]
day: $(STAMP)
	@test -n "$(DATE)" || { echo "Uso: make day DATE=YYYY-MM-DD [FORCE=1]"; exit 1; }
	$(BUILD) --date $(DATE) $(FORCE_FLAG)

## Lista ficheros disponibles en S3: make list PERIOD=YYYY o YYYY-MM
list: $(STAMP)
	@test -n "$(PERIOD)" || { echo "Uso: make list PERIOD=YYYY[-MM]"; exit 1; }
	$(PY) download_flatfiles.py --list $(PERIOD)

## ---------------------------------------------------------------- Estrategias
STRATLOG = @echo "=== $$(date '+%F %T') $@ $(DATE)$(START) $(END) $(PB_STRATEGY) $(TF) ===" >> $(LOG_DIR)/strategies.log
PHASE   ?= all
TEE     := 2>&1 | tee -a $(LOG_DIR)/strategies.log

## Estadísticas diarias (se calculan solas al correr estrategias; esto las crea todas)
stats: $(STAMP)
	$(PY) -m strategies.small_caps.daily_stats

## Pone al día los holdouts pybroker de config/daily_py_broker.toml (solo los atrasados)
##   DRY=1: dice qué está atrasado sin correr · FORCE=1: relanza todos
holdout-update: $(STAMP) | $(LOG_DIR)
	$(STRATLOG)
	$(PY) -m strategies.holdout_update_py_broker $(if $(DRY),--dry-run,) $(if $(FORCE),--force,) $(TEE)

## Plan de fechas: make walk-forward-windows START=2021-12-01 [DEV=3 IS=12 OOS=6 STEP=6]
DEV  ?= 3
IS   ?= 12
OOS  ?= 6
STEP ?= 6
walk-forward-windows: $(STAMP)
	@test -n "$(START)" || { echo "Uso: make walk-forward-windows START=YYYY-MM-01 [DEV=3 IS=12 OOS=6 STEP=6]"; exit 1; }
	$(PY) -m strategies.small_caps.walk_forward --start $(START) --dev-years $(DEV) --is-months $(IS) --oos-months $(OOS) --step-months $(STEP)

## Variantes pybroker, un día: make py-broker-day [DATE=...] [TICKER=...] [TF=...]
##   [PB_STRATEGY="vertical_spike_py_broker gap_and_crap_py_broker"] [STOPS=touch|intrabar] [PLOT=1]
py-broker-day: $(STAMP) | $(LOG_DIR)
	$(STRATLOG)
	$(PY) -m strategies.small_caps.py_broker.run_py_broker $(if $(DATE),--date $(DATE),) \
		$(if $(TICKER),--ticker $(TICKER),) $(if $(TF),--timeframe $(TF),) \
		$(if $(PB_STRATEGY),--strategy $(PB_STRATEGY),) $(if $(STOPS),--stops $(STOPS),) \
		$(if $(PLOT),--plot,) $(TEE)

## Opening Range Breakout (strategies/futures/orb_py_broker.py) sobre un activo: make orb TICKER=TQQQ
orb: $(STAMP) | $(LOG_DIR)
	@test -n "$(TICKER)" || { echo "Falta TICKER=<activo>, p. ej. TICKER=TQQQ"; exit 1; }
	$(STRATLOG)
	$(PY) -m strategies.futures.orb_py_broker --ticker $(TICKER) $(if $(RANGES),--range $(RANGES),) \
		$(if $(PHASE),--phase $(PHASE),) $(if $(WINDOWS),--windows $(WINDOWS),) \
		$(if $(RANGE_START),--range-start $(RANGE_START),) $(if $(LAST_ENTRY),--last-entry $(LAST_ENTRY),) \
		$(if $(CLOSE_TIME),--close-time $(CLOSE_TIME),) $(TEE)

## Banda de ruido alrededor del open (strategies/futures/noise_band_py_broker.py): make noise-band TICKER=TQQQ
noise-band: $(STAMP) | $(LOG_DIR)
	@test -n "$(TICKER)" || { echo "Falta TICKER=<activo>, p. ej. TICKER=TQQQ"; exit 1; }
	$(STRATLOG)
	$(PY) -m strategies.futures.noise_band_py_broker --ticker $(TICKER) $(if $(LOOKBACK),--lookback $(LOOKBACK),) \
		$(if $(ENTRY),--entry $(ENTRY),) $(if $(EXIT),--exit $(EXIT),) \
		$(if $(PHASE),--phase $(PHASE),) $(if $(WINDOWS),--windows $(WINDOWS),) $(TEE)

## ORB overnight (strategies/futures/overnight_orb_py_broker.py): make overnight-orb TICKER=TQQQ
overnight-orb: $(STAMP) | $(LOG_DIR)
	@test -n "$(TICKER)" || { echo "Falta TICKER=<activo>, p. ej. TICKER=TQQQ"; exit 1; }
	$(STRATLOG)
	$(PY) -m strategies.futures.overnight_orb_py_broker --ticker $(TICKER) $(if $(RANGES),--range $(RANGES),) \
		$(if $(RANGE_START),--range-start $(RANGE_START),) $(if $(CLOSE_TIME),--close-time $(CLOSE_TIME),) \
		$(if $(LAST_ENTRY),--last-entry $(LAST_ENTRY),) $(if $(WEEKEND),--hold-weekend,) \
		$(if $(PHASE),--phase $(PHASE),) $(if $(WINDOWS),--windows $(WINDOWS),) $(TEE)

## Curva de equity sobre los trades py_broker: make equity EQUITY=25000 RISK_PCT=1 [SIZING=fixed] ...
equity: $(STAMP) | $(LOG_DIR)
	@test -n "$(EQUITY)" || { echo "Falta EQUITY=<capital inicial>"; exit 1; }
	@test -n "$(RISK_PCT)$(RISK_USD)" || { echo "Falta RISK_PCT=<%> o RISK_USD=<$>"; exit 1; }
	$(STRATLOG)
	$(PY) -m strategies.small_caps.py_broker.equity_py_broker --initial-equity $(EQUITY) \
		$(if $(RISK_PCT),--risk-pct $(RISK_PCT),--risk-usd $(RISK_USD)) $(if $(SIZING),--sizing $(SIZING),) \
		$(if $(PB_STRATEGY),--strategy $(PB_STRATEGY),) $(if $(PARAMS),--params $(PARAMS),) \
		$(if $(PERIOD),--period $(PERIOD),) $(if $(TF),--timeframe $(TF),) $(if $(STOPS),--stops $(STOPS),) \
		$(if $(PLOT),--plot,) $(TEE)

## Mean reversion big caps (strategies/big_caps/mean_reversion_py_broker.py, config/big_caps_strategies.toml)
##   con DATE: un día [TICKER="AAPL MSFT"]; sin DATE: backtest PHASE=all|both|is|oos|holdout [WINDOWS=...]
mean-reversion: $(STAMP) | $(LOG_DIR)
	$(STRATLOG)
	$(PY) -m strategies.big_caps.mean_reversion_py_broker \
		$(if $(DATE),--date $(DATE) $(if $(TICKER),--ticker $(TICKER),),--phase $(PHASE) $(if $(WINDOWS),--windows $(WINDOWS),)) \
		$(if $(TF),--timeframe $(TF),) $(TEE)

## Mean reversion en UN ticker-día + gráfico en el navegador (entrada, salida, stop, HL/LH)
mean-reversion-chart: $(STAMP) | $(LOG_DIR)
	@test -n "$(TICKER)" -a -n "$(DATE)" || { echo "Uso: make mean-reversion-chart TICKER=AAPL DATE=YYYY-MM-DD [TF=3min] [ATR=1.5]"; exit 1; }
	$(STRATLOG)
	$(PY) -m strategies.big_caps.mean_reversion_py_broker --date $(DATE) --ticker $(TICKER) \
		--timeframe $(or $(TF),3min) $(if $(ATR),--atr-factor $(ATR),) --plot $(TEE)

## Gráfico de velas en el navegador: make chart TICKER=ABCD [DATE=...] [TF=15min] [PREV=1]
chart: $(STAMP)
	@test -n "$(TICKER)" || { echo "Uso: make chart TICKER=ABCD [DATE=YYYY-MM-DD] [TF=15min] [PREV=1]"; exit 1; }
	$(PY) -m strategies.chart --ticker $(TICKER) $(if $(DATE),--date $(DATE),) \
		$(if $(TF),--timeframe $(TF),) $(if $(PREV),--prev $(PREV),)

## Proceso diario completo (cron): descarga + pone al día los holdouts pybroker
daily-run: daily holdout-update

## ---------------------------------------------------------------- Docker (jobs + ofelia)
.PHONY: docker-up docker-down docker-logs docker-shell
docker-up:          ## construye la imagen y levanta jobs + ofelia
	docker compose up -d --build
docker-down:        ## para y elimina los contenedores
	docker compose down
docker-logs:        ## logs de ofelia (ejecuciones del scheduler)
	docker compose logs -f ofelia
docker-shell:       ## shell dentro del contenedor jobs
	docker compose exec jobs bash

.PHONY: api-docker-up api-docker-down api-docker-logs
api-docker-up:      ## construye y levanta solo la API (http://127.0.0.1:$${API_PORT:-8010}/docs)
	docker compose up -d --build api
api-docker-down:    ## para y elimina el contenedor de la API
	docker compose rm -sf api
api-docker-logs:    ## logs de la API
	docker compose logs -f api

.PHONY: dashboard-docker-up dashboard-docker-down dashboard-dev
dashboard-docker-up:   ## construye y levanta el dashboard (+ api): http://127.0.0.1:$${DASHBOARD_PORT:-8011}
	docker compose up -d --build dashboard
dashboard-docker-down: ## para y elimina el contenedor del dashboard
	docker compose rm -sf dashboard
dashboard-dev:         ## Vite en :5173, /api -> API en 127.0.0.1:8010 (API_TARGET=... para otra)
	cd dashboard && { test -d node_modules || npm install; } && npm run dev

## API de trades y stats py_broker: make api [HOST=127.0.0.1] [PORT=8000]
api: $(STAMP)
	$(PY) -m strategies.small_caps.py_broker.api_py_broker --host $(or $(HOST),127.0.0.1) --port $(or $(PORT),8000)
