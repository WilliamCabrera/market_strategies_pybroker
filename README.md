# Stock Market Dataset

Este proyecto construye un dataset intradía de **todas las acciones de EE. UU.** a partir de los
flat files de [Massive](https://massive.com) (barras de 1 minuto, SIP consolidado). Los datos se
guardan en Parquet con hora de Nueva York y, cada día, se ejecutan sobre ellos estrategias de
trading (por ahora, small caps).

- **Datos:** 1 minuto + resample a 15 minutos (configurable), últimos 5 años, ~1,250 días de mercado.
- **Actualización diaria:** el fichero del día N se publica el día N+1 a las 12:00 (NY).
  Un job programado lo descarga y corre las estrategias configuradas sobre él.
- **Ejecución:** en local (virtualenv + cron) o en Docker (contenedor `jobs` + scheduler `ofelia`).
- **Motor de las estrategias:** [pybroker](https://www.pybroker.com) (estrategias `*_py_broker`).
  Opera siempre 1 acción; el tamaño, la curva de
  equity y las stats en $ se calculan después con un capital inicial y un riesgo por trade.
- **API:** FastAPI con los trades y las stats (cuenta simulada al vuelo) para un dashboard, en
  un contenedor Docker (`api`).
- **Dashboard:** React + TypeScript (proyecto aparte en `dashboard/`), en Docker (`dashboard`),
  con parámetros editables, comparación con buy & hold, tabla de trades y gráfico de cada trade.

**📈 Estrategias explicadas con trades reales y gráficos: [docs/STRATEGIES.md](docs/STRATEGIES.md)**

---

## Índice

1. [Estructura de ficheros](#1-estructura-de-ficheros)
2. [Instalación y credenciales](#2-instalación-y-credenciales)
3. [Datos: origen, formato y estructura](#3-datos-origen-formato-y-estructura)
4. [Pipeline de descarga (`build_dataset.py`)](#4-pipeline-de-descarga-build_datasetpy)
5. [Comandos (Makefile)](#5-comandos-makefile)
6. [Estrategias](#6-estrategias)
7. [Configuración y modos de ejecución](#7-configuración-y-modos-de-ejecución)
7b. [Backtest: desarrollo (walk-forward IS / OOS) + holdout](#7b-backtest-desarrollo-walk-forward-is--oos--holdout)
7c. [Motor pybroker (`py_broker/`)](#7c-motor-pybroker-py_broker)
7c2. [ORB: Opening Range Breakout (`strategies/futures/`)](#7c2-orb-opening-range-breakout-strategiesfutures)
7c3. [Noise band: banda de ruido alrededor del open (`strategies/futures/`)](#7c3-noise-band-banda-de-ruido-alrededor-del-open-strategiesfutures)
7c4. [ORB overnight (`strategies/futures/`)](#7c4-orb-overnight-strategiesfutures)
7d. [Cuenta, curva de equity y stats](#7d-cuenta-curva-de-equity-y-stats)
7e. [API para el dashboard](#7e-api-para-el-dashboard)
7f. [Dashboard (`dashboard/`)](#7f-dashboard-dashboard)
8. [Ejecución diaria automática: cron y Docker + Ofelia](#8-ejecución-diaria-automática-cron-y-docker--ofelia)
9. [Logs](#9-logs)
10. [Limitaciones conocidas y pendientes](#10-limitaciones-conocidas-y-pendientes)
11. [Recetas rápidas](#11-recetas-rápidas)

---

## 1. Estructura de ficheros

```
stock_market_dataset/
├── .env                          # credenciales de Massive (NO versionar)
├── requirements.txt              # dependencias con versiones fijadas
├── Makefile                      # todos los comandos (ver sección 5)
├── Dockerfile                    # imagen Python para los contenedores `jobs` y `api`
├── docker-compose.yml            # servicios jobs + ofelia + api + dashboard
├── dashboard/                    # frontend React + Vite + TS (proyecto aparte, ver dashboard/README.md)
├── .dockerignore
│
├── docs/
│   ├── STRATEGIES.md             # cada estrategia con un trade real y su gráfico
│   ├── img/                      # gráficos PNG de los ejemplos
│   └── make_strategy_charts.py   # genera los gráficos (pip install -r requirements-docs.txt)
│
├── build_dataset.py              # descarga S3 → Parquet 1min + resamples (paralelo, reanudable)
├── download_flatfiles.py         # utilidad: listar / descargar .csv.gz crudos de S3
│
├── config/
│   ├── daily_py_broker.toml         # holdouts pybroker que pone al día el cron (make holdout-update)
│   ├── small_caps_strategies.toml   # qué estrategias, parámetros y timeframe correr
│   └── walk_forward.toml            # fechas: desarrollo (ventanas IS/OOS) + holdout
│
├── data/                         # dataset (generado, ~60 MB por día con 1min+15min)
│   └── us_stocks_sip/minute_aggs_v1/
│       └── YYYY/MM/
│           ├── YYYY-MM-DD.parquet          # barras de 1 minuto
│           └── YYYY-MM-DD_15min.parquet    # resample (sufijo = timeframe)
│   └── derived/daily_stats/YYYY/MM/YYYY-MM-DD.parquet   # resumen por ticker y día (~230 MB en total)
│
├── strategies/
│   ├── __init__.py
│   ├── results.py                # dónde están los resultados de cada familia (lo usan la API y equity)
│   ├── futures/
│   │   ├── orb_py_broker.py      # Opening Range Breakout (pybroker, 1min) sobre UN activo (--ticker)
│   │   ├── noise_band_py_broker.py  # momentum con banda de ruido alrededor del open (pybroker, 1min)
│   │   ├── overnight_orb_py_broker.py  # ORB de la sesión overnight: rango desde 16:00, cierre 03:00
│   │   └── results/              # trades del ORB: backtest/orb_py_broker/<TICKER>_range<N>/1min/...
│   ├── small_caps/
│   │   ├── engine.py             # carga de datos, pre-filtros, esquema de trades, contexto del día
│   │   ├── daily_stats.py        # estadísticas diarias + previous_day_close + candidatos
│   │   ├── pipeline.py           # config (load_config, Combo), stats por periodo, summary.parquet
│   │   ├── walk_forward.py       # genera / lee las ventanas IS/OOS
│   │   ├── plot_trades.py        # gráfico de velas con entrada, stop, target y salida (plotly)
│   │   ├── py_broker/            # estrategias (pybroker), ver secciones 6 y 7c-7e
│   │   │   ├── engine_py_broker.py          # motor común: pybroker + columnas de análisis + pb_*
│   │   │   ├── gap_and_crap_py_broker.py    # short al open de un gap up
│   │   │   ├── vertical_spike_py_broker.py  # short tras una vela que cierra sobre el umbral de gap
│   │   │   ├── vertical_spike_hod_py_broker.py      # vertical_spike con stop mín(35 %, HOD + 5 %)
│   │   │   ├── vertical_spike_hod_ibs_py_broker.py  # vertical_spike_hod + IBS de la vela < umbral
│   │   │   ├── candle_spike_py_broker.py    # short tras una vela con rango (high/low) ≥ X %
│   │   │   ├── registry_py_broker.py        # registro de estrategias py_broker
│   │   │   ├── run_py_broker.py             # CLI: un día / un ticker-día (+ gráfico)
│   │   │   ├── backtest_py_broker.py        # backtest walk-forward (IS + OOS + holdout)
│   │   │   ├── equity_py_broker.py          # cuenta: tamaño por riesgo, curva de equity, stats en $
│   │   │   └── api_py_broker.py             # API FastAPI para el dashboard
│   │   └── results/              # trades generados (Parquet), ver secciones 7b-7d
│   │       ├── day/<estrategia>_py_broker/<params>/<timeframe>/<fecha>[_TICKER][_<tag>]_py_broker.parquet
│   │       ├── backtest/<estrategia>_py_broker/<params>/<timeframe>/<W01_IS_inicio_fin>[_<tag>]_py_broker.parquet
│   │       ├── backtest/summary.parquet                  # stats por periodo (1 acción)
│   │       ├── equity/<estrategia>_py_broker/<params>/<timeframe>/<cuenta>/<periodo>_py_broker.parquet
│   │       └── equity/summary.parquet                    # stats de la cuenta simulada
│   ├── mid_large_caps/           # (vacío, reservado)
│   ├── indices/                  # (vacío, reservado)
│   ├── futures/                  # (vacío, reservado)
│   ├── options/                  # (vacío, reservado)
│   └── crypto/                   # (vacío, reservado)
│
└── logs/
    ├── full.log                  # descarga completa
    ├── daily.log                 # descargas diarias
    ├── strategies.log            # ejecuciones de estrategias
    ├── cron.log                  # salida del cron (modo local)
    └── ofelia/                   # salida de los jobs de Ofelia (modo Docker)
```

---

## 2. Instalación y credenciales

### Requisitos
- Python 3.12, `make`, GNU `date` (Linux).
- Docker y Docker Compose, solo si se usa el modo Docker.
- Una suscripción de Massive con acceso a **Flat Files**.

### Credenciales (`.env`)
El código lee las claves del fichero `.env`; ninguna está escrita en el código.

```dotenv
MASSIVE_API_KEY=...                  # API REST de Massive
MASSIVE_BASE_URL=https://api.massive.com
MASSIVE_S3_ACCESS_KEY_ID=...         # Flat Files: Access Key ID (dashboard → keys)
MASSIVE_S3_SECRET_KEY=...            # Flat Files: Secret Key (= API key)
MASSIVE_S3_ENDPOINT=https://files.massive.com
```

### Virtualenv local
```bash
make setup        # crea .venv e instala requirements.txt
```
Todos los targets del Makefile llaman a `setup` automáticamente si hace falta. El virtualenv se
reinstala solo cuando cambia `requirements.txt`.

Dependencias: `boto3` (S3), `python-dotenv`, `polars` (procesamiento), `pyarrow`, `numpy`.

---

## 3. Datos: origen, formato y estructura

### Origen (Massive Flat Files, S3)
| | |
|---|---|
| Endpoint | `https://files.massive.com` |
| Bucket | `flatfiles` |
| Ruta | `us_stocks_sip/minute_aggs_v1/YYYY/MM/YYYY-MM-DD.csv.gz` |
| Formato | CSV con gzip, un fichero por día de mercado (~30 MB comprimido, ~2 M filas) |
| Disponibilidad | día N → publicado el día N+1 hacia las 12:00 NY |
| Histórico | desde 2003 |

Columnas del CSV: `ticker, volume, open, close, high, low, window_start, transactions`.
`window_start` es el inicio de la barra en **nanosegundos Unix (UTC)**.

### Formato de salida (Parquet, compresión zstd)
| Columna | Tipo | Descripción |
|---|---|---|
| `ticker` | str | símbolo |
| `window_start` | datetime[ns, America/New_York] | inicio de la barra en hora de NY |
| `open`, `high`, `low`, `close` | f64 | precios |
| `volume` | f64 | volumen (puede tener decimales: acciones fraccionadas) |
| `transactions` | i64 | número de operaciones |

- **Orden:** por `ticker` y luego por `window_start`. El fichero se escribe en ~16 *row groups*
  con estadísticas, así que filtrar por ticker solo lee los bloques necesarios
  (~10 ms para cargar 2 tickers, frente a ~90 ms para el día completo).
- **Horario:** incluye **pre-market y post-market** (04:00–20:00).

### Estructura
La estructura de carpetas replica la de S3. Los resamples se guardan junto al fichero de
1 minuto, con el timeframe como sufijo:
```
data/us_stocks_sip/minute_aggs_v1/2026/11/2026-11-19.parquet        # 1 min
data/us_stocks_sip/minute_aggs_v1/2026/11/2026-11-19_15min.parquet  # 15 min
```

### Resamples
- **Disponibles:** `3min`, `5min`, `10min`, `15min`, `30min`, `1d`. **Por defecto solo se genera
  `15min`**, por espacio en disco.
- **Alineación:** las barras se alinean al reloj de NY (09:30, 09:45, …). El open de cada barra
  es el primer open, el high el máximo, el low el mínimo, el close el último close, y `volume` y
  `transactions` se suman.
- **Intradía:** incluyen pre-market y post-market.
- **`1d`:** solo la sesión regular (09:30–16:00), salvo que se use `--daily-all-hours`.
- **Regenerar desde lo ya descargado:** un timeframe nuevo se puede generar en cualquier momento
  a partir del Parquet de 1 minuto, sin volver a descargar.

### Tamaños (aprox.)
| | por día (2026) | 5 años |
|---|---|---|
| `.csv.gz` en S3 | ~30 MB | ~26 GB |
| Parquet 1 min | ~29 MB | ~25 GB |
| Parquet 15 min | ~5 MB | ~4 GB |
| 3 / 5 / 10 / 30 min, 1d | 15 / 11 / 6.6 / 3.1 / 0.3 MB | 13 / 9 / 6 / 3 / 0.3 GB |

---

## 4. Pipeline de descarga (`build_dataset.py`)

Por cada día de mercado:
1. Descarga el `.csv.gz` de S3 a un directorio temporal, con 3 reintentos ante fallos
   transitorios (por ejemplo, *ETag mismatch*).
2. Lo lee con polars, convierte `window_start` a `America/New_York` y ordena.
3. Escribe los resamples pedidos y, **al final**, el Parquet de 1 minuto. Que exista el fichero
   de 1 minuto marca el día como completo.
4. Borra el `.csv.gz` temporal.

Características:
- **Paralelo:** `--workers` días a la vez (3 por defecto), cada uno con 2 hilos de polars como
  máximo. Por worker: ~720 MB de RAM y ~0.8 núcleos; ~20–40 s por día.
- **Reanudable / idempotente:** los días completos se omiten. Si el Parquet de 1 minuto existe
  pero falta un resample, este se genera desde el Parquet local, sin descargar.
- **Días inexistentes:** fines de semana, festivos o días aún no publicados se reportan como
  "no existe en S3" sin interrumpir el resto.

```bash
.venv/bin/python build_dataset.py --date 2026-11-19                  # un día
.venv/bin/python build_dataset.py --date 2026-11-18 2026-11-19       # varios días
.venv/bin/python build_dataset.py --start 2026-11-01 --end 2026-11-19
.venv/bin/python build_dataset.py --years 5 --workers 3              # últimos 5 años
.venv/bin/python build_dataset.py --date 2026-11-19 --force          # rehacer desde cero
.venv/bin/python build_dataset.py --date 2026-11-19 --timeframes 5min 1d   # otros resamples
```

| Opción | Por defecto | Descripción |
|---|---|---|
| `--date D [D ...]` | | días concretos |
| `--start`, `--end` | `--end` = hoy | rango (solo días publicados en S3) |
| `--years N` | 5 | años hacia atrás desde `--end` si no hay `--start` |
| `--timeframes` | `15min` | resamples a generar |
| `--workers` | 3 | días en paralelo |
| `--out` | `./data` | carpeta raíz |
| `--force` | | volver a descargar y regenerar todo |
| `--daily-all-hours` | | la barra `1d` incluye pre-market y post-market |

`download_flatfiles.py` es una utilidad más simple para listar o bajar los `.csv.gz` crudos:
```bash
.venv/bin/python download_flatfiles.py --list 2026        # ficheros y tamaño total del año
.venv/bin/python download_flatfiles.py --list 2026-11
```

---

## 5. Comandos (Makefile)

`make help` muestra el resumen.

| Comando | Qué hace |
|---|---|
| `make setup` | crea `.venv` e instala dependencias |
| `make full` | descarga completa de los últimos `YEARS` años, en paralelo (reanudable) |
| `make daily` | descarga los días publicados de los últimos `DAYS_BACK` días que falten |
| `make day DATE=YYYY-MM-DD [FORCE=1]` | proceso completo de un día (descarga + Parquet + resample) |
| `make list PERIOD=YYYY[-MM]` | lista los ficheros disponibles en S3 |
| `make stats` | crea las estadísticas diarias que falten (también se crean solas al correr estrategias) |
| `make holdout-update [DRY=1] [FORCE=1]` | pone al día los holdouts **pybroker** de `config/daily_py_broker.toml` (solo los atrasados) |
| `make walk-forward-windows START=YYYY-MM-01 [DEV=3 IS=12 OOS=6 STEP=6]` | (re)genera `config/walk_forward.toml` |
| `make py-broker-day [DATE=…] [TICKER=…] [TF=…] [PB_STRATEGY=…] [STOPS=touch\|intrabar] [PLOT=1]` | estrategias **pybroker** sobre un día o un ticker-día; `PLOT` (solo con `TICKER`) abre el gráfico |
| `make equity EQUITY=… RISK_PCT=…\|RISK_USD=… [SIZING=compound\|fixed] [PB_STRATEGY=…] [PARAMS=…] [PERIOD=…] [PLOT=1]` | simula la cuenta sobre los trades py_broker: tamaño, curva de equity y **todas las stats** (sección 7d) |
| `make api [HOST=127.0.0.1] [PORT=8000]` | API del dashboard en local, sin Docker (sección 7e) |
| `make daily-run` | **job diario**: `daily` + `holdout-update` (solo pybroker) |
| `make mean-reversion [DATE=…] [TICKER=…] [TF="3min 5min"] [PHASE=…]` | mean reversion de big caps (pybroker, `strategies/big_caps/`): con `DATE` un día, sin `DATE` el backtest walk-forward (ver sección 7c5) |
| `make mean-reversion-chart TICKER=AAPL DATE=… [TF=3min] [ATR=1.5]` | corre la mean reversion en ese ticker-día y abre una pestaña con el gráfico: entrada (▲/▼), salida (✕ verde/rojo), stop, nivel del HL/LH roto y high/low de la vela de 09:30; si el ticker no es candidato, el título dice por qué |
| `make chart TICKER=ABCD [DATE=…] [TF=15min] [PREV=1]` | velas de un ticker en el navegador: el día pedido + `PREV` días anteriores (defecto 1), cualquier timeframe desde 1min (`1min`, `5min`, `1h`…), premarket/after hours sombreados y cierre previo; HTML en `charts/` (`strategies/chart.py`) |
| `make docker-up` | construye la imagen y levanta `jobs` + `ofelia` + `api` |
| `make docker-down` | para y elimina los contenedores |
| `make docker-logs` | sigue los logs de Ofelia |
| `make docker-shell` | abre una shell en el contenedor `jobs` |
| `make api-docker-up` / `api-docker-down` / `api-docker-logs` | solo el contenedor de la API (`http://127.0.0.1:8010/docs`) |
| `make dashboard-docker-up` / `dashboard-docker-down` | dashboard (+ API) en Docker: `http://127.0.0.1:8011` |
| `make dashboard-dev` | dashboard en desarrollo (Vite, `http://127.0.0.1:5173`) |

Variables (se pueden sobrescribir: `make full WORKERS=4`):

| Variable | Por defecto | Uso |
|---|---|---|
| `WORKERS` | 3 | días en paralelo en las descargas |
| `YEARS` | 5 | años de `make full` |
| `TIMEFRAMES` | `15min` | resamples (`TIMEFRAMES="15min 1d"`) |
| `DAYS_BACK` | 7 | ventana de `daily` (días hacia atrás que revisa la descarga) |
| `TF` | el del config | timeframe de las estrategias (`1min`, `15min`, ...) para todas las combinaciones |
| `PHASE` | `all` | fase del backtest (`mean-reversion`, `orb`...): `all` (IS + OOS + holdout), `both` (IS + OOS del desarrollo), `is`, `oos` u `holdout` |
| `WINDOWS` | todas | ventanas del backtest, p. ej. `"W01 W02"` |
| `TICKER`, `DATE`, `PLOT` | — | `py-broker-day`: ticker, día (por defecto el último) y gráfico |
| `PB_STRATEGY` | todas | estrategia(s) py_broker, p. ej. `vertical_spike_py_broker` |
| `STOPS` | `touch` | `touch` (toque de high/low, salida al open siguiente) o `intrabar` (stops nativos de pybroker) |
| `EQUITY`, `RISK_PCT` / `RISK_USD`, `SIZING` | — / — / `compound` | `make equity`: capital inicial, riesgo por trade y modo de tamaño |
| `PARAMS`, `PERIOD` | todos | `make equity`: params (`gap50_risk35_tp100`) y periodo (`HOLDOUT`, `FULL`, `W01_OOS`...) |
| `HOST`, `PORT` / `API_PORT` | `127.0.0.1`, `8000` / `8010` | `make api` en local / puerto del contenedor `api` en el host |

Dentro de Docker (`IN_DOCKER=1`, definido en la imagen), el Makefile usa el Python de la imagen
en lugar de `.venv`.

---

## 6. Estrategias

### Principios comunes (aplican a **todas** las estrategias)
1. **Sin lookahead:** las decisiones se toman al **cierre** de una vela y se ejecutan al
   **open de la vela siguiente**, tanto entradas como salidas. Stop y take profit saltan por
   **toque**: en un short, el stop cuando el **high** de una vela llega al nivel y el target
   cuando el **low** llega al suyo (al revés en un long). La vela de entrada también cuenta y,
   si en la misma vela se tocan los dos, cuenta como stop. La salida es al open de la vela
   siguiente, así que puede ser peor que el precio de stop.
2. **1 acción por trade:** las estrategias simulan siempre 1 acción (`return` en $/acción,
   `ret_prct` en %). El tamaño de posición (equity, riesgo por trade) es un paso posterior e
   independiente: `shares = equity × riesgo% / |stop_loss_price − entry_price|`.
3. **Un solo trade abierto a la vez** por ticker y día. Al cerrarse, se puede volver a entrar
   si una vela **posterior** a la salida da señal, así que una estrategia puede devolver varios
   trades por día.
4. **Porcentajes** como números: `35` = 35 %.
5. **Horario:** America/New_York; sesión regular 09:30–16:00.

### Definición de una estrategia (`PyBrokerSpec`)
Cada estrategia es un `PyBrokerSpec` (`py_broker/engine_py_broker.py`) registrado en
`py_broker/registry_py_broker.py`. `engine_py_broker.run_day` corre con pybroker todos los
candidatos de un día a la vez.

| Campo | Uso |
|---|---|
| `name` / `base` | nombre (`vertical_spike_py_broker`) / `[[run]]` del config con sus params (`vertical_spike`) |
| `side` | `short` / `long` |
| `close_time` | la posición se mantiene en velas que terminan a más tardar a esta hora (cierre forzado) |
| `prefilter` | pre-filtro de candidatos (`find_gappers`, `find_spikers`, `find_range_spikers`) |
| `entry_ok` | expresión polars: en qué velas puede darse la señal |
| `signal` | `gap` (close > `previous_day_close × (1 + gap/100)`) o `range` (`(high/low − 1) × 100 ≥ gap`) |
| `hod_stop_prct` | si se da, stop = el más cercano de `entry × (1 + risk/100)` y `HOD × (1 + hod_stop_prct/100)` |
| `file_tag` | etiqueta en el nombre de los ficheros de trades (`hod`, `hod_ibs`) |

Con `ibs` en los params del config, la señal exige además IBS de la vela `(close − low) / (high − low) < ibs`.

### Esquema de un trade (Parquet de resultados)
| Columna | Descripción |
|---|---|
| `strategy`, `ticker`, `date`, `side` | identificación (`side`: `short` / `long`) |
| `previous_day_close` | cierre previo usado |
| `gap_percentage` | umbral recibido (%) |
| `gap_from_prev_day` | gap real del precio de entrada vs cierre previo (%) |
| `entry_time`, `entry_price` | entrada (open de la vela siguiente a la señal) |
| `stop_loss_price`, `take_profit_price` | niveles (`take_profit_price` null = sin target) |
| `exit_time`, `exit_price` | salida |
| `exit_reason` | `stop_loss` / `take_profit` / `eod` |
| `volume` | volumen acumulado desde las 04:00 hasta la entrada |
| `premarket_high`, `premarket_high_time` | máximo high del premarket (04:00–09:30) y hora de esa vela |
| `premarket_low` | mínimo low del premarket |
| `hod`, `hod_time` | high of day: máximo high de la sesión regular (09:30–16:00) y hora de esa vela |
| `lod` | low of day: mínimo low de la sesión regular |
| `MAE`, `MFE` | máxima excursión adversa / favorable en % sobre la entrada (≥ 0) |
| `return` | P&L por acción ($) |
| `ret_prct` | P&L en % sobre la entrada |
| `risk_prct`, `target_prct` | parámetros usados |

Los trades **py_broker** traen siempre todas estas columnas (lo exige `check_columns` antes de
escribir) y además las de pybroker: `stop_mode`, `pb_trade_id`, `pb_type`, `pb_shares`,
`pb_entry`, `pb_exit`, `pb_pnl`, `pb_return_pct`, `pb_agg_pnl`, `pb_bars`, `pb_pnl_per_bar`,
`pb_stop`, `pb_mae`, `pb_mfe` (ver sección 7c).

**Contexto del día (`premarket_*`, `hod*`, `lod`):**
- **Quién lo pone:** `engine_py_broker`, en todos los trades de todas las estrategias (`engine.day_context`).
  Las estrategias no tienen que hacer nada.
- **Solo para análisis:** son valores del **día completo**, conocidos al final del día. Una
  estrategia no debe usarlos para decidir, porque sería lookahead.
- **Siempre con 1 minuto:** se calcula con las velas de 1 minuto aunque la estrategia corra en
  15min, así las horas son exactas al minuto (inicio de la vela; si hay empate, la primera). Solo se
  carga el fichero de 1 minuto de los tickers que tienen trades.
- **Sin velas:** quedan vacíos si el tramo no tiene velas (por ejemplo, sin premarket).

### Utilidades comunes (`engine.py`)
| Función | Uso |
|---|---|
| `load_tickers(date, tickers, timeframe="1min")` / `load_ticker(...)` | carga en memoria las barras de varios tickers / de uno y añade `window_end` |
| `previous_trading_day(date)` | último día anterior con fichero descargado |
| `find_gappers(date, min_gap_pct, min_price, max_price)` | pre-filtro por gap **premarket** |
| `find_spikers(date, min_gap_pct, min_price, max_price)` | pre-filtro por gap **intradía** |
| `find_range_spikers(date, min_range_pct, min_price, max_price)` | pre-filtro por **rango del día** (high/low) |
| `day_context(bars)` | contexto del día (premarket high/low, HOD/LOD y sus horas) |
| `stop_and_target(entry, side, risk_prct, target_prct)` | niveles de stop y target |
| `make_trade(**campos)` | registro con el esquema común |

**Reglas de salida** (`engine_py_broker`, `STOPS=touch`):
- **Stop y target:** si el high (stop de un short) o el low (target) de una vela toca el nivel,
  la salida es al open de la vela siguiente. La vela de entrada cuenta; ambos en la misma vela = stop.
- **Velas mantenidas:** la posición se mantiene en las velas que **terminan** a más tardar en
  `close_time`, así nunca se usa un close posterior a esa hora.
- **Cierre forzado (`close_time`):** salida al open de la vela siguiente a la última mantenida.
  Ejemplos con 15:50: en 1min, open de la vela de 15:50; en 15min, open de la vela de 15:45. Si no
  hay esa vela (ticker ilíquido), salida al close de la última vela mantenida.
- **MAE/MFE:** se calculan con el high y el low de las velas mientras la posición está abierta,
  más el precio de salida.

### `previous_day_close`, estadísticas diarias y pre-filtros
Los flat files **no traen el cierre previo**. Se calcula con una tabla de estadísticas diarias
(`daily_stats.py`), que lee cada fichero de 1 minuto **una sola vez** (6 procesos, un día por
tarea) y guarda por ticker en `data/derived/daily_stats/YYYY/MM/YYYY-MM-DD.parquet`:

| Columna | Definición |
|---|---|
| `rth_close` | último close con hora < 16:00 (normalmente el de 15:59) |
| `premarket_close` | último close con hora < 09:30 |
| `max_rth_close` | close máximo entre 09:30 y 16:00 |
| `max_close` | close máximo del día con premarket (04:00–16:00); lo usa `find_spikers` |
| `day_high`, `day_low` | high máximo / low mínimo del día con premarket (04:00–16:00); los usa `find_range_spikers` |
| `premarket_volume`, `rth_volume` | volumen de cada tramo |

1. **Día previo:** para cada (ticker, D), `previous_day_close` = `rth_close` del mismo ticker en el
   **día de trading anterior**, que es el fichero descargado anterior (fines de semana y festivos
   no cuentan). Si el ticker no cotizó ese día, queda vacío y el ticker se descarta; no se usa un
   cierre más antiguo.
2. **Gap:** `gap % = (precio del día / previous_day_close − 1) × 100`, con el precio de cada pre-filtro.
3. **Candidatos:** los que superan el umbral y el rango de precio, normalmente 10–30 tickers por
   día. Solo esos se cargan y se pasan a la estrategia.

Las estadísticas que faltan (días nuevos) se calculan solas antes de correr estrategias. Si se
rehace un día con `make day FORCE=1`, sus estadísticas se recalculan porque el fichero de origen
es más reciente. Las estadísticas usan siempre el fichero de 1 minuto, aunque la estrategia corra
en 15min: los candidatos son los mismos o más (el pre-filtro solo descarta tickers que nunca
podrían dar señal).

| Pre-filtro | Precio de hoy | Pregunta | Lookahead |
|---|---|---|---|
| `find_gappers` | close de la **última vela premarket** | ¿quién llega a la apertura con gap ≥ X%? | no |
| `find_spikers` | **close máximo** del día, premarket incluido (04:00–16:00) | ¿quién cerró alguna vela ≥ X% en el día? | solo descarta tickers que nunca darían señal; la estrategia recorre vela a vela, así que los trades son los mismos que sobre todos los tickers |

Para usarlos con `find_gappers` y `find_spikers` (de `engine.py`) basta con un día suelto.
`daily_stats.candidates(...)` da los mismos tickers para muchos días a la vez.

### Ejecución en paralelo
El backtest (`backtest_py_broker.py`) reparte los **días** entre `workers` procesos; cada día se
corre una vez con pybroker por combinación, con todos sus candidatos a la vez.

### Estrategias de small caps implementadas

#### `gap_and_crap_py_broker` — short al open de un gap up
Pre-filtro: `find_gappers`.

| Paso | Regla |
|---|---|
| Señal | close de la última vela **premarket** > `previous_day_close × (1 + gap/100)` |
| Entrada | short al **open de la vela de 09:30** (sin vela de 09:30 → no hay trade) |
| Stop | `entry × (1 + risk/100)`; salta cuando el **high** de una vela lo toca (la de entrada incluida), salida al open de la siguiente |
| Take profit | `entry × (1 − target/100)`; salta cuando el **low** lo toca, misma salida; `None` = sin target. Ambos en la misma vela = stop |
| Cierre | EOD: open de la vela de 16:00 (o close de la última vela regular si no hay vela a las 16:00) |
| Trades/día | 1 |

#### `vertical_spike_py_broker` — short cuando una vela cierra por encima del umbral
Pre-filtro: `find_spikers`.

| Paso | Regla |
|---|---|
| Señal | una vela del día, **premarket incluido** (desde 04:00), cierra > `previous_day_close × (1 + gap/100)` |
| Entrada | short al **open de la vela siguiente**, si esa vela termina a más tardar a las 15:50 (1min: hasta 15:49; 15min: hasta 15:30) |
| Stop / Take profit | igual que `gap_and_crap` |
| Cierre forzado | **15:50** como muy tarde |
| Trades/día | varios: tras cerrar un trade, una vela posterior con señal abre otro |

> Nota: en un short, `target = 100` coloca el take profit en $0, así que nunca se alcanza;
> equivale en la práctica a no tener target.

#### `vertical_spike_hod_py_broker` — `vertical_spike` con stop ligado al HOD
Mismas reglas que `vertical_spike_py_broker`; stop = el más cercano de `entry × (1 + risk/100)` y
`HOD × 1.05` (HOD hasta la vela de la señal, o la entrada si es mayor). Solo `STOPS=touch`.

#### `vertical_spike_hod_ibs_py_broker` — `vertical_spike_hod` + IBS
Señal además con IBS de la vela de la señal `< ibs` (params `ibs = 0.2`, `0.3`...).

#### `candle_spike_py_broker` — short tras un spike en una sola vela
Pre-filtro: `find_range_spikers`. Señal: `(high/low − 1) × 100 ≥ gap` en una vela (premarket
incluido); short al open siguiente, stop `entry × (1 + risk/100)`, cierre forzado 15:50.

### Añadir una estrategia nueva
1. Crea `strategies/small_caps/py_broker/mi_estrategia_py_broker.py` con un `SPEC = PyBrokerSpec(...)`
   (o `replace(...)` de otra spec).
2. Regístrala en `py_broker/registry_py_broker.py` (`PY_BROKER_STRATEGIES`).
3. Añade su `[[run]]` a `config/small_caps_strategies.toml` con `strategy = <base>` y sus params.
4. Prueba: `make py-broker-day DATE=2026-11-19 PB_STRATEGY=mi_estrategia_py_broker`.

---

## 7. Configuración y modos de ejecución

`config/small_caps_strategies.toml` define qué se ejecuta. Cada línea de `params` es una
**ejecución completa** de la estrategia con esos parámetros. Una combinación es
(estrategia, parámetros, timeframe).

```toml
[filters]           # pre-filtro de candidatos (común a todas las ejecuciones)
min_price = 1.0
max_price = 20.0

[execution]
batch_size = 10     # tickers cargados en memoria por lote
workers = 6         # procesos en paralelo
timeframe = "15min" # timeframe de las estrategias (1min solo se usa para el contexto: HOD, premarket high y sus horas)

[[run]]
strategy = "vertical_spike"
# timeframe = "15min"                    # opcional: timeframe propio de este [[run]]
params = [
  { gap = 50, risk = 35, target = 100 },
  { gap = 50, risk = 40, target = 100 },
]

[[run]]
strategy = "gap_and_crap"
params = [
  { gap = 30, risk = 35 },               # sin target: salida EOD
]
```

| Clave | Significado |
|---|---|
| `strategy` | `base` de una o más specs de `py_broker/registry_py_broker.py` |
| `gap` | umbral de gap (%) → `gap_percentage` y umbral del pre-filtro |
| `risk` | stop loss (%) → `risk_prct` |
| `target` | take profit (%) → `target_prct`; omitir o `"eod"` = sin target |
| `ibs` | (opcional) señal además con IBS de la vela < `ibs` (0–1) |
| `timeframe` | timeframe de las velas que recibe la estrategia. Prioridad: `TF=`/`--timeframe` > `[[run]].timeframe` > `[execution].timeframe` |

**Timeframe actual: 15min.** Las estrategias reciben velas de 15 minutos. Los datos de 1 minuto
solo se usan para:
- el contexto de cada trade (`premarket_high`/`low`, `hod`/`lod` y la hora exacta del HOD y del
  premarket high);
- las estadísticas diarias del pre-filtro (cierre previo y gap). Ahí solo eligen qué tickers
  mirar: con 1 minuto salen los mismos candidatos o más, nunca menos.

**Timeframes disponibles:** los que estén en disco. Ahora `1min` y `15min`; otros se generan con
`build_dataset.py --timeframes`.

### Modos: un día, backtest, diario

| Modo | Comando | Días | Resultado |
|---|---|---|---|
| **Un día** | `make py-broker-day DATE=2026-11-19 [TICKER=…] [TF=…] [PB_STRATEGY=…] [PLOT=1]` | ese día | `results/day/<estr>_py_broker/<params>/<tf>/<fecha>[_TICKER][_<tag>]_py_broker.parquet` |
| **Backtest** | `.venv/bin/python -m strategies.small_caps.py_broker.backtest_py_broker [--strategy …] [--timeframe …] [--phase …]` | los periodos de `config/walk_forward.toml` | ver sección 7b |
| **Diario** | `make holdout-update` | holdouts atrasados de `config/daily_py_broker.toml` | reescribe el holdout entero (sección 8) |

- **Validación:** el config se valida al empezar (estrategia o timeframe desconocidos, falta
  `gap` o `risk`).
- **Días válidos:** los que tienen fichero descargado y día previo. El primer día del dataset no
  tiene `previous_day_close`.
- **Progreso:** el backtest muestra el paso en curso (1/3 estadísticas, 2/3 candidatos,
  3/3 pybroker día a día) y una barra que se actualiza cada 5 % o cada 15 s.
- **Estadísticas** que se imprimen y guardan por periodo: `trades`, `days_with_trades`,
  `win_rate` (%), `avg_ret_prct`, `median_ret_prct`, `sum_ret_prct`, `profit_factor`
  (suma de `ret_prct` ganadores / pérdidas) y `max_MAE`.

---

## 7b. Backtest: desarrollo (walk-forward IS / OOS) + holdout

**Los datos no se separan ni se copian.** La división vive solo en `config/walk_forward.toml`,
con fechas de inicio y fin. El backtest busca en el dataset los días de cada periodo y aplica
las estrategias.

```
2021-12 ─────────── DESARROLLO (3 años) ───────────── 2024-11 │ ─────── HOLDOUT (~2 años) ─────── hoy
  W01  IS ████████████ OOS ██████                             │
  W02        IS ████████████ OOS ██████                       │   fuera de muestra final:
  W03              IS ████████████ OOS ██████                 │   solo para comprobar si la
  W04                    IS ████████████ OOS ██████           │   estrategia ya optimizada se mantiene
```

| Zona | Fechas | Uso |
|---|---|---|
| **Desarrollo** | 2021-12-01 → 2024-11-30 | probar y optimizar con ventanas walk-forward |
| **Holdout** | 2024-12-01 → último día descargado | validar una sola vez la versión final; **no** se usa para optimizar |

Ventanas de la zona de desarrollo (12 meses IS + 6 meses OOS, deslizando 6 meses):

| Ventana | IS | OOS |
|---|---|---|
| W01 | 2021-12-01 → 2022-11-30 | 2022-12-01 → 2023-05-31 |
| W02 | 2022-06-01 → 2023-05-31 | 2023-06-01 → 2023-11-30 |
| W03 | 2022-12-01 → 2023-11-30 | 2023-12-01 → 2024-05-31 |
| W04 | 2023-06-01 → 2024-05-31 | 2024-06-01 → 2024-11-30 |

- **Inicio:** el 2021-12-01, primer mes completo con datos (empiezan el 2021-11-22).
- **Solapes:** los OOS de las ventanas no se solapan y cubren de forma continua
  2022-12 → 2024-11. Los IS sí se solapan 6 meses, como corresponde a una ventana deslizante.
- **El holdout crece:** sin `end`, llega hasta el último día descargado, así que crece cada día.

```toml
# config/walk_forward.toml (se puede editar a mano)
[development]
start = 2021-12-01
end   = 2024-11-30

[holdout]
start = 2024-12-01        # sin end = hasta el último día descargado

[[window]]
id = "W01"
is_start  = 2021-12-01
is_end    = 2022-11-30
oos_start = 2022-12-01
oos_end   = 2023-05-31
```
**Validación:**
- `is_start ≤ is_end < oos_start ≤ oos_end`;
- cada ventana queda **dentro** del desarrollo;
- el holdout empieza **después** del fin del desarrollo;
- los `id` no se repiten.

**Generar otro plan** (sobrescribe el fichero):
```bash
make walk-forward-windows START=2021-12-01                          # 3 años, 12 / 6 / 6
make walk-forward-windows START=2021-12-01 DEV=3 IS=6 OOS=3 STEP=3  # otro esquema
```

**Correr el backtest:**
```bash
BT=".venv/bin/python -m strategies.small_caps.py_broker.backtest_py_broker"
$BT                                             # completo: IS + OOS de todas las ventanas + holdout
$BT --phase both                                # solo desarrollo: IS + OOS
$BT --phase is                                  # solo IS
$BT --phase both --windows W03 W04 --timeframe 15min
$BT --strategy vertical_spike_hod_py_broker --timeframe 15min   # una estrategia en un timeframe
$BT --phase holdout                             # solo el fuera de muestra final
```
- **`--strategy`:** una o varias estrategias py_broker, con los params de su `[[run]]`. Por
  defecto, todas.
- **`--timeframe`:** timeframe de las velas para todas las combinaciones (`1min`, `15min`...). Por
  defecto, el de cada `[[run]]`. Los resultados de cada timeframe van en su propia carpeta
  (`…/<params>/<tf>/`) y en filas separadas del summary, así que no se pisan.

**Resultados:**
- **Trades:** uno por periodo y combinación en `results/backtest/<estr>_py_broker/<params>/<tf>/`,
  por ejemplo `W01_IS_2021-12-01_2022-11-30_py_broker.parquet` y `HOLDOUT_py_broker.parquet`
  (con `_<tag>` antes de `_py_broker` si la spec tiene `file_tag`).
- **Estadísticas:** `results/backtest/summary.parquet`, **una fila por (ventana, fase, combinación)**.
  Columnas: `window, phase, start, end, trading_days, strategy, params, timeframe` + las métricas.
  Los periodos se miden por separado, nunca como un todo.
- **Fases por separado:** si se corre `--phase is` y después `--phase oos` u `holdout`, el summary
  conserva todas. Volver a correr un periodo reemplaza sus filas.

**Cálculo:** las estrategias son intradía y no guardan estado entre días, así que cada día se
calcula **una sola vez** aunque pertenezca a varios periodos (los IS se solapan). Luego los trades
se reparten por periodo según su fecha.

**Pendiente:** ahora cada combinación del config se mide en IS y OOS. Falta definir la
optimización en el desarrollo: elegir en el IS de cada ventana la mejor combinación (y con qué
criterio) y evaluarla en su OOS. Después, la versión final se valida en el holdout.

---

## 7c. Motor pybroker (`py_broker/`)

Todas las estrategias de small caps corren con pybroker (sección 6): la simulación se hace sobre
**un DataFrame con todos los candidatos del día**.

- **Ejecución:** la señal se decide al close de una vela y la orden se llena al **open de la
  vela siguiente** (entradas y salidas). Stop y target saltan por **toque** de high/low
  (`STOPS=touch`, por defecto). Con `STOPS=intrabar` se usan los stops nativos de pybroker, que
  llenan al precio del stop dentro de la vela.
- **1 acción por trade** y premarket incluido (salvo `gap_and_crap`, que entra a las 09:30).
- **Excepción, tickers ilíquidos:** si después de la última vela mantenida no hay ninguna vela,
  la salida es al **close** de esa vela (`exit_on_last_bar` de pybroker). Pasa en ~6 % de los
  trades; se mantiene así a propósito para poder tomar señales desde las 04:00.
- **Columnas:** las de análisis de la sección 6 (con `premarket_high_time`, `hod_time`... en
  1 minuto) más las `pb_*`:

| Columna | Descripción |
|---|---|
| `stop_mode` | `touch` / `intrabar` |
| `pb_trade_id`, `pb_type`, `pb_shares` | id del trade en pybroker, `long`/`short`, acciones (1) |
| `pb_entry`, `pb_exit` | precios según pybroker (= `entry_price` / `exit_price`) |
| `pb_pnl`, `pb_return_pct` | P&L en $ y en % según pybroker |
| `pb_agg_pnl` | P&L acumulado del portafolio de pybroker **del día** |
| `pb_bars`, `pb_pnl_per_bar` | velas mantenidas y P&L por vela |
| `pb_stop` | `loss`/`profit` si cerró un stop nativo (solo `intrabar`) |
| `pb_mae`, `pb_mfe` | MAE/MFE de pybroker en $ por acción (escala distinta a `MAE`/`MFE`) |

**Comandos:**
```bash
# un día / un ticker-día con gráfico (entrada, stop, target y salida)
make py-broker-day DATE=2026-11-19
make py-broker-day DATE=2026-11-19 TICKER=ABCD PLOT=1
# backtest walk-forward (sección 7b), ~4 min
.venv/bin/python -m strategies.small_caps.py_broker.backtest_py_broker [--phase is] [--stops intrabar]
```

- **Resultados:** `results/day/<estr>_py_broker/...` y
  `results/backtest/<estr>_py_broker/<params>/<tf>/<periodo>[_intrabar][_<tag>]_py_broker.parquet`;
  sus stats por periodo van a `results/backtest/summary.parquet` con `strategy = <estr>_py_broker`.
- **Historia:** el 2026-11-21 pybroker dio exactamente los mismos trades que el motor propio
  anterior (38,718 trades, 0 diferencias); el motor propio se eliminó el 2026-11-28.

---

## 7c2. ORB: Opening Range Breakout (`strategies/futures/`)

Estrategia pensada para futuros, que opera **un solo activo** pasado por parámetro. Todavía no hay
datos de futuros: el plan de Massive devuelve 403 en `us_futures_*`. Mientras tanto se usa
cualquier ticker de los datos de acciones, por ejemplo **TQQQ**. Siempre trabaja con velas de
**1 minuto**, así el rango se mide con la duración que se pida.

**Reglas** (sin lookahead, 1 acción; el sizing lo hace `make equity` o el dashboard):

| | |
|---|---|
| Rango | high / low de las velas de 1 min entre `RANGE_START` (09:30 ET) y `RANGE_START + N`. N = `5min`, `10min`, `15min`, `30min` o `1h`. |
| Señal | la primera vela de 1 min posterior al rango que **cierra** por encima del high (long) o por debajo del low (short). |
| Entrada | al **open de la vela siguiente**. Long y short, **un solo trade por día**: el primero que salte. |
| Última entrada | no se abren trades desde `LAST_ENTRY` (**13:00 ET**): la vela de entrada debe empezar antes. Una ruptura posterior no opera. |
| Stop | el **otro extremo del rango** (low si long, high si short). Salta cuando el low o high de una vela lo **toca**, la de entrada incluida. Salida al open de la vela siguiente. |
| Target | ninguno. |
| Cierre | al open de la vela de `CLOSE_TIME` (15:59 ET). En los días de cierre anticipado de la bolsa de EE. UU. (3 jul, viernes tras Acción de Gracias, 24 dic) es a las 12:59. |

Sin ruptura antes del cierre no hay trade ese día.

**Comandos:**
```bash
make orb TICKER=TQQQ                                   # los 5 rangos, IS + OOS + holdout
make orb TICKER=TQQQ RANGES="5min 15min 1h" PHASE=holdout
make orb TICKER=ES RANGE_START=09:30 CLOSE_TIME=15:59  # futuros (cuando haya datos)
# equivalente sin make
.venv/bin/python -m strategies.futures.orb_py_broker --ticker TQQQ --range 15min 30min
# cuenta simulada sobre el ORB
make equity EQUITY=25000 RISK_PCT=1 PB_STRATEGY=orb_py_broker PARAMS=TQQQ_range15min PERIOD=HOLDOUT
```

- **Periodos:** los mismos del plan walk-forward (`config/walk_forward.toml`).
- **Ejecución:** cada rango es un único backtest de pybroker sobre todos los días. Los rangos
  corren en paralelo.
- **Resultados:** en la carpeta de la familia **futures**, no en la de small caps:
  `strategies/futures/results/backtest/orb_py_broker/<TICKER>_range<N>/1min/<periodo>_py_broker.parquet`,
  más filas en `strategies/futures/results/backtest/summary.parquet`. La cuenta simulada de
  `make equity` va a `strategies/futures/results/equity/`.
- **Dashboard y API:** como usan el mismo formato, el ORB aparece solo en el dashboard y en la
  API, con estrategia `orb_py_broker` y params `TQQQ_range15min`.
- **`make equity`:** descubre las combinaciones de las estrategias que no están en el config de
  small caps leyendo esas carpetas.
- **Columnas:** las de siempre (`OUTPUT_SCHEMA`, con `premarket_high`, `hod`... en 1 minuto),
  más:

| Columna | Descripción |
|---|---|
| `range_minutes` | duración del rango (5, 10, 15, 30, 60) |
| `range_high`, `range_low` | extremos del rango |
| `range_size_pct` | tamaño del rango: high / low − 1, en % |
| `signal_time` | inicio de la vela que cerró fuera del rango (la entrada es la siguiente) |
| `risk_prct` | distancia real entrada → stop en %: cambia por trade porque depende del rango |
| `gap_from_prev_day` | entrada / cierre regular del día anterior − 1, en % (`gap_percentage` = null) |

Limitación: las comisiones del simulador de cuenta son las de acciones de IBKR (por acción).
Para futuros habrá que añadir comisión por contrato y multiplicador.

---

## 7c3. Noise band: banda de ruido alrededor del open (`strategies/futures/`)

Momentum intradía, basado en Zarattini, Aziz y Barbon, *"Beat the Market: An Effective Intraday
Momentum Strategy"*. Lo que el precio se mueve dentro de su movimiento habitual desde el open es
ruido; salir de esa banda es momentum. Igual que el ORB, opera **un activo pasado por parámetro**
(TQQQ mientras no haya futuros), con velas de **1 minuto** y 1 acción.

**Banda de cada minuto**

Para cada minuto *t* de 09:30 a 15:59:
- `move_d(t) = |close(t) / open(09:30) − 1|` de cada día *d*.
- `σ(t)` = media de `move(t)` de los **14 días anteriores** con datos (`LOOKBACK`). El día actual
  no entra.
- **Gap overnight:** la banda arranca en el cierre de ayer.
  - superior = `max(open, cierre previo) × (1 + σ(t))`
  - inferior = `min(open, cierre previo) × (1 − σ(t))`
- **Primer día operable:** hacen falta **14 días previos con datos**, así que el primer trade es
  como pronto el día 15 del histórico.

**Reglas** (por defecto; entre paréntesis, la variante del paper):

| | |
|---|---|
| Checks | cada 30 min desde las **10:00** hasta las **15:30**. El check de HH:MM mira la vela que termina a HH:MM. |
| Entrada (`ENTRY=touch`) | si el **high toca** la banda superior → **long**; si el **low toca** la inferior → **short**. Si toca las dos, no hay señal. Entrada al **open de la vela siguiente**. (`ENTRY=close`: con el close.) |
| Salida (`EXIT=minute`) | **en cada minuto, por toque**, cuando el precio vuelve dentro de la banda o cruza el VWAP. Long: `low ≤ max(banda superior, VWAP)`. Short: `high ≥ min(banda inferior, VWAP)`. Cuenta la vela de entrada. Salida al open de la vela siguiente. (`EXIT=check`: solo en los checks y con el close.) |
| VWAP | el de la sesión desde 09:30 hasta la vela **anterior**, ya conocido al empezar la vela. |
| Re-entrada | sí: tras cerrar, cualquier check posterior puede abrir otro trade, en cualquier sentido. Nunca hay más de un trade abierto a la vez. |
| Hora límite de entrada | ninguna (último check 15:30). |
| Cierre | siempre plano al cierre: open de la vela de las 15:59 (12:59 en días de cierre anticipado). |

**Comandos:**
```bash
make noise-band TICKER=TQQQ                              # lookback 14, touch / minute
make noise-band TICKER=TQQQ LOOKBACK="10 14 20" PHASE=holdout
make noise-band TICKER=TQQQ ENTRY=close EXIT=check       # reglas del paper
# más opciones (horas de los checks, cada cuántos minutos, cierre):
.venv/bin/python -m strategies.futures.noise_band_py_broker --help
```

**Resultados**

- **Ruta:**
  `strategies/futures/results/backtest/noise_band_py_broker/<TICKER>_lb<N>[_entryclose][_exitcheck]/1min/<periodo>_py_broker.parquet`,
  más filas en `strategies/futures/results/backtest/summary.parquet`. Aparecen solos en la API
  y en el dashboard.
- **`exit_reason`:** `band` (volvió dentro de la banda), `vwap` (cruzó el VWAP) o `eod`.
- **`stop_loss_price`:** el stop inicial, es decir max/min de banda y VWAP en la vela de entrada.
  Suele estar muy cerca de la entrada. Por eso, con sizing por riesgo, el tamaño queda casi
  siempre limitado por el buying power: prácticamente es exposición total de la cuenta.
- **Columnas extra:**

| Columna | Descripción |
|---|---|
| `lookback_days` | días de la media |
| `sigma_pct` | σ del minuto de la señal (%) |
| `upper_band`, `lower_band` | bandas en la vela de la señal |
| `day_open` | open de las 09:30 |
| `vwap_at_entry` | VWAP al entrar |
| `signal_time` | vela del check que dio la señal |
| `exit_stop` | nivel (banda o VWAP) que cerró el trade |
| `entry_mode`, `exit_mode` | variante de reglas usada |

---

## 7c4. ORB overnight (`strategies/futures/`)

Es el ORB (7c2) aplicado a la **sesión overnight**: el rango empieza a las **16:00** y la posición
se cierra a las **03:00** del día siguiente, en la apertura de Europa. Está pensada para futuros.
Con tickers de acciones (TQQQ) se puede correr, pero **no hay velas entre las 20:00 y las 04:00**:
la salida de las 03:00 se hace al open de las 04:00, la primera vela disponible.

**Reglas** (sesión del día D):

| | |
|---|---|
| Rango | high / low de las velas de 1 min entre `RANGE_START` (16:00) y `RANGE_START + N`. N = `5min`, `10min`, `15min`, `30min` o `1h`. |
| Señal y entrada | la primera vela posterior al rango que **cierra** por encima del high (long) o por debajo del low (short). Entrada al open de la vela siguiente. **Un trade por sesión.** |
| Stop | el otro extremo del rango, por **toque**. Cuenta la vela de entrada. Salida al open de la vela siguiente. Sin target. |
| Última entrada | sin límite por defecto. Con `LAST_ENTRY=01:00`, una hora anterior a `RANGE_START` se entiende del día siguiente. |
| Cierre | al open de la **primera vela desde `CLOSE_TIME` (03:00) del día hábil siguiente**. Si no hay velas en las 24 h siguientes (festivo), la sesión no se opera. |
| Viernes | la sesión del viernes **no se opera**, para no mantener posiciones el fin de semana. Con `WEEKEND=1` se opera y cierra el lunes a las 03:00. |

**Comandos:**
```bash
make overnight-orb TICKER=TQQQ                        # los 5 rangos
make overnight-orb TICKER=TQQQ RANGES="15min 1h" LAST_ENTRY=01:00 PHASE=holdout
make overnight-orb TICKER=NQ WEEKEND=1                # futuros, cuando haya datos y su cargador
```

**Resultados**

- **Ruta:**
  `strategies/futures/results/backtest/overnight_orb_py_broker/<TICKER>_range<N>[_weekend]/1min/<periodo>_py_broker.parquet`.
  Aparecen solos en la API y el dashboard.
- **`date`:** es la **fecha de la sesión** (el día del rango de las 16:00), aunque la entrada sea
  de madrugada.
- **`previous_day_close`:** el cierre de la sesión regular de ese día, es decir, la última vela
  antes de las 16:00. `gap_from_prev_day` es la entrada respecto a ese cierre.
- **Columnas extra:** las del ORB (`range_minutes`, `range_high`, `range_low`,
  `range_size_pct`, `signal_time`) más `session_end`, la hora real del cierre forzado.

**Datos:** hoy se leen los ficheros de 1 minuto de acciones (`data/us_stocks_sip`). Para futuros
hará falta un cargador de su dataset, con las mismas columnas: `ticker`, `window_start` en hora de
Nueva York y OHLCV.

---

## 7c5. Mean reversion en big caps (`strategies/big_caps/`)

`strategies/big_caps/mean_reversion_py_broker.py`, parámetros en `config/big_caps_strategies.toml`.
Reglas completas en el docstring del módulo; en resumen:

| | Short | Long |
|---|---|---|
| Condición del día | \|gap\| ≥ `gap` % (open 09:30 vs cierre previo) y día anterior **verde** | \|gap\| ≥ `gap` % y día anterior **rojo** |
| Universo | cierre previo ≥ `min_price` (volumen mínimo `min_dollar_volume` desactivado por ahora) | igual |
| Velas | timeframe del config (3min), solo desde 09:30 | igual |
| Patrón | higher low: vela con low > low de la vela anterior (el último) | lower high: vela con high < high de la vela anterior (el último) |
| Señal | el **low** de una vela toca por debajo del low del HL (ruptura por toque) | el **high** de una vela supera el high del LH |
| Anulación | un high > high de la vela de 09:30 antes de la señal | un low < low de la vela de 09:30 |
| Entrada | open de la vela siguiente | igual |
| Stop | entrada + `atr_factor` × ATR(5 velas; con premarket si aún no hay 5 desde 09:30), por toque | entrada − `atr_factor` × ATR(5) |
| Salida | stop, o open de la última vela antes de las 16:00 (15:57 con 3min) | igual |

- Un trade abierto a la vez por ticker; tras salir, otro HL/LH roto puede abrir otro.
- Estadísticas propias: `data/derived/big_caps_stats/` (open/close/high/low y volumen $ de la
  sesión regular por ticker-día; `python -m strategies.big_caps.daily_stats`). Se calculan solas.
- Resultados en `strategies/big_caps/results/` (backtest y `day/`), con columnas extra:
  `prev_day_color`, `prev_day_open`, `open_gap_pct`, `open_bar_high/low`, `pivot_level`,
  `pivot_time`, `signal_time`, `atr`, `atr_factor`.
- Gráfico de un ticker-día con sus trades: `make mean-reversion-chart TICKER=AAPL DATE=2026-11-24 TF=3min`
  (`--plot`; HTML en `charts/mean_reversion_<TICKER>_<fecha>_<tf>.html`). Varias combinaciones
  (`atr_factor`) salen en el mismo gráfico, cada trade activable desde la leyenda; `ATR=1.5` elige una.
- No está en la automatización diaria: para añadirla, un `[[job]]` en `config/daily_py_broker.toml`.

## 7d. Cuenta, curva de equity y stats

`equity_py_broker.py` toma los trades de 1 acción del backtest py_broker y simula una cuenta.
No vuelve a correr el backtest, así que probar otro capital o riesgo tarda segundos.

| Regla | Detalle |
|---|---|
| Tamaño | `acciones = floor(riesgo_$ / abs(stop − entrada))`: si salta el stop se pierde ≈ el riesgo |
| Riesgo | `RISK_PCT` (% de la base) o `RISK_USD` ($ fijos) |
| `SIZING=compound` | base = equity realizado al entrar (interés compuesto) |
| `SIZING=fixed` | base = capital inicial |
| Buying power | cuenta **cash** (1x): cada short reserva `acciones × entrada` + comisión. Solo se abre si hay cash; si no alcanza para todo, se abren las que alcanzan (`capped_by_bp`); si no alcanza para 1, se salta (`skip_reason`) |
| Orden | cronológico; a la misma hora, primero las salidas (liberan cash) y luego las entradas |
| Comisiones | IBKR Pro fixed, entrada y salida: 0.005 $/acción, mín. 1 $, máx. 1 % de la orden (`--commission-*`) |

**Stats** (todas desde el capital inicial; en pantalla por secciones si son 1-3 corridas):

| Sección | Métricas |
|---|---|
| Cuenta | capital, sizing, riesgo, fechas, años, días hábiles |
| Señales y ejecución | señales, trades, saltados por buying power / riesgo, recortados, días con trades, trades por día, máx. posiciones abiertas, acciones y valor medio de la posición, riesgo medio |
| Rendimiento | equity final, P&L neto y bruto, comisiones, retorno total, CAGR, volatilidad anual, mejor/peor día y mes, % meses positivos, retorno por año |
| Riesgo | max drawdown $ y % (con fechas de pico y valle), drawdown más largo, ulcer index, Sharpe, Sortino, Calmar, recovery factor |
| Trades ($) | win rate, profit factor, payoff, expectancy, ganancia/pérdida media y máxima, rachas, R medio/mediano/total |
| Trades (%) | ret medio/mediano/suma, profit factor en %, MAE/MFE, duración, % entradas en premarket, salidas por motivo |

```bash
make equity EQUITY=25000 RISK_PCT=1                                   # todo, interés compuesto
make equity EQUITY=25000 RISK_USD=100 SIZING=fixed PB_STRATEGY=vertical_spike_py_broker \
     PARAMS=gap50_risk35_tp100 PERIOD=HOLDOUT PLOT=1                   # una corrida + gráfico
```

- **Periodos:** `W01_IS...`, `W01_OOS...`, `HOLDOUT` o `FULL` (todo el historial sin duplicados);
  cada uno arranca del capital inicial.
- **Resultados:** `results/equity/<estr>_py_broker/<params>/<tf>/<cuenta>/` con
  `<periodo>_py_broker.parquet` (trades con `shares`, `net_pnl_usd`, `r_multiple`,
  `equity_at_entry`...), `<periodo>_curve_py_broker.parquet` (curva) y, con `PLOT=1`, el HTML
  con curva y drawdown. Las stats van a `results/equity/summary.parquet`. `<cuenta>` es, por
  ejemplo, `eq25000_compound_risk1pct`.
- **Lo que no modela** (los resultados con interés compuesto salen inflados): límite de liquidez
  (volumen), liquidación T+1 de la cuenta cash, coste de borrow / disponibilidad para shortear,
  tasas SEC/FINRA, slippage.

---

## 7e. API para el dashboard

`api_py_broker.py` expone los trades y las stats en JSON (FastAPI). Lee los resultados de
**todas las familias de estrategias**: recorre `strategies/<familia>/results/backtest/` (small_caps,
futures...) con `strategies/results.py`. Una estrategia nueva de cualquier familia aparece sola
en la API y en el dashboard (agrupada por familia en el selector) si guarda sus trades con ese
formato. Los nombres de estrategia deben ser únicos entre familias. La cuenta (sección 7d) se
calcula **al vuelo** con los parámetros de cada petición; los trades se cachean y se recargan
solos si se rehace el backtest. Los parámetros de la estrategia (gap / risk / target / timeframe /
stops) solo pueden ser combinaciones que ya tienen backtest (ver `/catalog`).

| Endpoint (GET) | Devuelve |
|---|---|
| `/health` | estado |
| `/catalog` | combinaciones con backtest de **todas las familias** (`family`, estrategia, params, timeframe, stops, periodos) y secciones de stats |
| `/files` | **todos los ficheros de trades que existen**, en cualquier familia. Cada fila trae familia, estrategia, params, timeframe, stops, periodo, ruta, tamaño, nº de trades, `trades_url` (para leerlo con `/trades`) y `download_url`. Filtros: `family`, `strategy`, `params`, `timeframe`, `stops`, `period` |
| `/files/download` | descarga un fichero de `/files` (`path`, `format=parquet\|csv`). Solo sirve ficheros de trades de `strategies/*/results/backtest` |
| `/backtest/summary` | stats por periodo de 1 acción, uniendo el `summary.parquet` de todas las familias (columna `family`); filtros `strategy`, `params`, `timeframe`, `phase` |
| `/trades` | trades de 1 acción; filtros `ticker`, `date_from`, `date_to`, `exit_reason`; `sort`, `desc`, `limit`, `offset` |
| `/equity` | stats completas, equity diario (`daily`), curva (con `drawdown_pct`, reducida a `curve_points`) y trades con tamaño si `include_trades=true` (filtros `trade_ticker`, `trade_status`, `trade_exit_reason`). Con `benchmark=IWM` (por defecto; vacío = sin comparar) añade el buy & hold y `comparison` (correlación, beta, alpha, exceso, % meses mejor). Parámetros: `strategy, params, timeframe, period, stops, initial_equity, risk_pct \| risk_usd, sizing, commission_*, date_from, date_to`. Filtros de universo (se aplican ANTES de simular, también en `/equity/sweep`): `price_min`/`price_max` sobre `entry_price` ($) y `gap_min`/`gap_max` sobre `gap_from_prev_day` (gap de la entrada vs cierre previo, %); ambos se conocen al entrar |
| `/equity/sweep` | stats para varios riesgos: `?risk_pct=0.5&risk_pct=1&risk_pct=2` |
| `/analysis` | análisis profundo con los mismos parámetros que `/equity` (`benchmark` por defecto SPY, `window` = días de las métricas móviles, 63): P&L y retorno por día / mes / año, estacionalidad, desglose de trades (hora, sesión, día de la semana, mes, precio, gap, volumen, salida), mejores/peores tickers, concentración del P&L, distribución de R y de retornos diarios, peores drawdowns, correlación/beta/Sharpe móviles, dispersión diaria vs benchmark y retorno según el régimen del benchmark en el mes |
| `/portfolio` | varias estrategias (`combo=strategy\|params\|timeframe\|stops`, repetible, hasta 8) con la misma cuenta: curvas, stats, cartera combinada (suma diaria de subcuentas) y matriz de correlación con el benchmark. `allocation=split` reparte el capital; `full` da todo el capital a cada una. Las subcuentas no comparten buying power |
| `/benchmark` | buy & hold de un símbolo (`symbol`, `start`, `end`, `initial_equity`): equity diario + stats |
| `/bars` | velas de un ticker-día y, con `strategy` + `params`, sus trades (para dibujarlos); `trades_timeframe` permite ver velas de 1min con los trades del backtest de 15min |

**En Docker** (servicio `api` de `docker-compose.yml`):
```bash
make api-docker-up          # construye y levanta → http://127.0.0.1:8010/docs
make api-docker-logs
make api-docker-down
API_PORT=8020 make api-docker-up    # otro puerto en el host
```
- Usa la misma imagen que `jobs` y monta el proyecto **en solo lectura** (no carga `.env`).
- Publicado solo en `127.0.0.1` (puerto 8010 del host; el 8000 lo usa `backtester_api`), sin
  autenticación y con CORS abierto para el dashboard.
- Healthcheck sobre `/health` y `restart: unless-stopped`.
- El código está montado: tras cambiar la API basta con `docker compose restart api`; si cambian
  las dependencias, `make api-docker-up` reconstruye la imagen.

**En local:** `make api` (puerto 8000 por defecto).

Ejemplo:
```
http://127.0.0.1:8010/equity?strategy=vertical_spike_py_broker&params=gap50_risk35_tp100&period=HOLDOUT&initial_equity=25000&risk_pct=1&sizing=fixed
```

**Buy & hold:** compra el símbolo al cierre de la sesión regular del primer día del periodo
(`rth_close` de `daily_stats`) con todo el capital, en acciones enteras y con la comisión de
entrada, y lo mantiene. Es retorno de precio: no incluye dividendos.

---

## 7f. Dashboard (`dashboard/`)

Frontend en **React + Vite + TypeScript**, en una carpeta aparte con su propio `package.json`,
`Dockerfile` y README: no comparte código con la API ni con el backtest. Los gráficos usan
**TradingView lightweight-charts**.

- **Parámetros** (panel izquierdo): estrategia, params, timeframe, stops, periodo y fechas;
  capital, riesgo (% o $) y sizing; comisiones; símbolo de buy & hold. Cada cambio se recalcula
  al momento y queda en el hash de la URL.
- **Filtros de universo:** precio de entrada y gap de entrada (mín/máx). Se aplican antes de
  simular la cuenta, así que afectan a stats, curvas y tablas.
- **Pestañas:**
  - **Resumen:** KPIs con el valor del buy & hold, curva de equity frente al buy & hold (lineal o
    log) con el drawdown debajo, tabla de comparación y todas las stats con tooltips.
  - **Calendario:** P&L por año (frente al B&H), mapa de calor de retornos mensuales (%, $,
    exceso frente al B&H o el propio B&H), calendario de P&L diario, estacionalidad,
    distribución de retornos diarios y mejores/peores días.
  - **Desglose:** métricas de los trades por hora, sesión, día de la semana, mes, precio, gap,
    volumen y tipo de salida (P&L $, R total/medio, ret. %, win rate, PF); distribución de R;
    concentración del P&L (cuánto aportan los mejores trades); mejores y peores tickers.
  - **Riesgo y mercado:** correlación, beta, alpha y meses mejores que el B&H (SPY por defecto);
    correlación/beta/Sharpe/retorno móviles (21/63/126/252 días); dispersión de retornos diarios
    con la recta de regresión; retorno según si el mercado sube, baja o va lateral; peores drawdowns.
  - **Comparar:** varias estrategias con la misma cuenta, cartera combinada y B&H (retorno,
    equity y drawdown), stats lado a lado y matriz de correlación.
  - **Trades:** la tabla de trades.
- **Tabla de trades:**
  - todas las columnas, con un tooltip que explica cada cabecera;
  - orden, paginación y filtros por ticker, estado y motivo de salida;
  - click en una fila → gráfico del día en 1min o 15min: velas, volumen, entrada, salida,
    stop loss, take profit y umbral de gap.
- **Tema:** claro u oscuro (sigue al sistema y tiene botón).

```bash
make dashboard-docker-up     # http://127.0.0.1:8011 (nginx; /api/* → contenedor api)
make dashboard-docker-down
make dashboard-dev           # Vite en :5173 con recarga; /api → 127.0.0.1:8010
```

---

## 8. Ejecución diaria automática: cron y Docker + Ofelia

El job diario es `make daily-run`:
1. `make daily` descarga los días ya publicados de los últimos 7 días que falten. Un lunes
   recoge el viernes, y un día que no se ejecutó se recupera en la siguiente ejecución.
2. `make holdout-update` pone al día los holdouts **pybroker** listados en `config/daily_py_broker.toml` (`strategies/holdout_update_py_broker.py`):
   - small caps: `vertical_spike_py_broker` y `gap_and_crap_py_broker` con las combinaciones de
     `config/small_caps_strategies.toml`;
   - futures: `orb_py_broker` (TQQQ, todos los rangos) y `noise_band_py_broker` (TQQQ, lookback 14).

   Para cada job mira la fila `HOLDOUT` de su summary: si termina antes del último día descargado
   (o no existe), relanza el script con `--phase holdout`, que recalcula el holdout **entero** y
   reescribe `HOLDOUT_py_broker.parquet` y su fila del summary (las ventanas IS/OOS no se tocan).
   Si está al día no corre nada. `make holdout-update DRY=1` dice qué está atrasado sin correr;
   `FORCE=1` relanza todos. Para añadir una estrategia a la automatización, añade un `[[job]]`.

**Calendario:** el job se ejecuta **cada hora de 12:30 a 18:30, de martes a sábado** (hora NY).
- Martes a sábado, porque se procesa el día hábil anterior (lunes a viernes).
- Cada hora, por si Massive publica el fichero tarde.
- Las ejecuciones sin nada nuevo no hacen nada.

> Usa **solo una** de las dos opciones siguientes (cron local **o** Docker), para no ejecutar
> el job dos veces.

### Opción A: cron local
```cron
# crontab -e
30 12-18 * * 2-6 cd /ruta/a/stock_market_dataset && /usr/bin/make daily-run >> /ruta/a/stock_market_dataset/logs/cron.log 2>&1
```
La zona horaria del sistema es `America/Toronto`, equivalente a Nueva York.
Comandos útiles: `crontab -l` (ver), `crontab -e` (editar), `crontab -r` (borrar todo).

### Opción B: Docker (4 contenedores: `jobs` + `ofelia` + `api` + `dashboard`)
Es el mismo patrón que `scanner` y `backtester_api`:

| Servicio | Imagen | Función |
|---|---|---|
| `jobs` | `Dockerfile` (python:3.12-slim + make + requirements) | contenedor inactivo (`sleep infinity`) donde se ejecutan los jobs; monta el proyecto en `/app` |
| `ofelia` | `mcuadros/ofelia` | scheduler; lee las *labels* de `jobs` y ejecuta `make daily-run` dentro de él (`job-exec`) |
| `api` | la misma que `jobs` | API del dashboard (sección 7e) en `127.0.0.1:8010`, proyecto montado en solo lectura |
| `dashboard` | `dashboard/Dockerfile` (build de Node + nginx) | dashboard (sección 7f) en `127.0.0.1:8011`; nginx pasa `/api/*` a `api` |

Configuración relevante (`docker-compose.yml`):
- **`jobs`:**
  - `env_file: .env` (credenciales) y `TZ: America/New_York`.
  - `volumes: .:/app`: código, datos, config y resultados se comparten con el host. Un cambio
    en el código o en el config se aplica sin reconstruir la imagen.
  - `user: HOST_UID:HOST_GID`: los ficheros se crean con tu usuario, no como root. Se pueden
    cambiar con las variables `HOST_UID` / `HOST_GID`.
  - Labels de Ofelia:
    ```yaml
    ofelia.job-exec.daily-run.schedule: "0 30 12-18 * * 2-6"   # Ofelia: con segundos
    ofelia.job-exec.daily-run.command: make daily-run
    ofelia.job-exec.daily-run.no-overlap: "true"              # no lanza otra si sigue corriendo
    ofelia.job-exec.daily-run.save-folder: /logs
    ```
- **`ofelia`:**
  - Monta `/var/run/docker.sock` (solo lectura) para ejecutar comandos dentro de `jobs`.
  - Solo atiende contenedores del proyecto `stock-market-dataset`.
  - Guarda la salida de cada ejecución en `logs/ofelia/`.

Comandos:
```bash
make docker-up                                   # = docker compose up -d --build
make docker-logs                                 # logs del scheduler
docker compose exec jobs make py-broker-day DATE=2026-11-19    # cualquier target, a mano
docker compose exec jobs make day DATE=2026-11-19
make docker-shell                                # shell dentro de jobs
make docker-down
```
Si se añaden dependencias a `requirements.txt`, hay que reconstruir con `make docker-up`.

---

## 9. Logs

| Fichero | Contenido |
|---|---|
| `logs/full.log` | progreso de `make full` (`[n/total] fecha: OK … / ERROR …`) |
| `logs/daily.log` | descargas diarias, con cabecera `=== fecha hora daily ===` |
| `logs/strategies.log` | ejecuciones de estrategias y resúmenes |
| `logs/cron.log` | salida completa del cron (opción A) |
| `logs/ofelia/` | salida de cada ejecución de Ofelia (opción B) |

Errores: los targets usan `pipefail`, así que un fallo se propaga aunque la salida pase por
`tee`. Los días que fallan se listan al final de cada ejecución; basta con volver a ejecutar.

---

## 10. Limitaciones conocidas y pendientes

- **Splits no ajustados:** los flat files no están ajustados. Tras un reverse split, el cierre
  previo queda en otra escala y aparecen gaps falsos (por ejemplo, SPWR +3,499 %). Pendiente:
  ajustar con la API de splits de Massive o excluir esos días.
- **El cierre previo no es el oficial:** es el close de la última vela antes de las 16:00, no el
  de la subasta de cierre. Opción: usar los flat files diarios (`us_stocks_sip/day_aggs_v1`).
- **Warrants y units:** no se excluyen (`…W`, `…U`, `…WS`).
- **Volumen mínimo:** los pre-filtros no exigen volumen mínimo; entran tickers ilíquidos.
- **Precio en `find_spikers`:** el rango de precio se aplica al close máximo del día. Un ticker
  que cruza el umbral a $15 y luego sube a $25 queda excluido.
- **Ejecución al open siguiente:** la salida puede ser peor que el stop (por ejemplo, stop del
  35 % → −40 %). Tenlo en cuenta al calcular el tamaño de posición.
- **Tickers ilíquidos:** sin vela después de la última mantenida, la salida es al close de esa
  vela (~6 % de los trades py_broker).
- **Sin slippage.** Las comisiones solo se aplican en la cuenta simulada (`make equity`).
- **Cuenta simulada:** no limita el tamaño por volumen ni modela T+1, borrow ni tasas
  regulatorias; con interés compuesto los resultados son optimistas.
- **Job diario pybroker = holdout entero:** `holdout-update` recalcula el holdout pybroker completo
  (no día a día) la primera vez que hay un día nuevo; tarda varios minutos.
- **Disco:** 1 min + 15 min durante 5 años ≈ 29 GB.

---

## 11. Recetas rápidas

```bash
# ¿Qué hay en S3 para un mes?
make list PERIOD=2026-11

# Descargar / rehacer un día concreto
make day DATE=2026-11-19
make day DATE=2026-11-19 FORCE=1

# Añadir el resample 5min a un rango ya descargado (sin volver a descargar)
.venv/bin/python build_dataset.py --start 2026-01-01 --end 2026-11-19 --timeframes 15min 5min

# Correr las estrategias del config para un día (todas o una, en 15min)
make py-broker-day DATE=2026-11-19
make py-broker-day DATE=2026-11-19 TF=15min PB_STRATEGY=vertical_spike_hod_py_broker

# Poner al día los holdouts pybroker (lo hace el cron) / ver qué está atrasado
make holdout-update
make holdout-update DRY=1

# Backtest completo (IS + OOS + holdout), o solo una parte
.venv/bin/python -m strategies.small_caps.py_broker.backtest_py_broker
.venv/bin/python -m strategies.small_caps.py_broker.backtest_py_broker --strategy vertical_spike_py_broker --timeframe 15min
.venv/bin/python -m strategies.small_caps.py_broker.backtest_py_broker --phase both

# Leer las estadísticas por periodo del backtest
.venv/bin/python -c "import polars as pl; print(pl.read_parquet('strategies/small_caps/results/backtest/summary.parquet'))"

# pybroker: un ticker-día con gráfico
make py-broker-day DATE=2026-11-19 TICKER=ABCD PLOT=1

# ORB sobre TQQQ: los 5 rangos (5min, 10min, 15min, 30min, 1h) o solo algunos
make orb TICKER=TQQQ
make orb TICKER=TQQQ RANGES="15min 1h" PHASE=holdout

# Cuenta simulada: 25k, 1 % de riesgo fijo, holdout de una combinación, con gráfico
make equity EQUITY=25000 RISK_PCT=1 SIZING=fixed PB_STRATEGY=vertical_spike_py_broker \
     PARAMS=gap50_risk35_tp100 PERIOD=HOLDOUT PLOT=1

# API del dashboard en Docker
make api-docker-up          # http://127.0.0.1:8010/docs
```
