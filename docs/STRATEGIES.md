# Estrategias

Cada estrategia se explica con sus reglas y con un **trade real** sacado del backtest (holdout,
2024-12 → 2026-11). Todas corren con [pybroker](https://www.pybroker.com).

En cada gráfico:

| Marca | Significado |
|---|---|
| franja naranja | vela de la **señal** (la decisión se toma a su cierre) |
| ▼ / ▲ azul | **entrada** short / long, al open de la vela siguiente |
| línea roja discontinua | **stop loss**, desde la entrada hasta la salida |
| línea verde discontinua | **take profit** (solo si existe y no es 0) |
| ✕ verde / rojo | **salida** con ganancia / pérdida |
| línea gris punteada | **umbral de gap** (`previous_day_close × (1 + gap/100)`) u otro nivel de referencia |
| línea morada | nivel propio de la estrategia (HOD, pivote, banda) |
| zona gris | premarket (04:00–09:30) |

Los gráficos se regeneran con `python -m docs.make_strategy_charts` (necesita el dataset y los
resultados del backtest en local, y `pip install -r requirements-docs.txt`).

## Índice

**Small caps** (`strategies/small_caps/py_broker/`, velas de 15 min)
1. [gap_and_crap](#1-gap_and_crap_py_broker--short-al-open-de-un-gap-up)
2. [vertical_spike](#2-vertical_spike_py_broker--short-tras-una-vela-que-cierra-sobre-el-gap)
3. [vertical_spike_hod](#3-vertical_spike_hod_py_broker--vertical_spike-con-stop-ligado-al-hod)
4. [vertical_spike_hod_ibs](#4-vertical_spike_hod_ibs_py_broker--vertical_spike_hod--ibs)
5. [candle_spike](#5-candle_spike_py_broker--short-tras-un-spike-en-una-sola-vela)

**Futures / ETFs** (`strategies/futures/`, velas de 1 min, de momento sobre TQQQ)
6. [orb](#6-orb_py_broker--opening-range-breakout)
7. [noise_band](#7-noise_band_py_broker--banda-de-ruido-alrededor-del-open)
8. [overnight_orb](#8-overnight_orb_py_broker--orb-de-la-sesión-overnight)

**Big caps** (`strategies/big_caps/`, velas de 3 min)
9. [mean_reversion](#9-mean_reversion_py_broker--mean-reversion-tras-un-gap)

---

## Principios comunes

1. **Sin lookahead.** La decisión se toma al **cierre** de una vela y la orden se llena al
   **open de la vela siguiente** (entradas y salidas).
2. **Stops por toque.** En un short, el stop salta cuando el **high** de una vela toca el nivel
   (el target, cuando el **low** toca el suyo; al revés en un long). La vela de entrada cuenta;
   si se tocan los dos en la misma vela, cuenta como stop. La salida es al open de la vela
   siguiente, así que puede ser peor que el precio del stop.
3. **1 acción por trade.** El tamaño de posición se calcula después, en la cuenta simulada
   (`make equity`).
4. **Un solo trade abierto a la vez por ticker.** Tras salir, una vela posterior con señal
   puede abrir otro (si la estrategia lo permite).
5. **Premarket incluido** en small caps (señales desde las 04:00), salvo `gap_and_crap`.
6. **Pre-filtro de precio** en small caps: 1–20 $ (`[filters]` de `config/small_caps_strategies.toml`).

> En un short, `target = 100` pone el take profit en **0 $**: nunca salta y en la práctica es
> como no tener target.

---

## 1. `gap_and_crap_py_broker` — short al open de un gap up

| Paso | Regla |
|---|---|
| Pre-filtro | `find_gappers`: close de la última vela premarket con gap ≥ X % sobre el cierre previo |
| Señal | close de la **última vela premarket** > `previous_day_close × (1 + gap/100)` |
| Entrada | short al **open de la vela de 09:30** (sin vela de 09:30, no hay trade) |
| Stop | `entry × (1 + risk/100)` |
| Take profit | `entry × (1 − target/100)`; sin target = hold hasta EOD |
| Salida forzada | EOD: open de la vela siguiente a la última antes de las 16:00 |
| Trades por día | 1 |

**Config:** `gap30_risk35_tpeod` (gap 30 %, stop 35 %, sin target) y `gap50_risk40_tp100`.

### Ejemplo: ASSX · 2026-11-23 · `gap30_risk35_tpeod`

![gap_and_crap ASSX](img/gap_and_crap.png)

| Concepto | Valor |
|---|---|
| Cierre previo | 5.30 |
| Umbral de gap (+30 %) | **6.89** |
| Vela de la señal (09:15, última premarket) | O 7.33 · H 7.92 · L 7.33 · **C 7.92** > 6.89 ✔ |
| Entrada short | 09:30 @ **7.84** |
| Stop loss | 7.84 × 1.35 = **10.584** |
| Take profit | — (salida EOD) |
| Salida | EOD 16:00 @ 6.52 |
| Resultado | **+16.84 %** (MAE 0.00 %, MFE 23.66 %) |

```bash
make py-broker-day DATE=2026-11-23 TICKER=ASSX TF=15min PB_STRATEGY=gap_and_crap_py_broker PLOT=1
```

---

## 2. `vertical_spike_py_broker` — short tras una vela que cierra sobre el gap

| Paso | Regla |
|---|---|
| Pre-filtro | `find_spikers`: alguna vela del día (premarket incluido) cerró con gap ≥ X % |
| Señal | una vela del día, **desde las 04:00**, cierra > `previous_day_close × (1 + gap/100)` |
| Entrada | short al **open de la vela siguiente**, si esa vela termina a más tardar a las 15:50 |
| Stop | `entry × (1 + risk/100)` |
| Take profit | `entry × (1 − target/100)` |
| Salida forzada | 15:50 como muy tarde (con 15 min: open de la vela de 15:45) |
| Trades por día | varios: tras cerrar un trade, otra vela con señal abre otro |

**Config:** `gap50_risk35_tp100` y `gap50_risk40_tp100`.

### Ejemplo: ALGS · 2026-11-25 · `gap50_risk35_tp100`

![vertical_spike ALGS](img/vertical_spike.png)

| Concepto | Valor |
|---|---|
| Cierre previo | 1.48 |
| Umbral de gap (+50 %) | **2.22** |
| Vela de la señal (10:00) | O 2.02 · H 2.78 · L 1.81 · **C 2.78** > 2.22 ✔ |
| Entrada short | 10:15 @ **2.78** |
| Stop loss | 2.78 × 1.35 = **3.753** |
| Take profit | 0 (target 100 %: no salta) |
| Salida | EOD 15:45 @ 2.289 |
| Resultado | **+17.66 %** (MAE 16.91 %, MFE 24.82 %) |

La vela de 10:15 sube hasta 3.25 (+16.9 % contra la posición), pero no llega al stop de 3.753.

```bash
make py-broker-day DATE=2026-11-25 TICKER=ALGS TF=15min PB_STRATEGY=vertical_spike_py_broker PLOT=1
```

---

## 3. `vertical_spike_hod_py_broker` — `vertical_spike` con stop ligado al HOD

Mismas reglas que `vertical_spike` (señal, entrada, target, salida 15:50, re-entradas). Solo
cambia el **stop**: el **más cercano** a la entrada de

- `entry × (1 + risk/100)` (35 %), y
- `HOD × 1.05` (HOD + 5 %), con **HOD** = high máximo del día desde las 04:00 **hasta la vela de
  la señal incluida** (sin lookahead); si la entrada es mayor, se usa la entrada.

Solo funciona con stops por toque (`STOPS=touch`). **Config propia:** `gap50_risk35_tp100`.
Ficheros con la etiqueta `hod` (`HOLDOUT_hod_py_broker.parquet`).

### Ejemplo: ALGS · 2026-11-25 · mismo trade que el ejemplo 2, con el stop del HOD

![vertical_spike_hod ALGS](img/vertical_spike_hod.png)

| Concepto | Valor |
|---|---|
| Vela de la señal (10:00) | C 2.78 > umbral 2.22 ✔ |
| HOD hasta la señal | **2.78** (el high de la propia vela de la señal) |
| Entrada short | 10:15 @ **2.78** |
| Stop 35 % | 2.78 × 1.35 = 3.753 |
| Stop HOD + 5 % | 2.78 × 1.05 = **2.919** ← el más cercano, es el que se usa |
| Salida | la vela de 10:15 toca 3.25 ≥ 2.919 → **stop loss** al open de 10:30 @ 2.82 |
| Resultado | **−1.44 %** |

Es el mismo trade que en `vertical_spike`: con stop al 35 % aguanta el pico y gana +17.66 %; con
el stop del HOD sale en el pico con −1.44 %.

```bash
make py-broker-day DATE=2026-11-25 TICKER=ALGS TF=15min PB_STRATEGY=vertical_spike_hod_py_broker PLOT=1
```

---

## 4. `vertical_spike_hod_ibs_py_broker` — `vertical_spike_hod` + IBS

Igual que `vertical_spike_hod`, pero la señal exige además que la vela de la señal cierre cerca
de su mínimo:

```
IBS = (close − low) / (high − low)   <   ibs del config
```

(Vela sin rango, `high == low`: no hay señal.)

**Config propia:** gap 40 %, stop mín(35 %, HOD + 5 %), target 100, con `ibs = 0.2`, `0.3` y
`0.4` (`gap40_risk35_tp100_ibs0.2`, …). Ficheros con la etiqueta `hod_ibs`.

### Ejemplo: ALGS · 2026-11-25 · `ibs0.2`

![vertical_spike_hod_ibs ALGS](img/vertical_spike_hod_ibs.png)

| Concepto | Valor |
|---|---|
| Umbral de gap (+40 %) | **2.072** |
| Vela de la señal (10:45) | O 2.4999 · H 2.80 · L 2.33 · C 2.345 > 2.072 ✔ |
| IBS de la vela | (2.345 − 2.33) / (2.80 − 2.33) = **0.032** < 0.2 ✔ |
| HOD hasta la señal | **3.25** |
| Entrada short | 11:00 @ **2.3499** |
| Stop 35 % | 2.3499 × 1.35 = **3.172** ← el más cercano, es el que se usa |
| Stop HOD + 5 % | 3.25 × 1.05 = 3.4125 |
| Salida | EOD 15:45 @ 2.289 |
| Resultado | **+2.59 %** (MAE 12.15 %, MFE 11.06 %) |

Las velas anteriores cierran sobre el gap pero con IBS ≥ 0.2 (10:00: 1.00, 10:15: 0.48,
10:30: 0.25), así que no dan señal. Con `ibs0.3` la vela de 10:30 (IBS 0.245) sí da señal y la entrada es a las 10:45
@ 2.4999 (+8.44 %).

```bash
make py-broker-day DATE=2026-11-25 TICKER=ALGS TF=15min PB_STRATEGY=vertical_spike_hod_ibs_py_broker PLOT=1
```

---

## 5. `candle_spike_py_broker` — short tras un spike en una sola vela

| Paso | Regla |
|---|---|
| Pre-filtro | `find_range_spikers`: rango del día (high máx / low mín, 04:00–16:00) ≥ X % y `max_close` entre 1 y 20 $ |
| Señal | una vela del día (desde las 04:00) con `(high / low − 1) × 100 ≥ gap` (500 = la vela va de low a 6× low) |
| Entrada | short al open de la vela siguiente, si termina a más tardar a las 15:50 |
| Stop | `entry × 1.35` |
| Take profit | ninguno: hold hasta EOD |
| Salida forzada | 15:50 |
| Trades por día | varios (re-entrada tras la salida) |

**Config:** `gap500_risk35_tpeod`.

### Ejemplo: TGL · 2026-10-14

![candle_spike TGL](img/candle_spike.png)

| Concepto | Valor |
|---|---|
| Cierre previo | 0.2698 |
| Vela de la señal (04:00) | O 0.3335 · **H 2.13** · **L 0.2734** · C 1.33 |
| Rango de la vela | 2.13 / 0.2734 − 1 = **+679 %** ≥ 500 % ✔ |
| Entrada short | 04:15 @ **1.33** |
| Stop loss | 1.33 × 1.35 = **1.7955** |
| Take profit | — |
| Salida | EOD 15:45 @ 0.39 |
| Resultado | **+70.68 %** (MAE 3.76 %, MFE 75.56 %) |

```bash
make py-broker-day DATE=2026-10-14 TICKER=TGL TF=15min PB_STRATEGY=candle_spike_py_broker PLOT=1
```

---

## 6. `orb_py_broker` — Opening Range Breakout

| Paso | Regla |
|---|---|
| Rango | high / low de las velas de 1 min entre 09:30 y 09:30 + N (N = 5, 10, 15, 30 min o 1 h) |
| Señal | la primera vela posterior al rango que **cierra** por encima del high (long) o por debajo del low (short) |
| Entrada | open de la vela siguiente; la vela de entrada tiene que empezar antes de las 13:00 |
| Stop | el otro extremo del rango (low si long, high si short) |
| Take profit | ninguno |
| Salida forzada | open de la vela de 15:59 (12:59 en días de cierre anticipado) |
| Trades por día | 1 (el primero, long o short) |

**Resultados:** `TQQQ_range5min`, `…10min`, `…15min`, `…30min`, `…1h`.

### Ejemplo: TQQQ · 2026-09-21 · `TQQQ_range15min`

![orb TQQQ](img/orb.png)

| Concepto | Valor |
|---|---|
| Rango 09:30–09:45 | high **75.7251** · low **74.83** |
| Vela de la señal (09:45) | O 75.73 · H 75.92 · L 75.73 · **C 75.915** > 75.7251 ✔ → long |
| Entrada long | 09:46 @ **75.92** |
| Stop loss | low del rango = **74.83** |
| Salida | EOD 15:59 @ 78.995 |
| Resultado | **+4.05 %** (MAE 0.14 %, MFE 4.70 %) |

```bash
make orb TICKER=TQQQ RANGES=15min
```

---

## 7. `noise_band_py_broker` — banda de ruido alrededor del open

Basada en Zarattini, Aziz y Barbon, *"Beat the Market: An Effective Intraday Momentum
Strategy"*: lo que el precio se mueve dentro de su movimiento habitual desde el open es ruido;
salir de esa banda es momentum.

| Paso | Regla |
|---|---|
| Banda | `σ(t)` = media de `|close(t) / open − 1|` en el minuto t de los **14 días anteriores** (sin el día actual). Banda superior = `max(open, cierre previo) × (1 + σ(t))`; inferior = `min(open, cierre previo) × (1 − σ(t))` |
| Checks | cada 30 min desde las 10:00 (10:00, 10:30, …, 15:30), mirando la vela de 1 min anterior |
| Entrada | si el **high toca** la banda superior → long; si el **low toca** la inferior → short. Orden al open de la vela siguiente |
| Salida | en cada minuto, por toque: el long sale si `low ≤ max(banda superior, VWAP)`; el short si `high ≥ min(banda inferior, VWAP)` |
| Salida forzada | open de la vela de 15:59 |
| Re-entrada | cualquier check posterior puede abrir otro trade |

`stop_loss_price` es el stop **inicial** (banda / VWAP en la vela de entrada); el nivel real se
mueve con la banda y el VWAP. **Resultados:** `TQQQ_lb14`.

### Ejemplo: TQQQ · 2026-11-09 · `TQQQ_lb14`

![noise_band TQQQ](img/noise_band.png)

| Concepto | Valor |
|---|---|
| Open del día / cierre previo | 53.76 / 52.25 |
| σ en la entrada | 1.29 % |
| Banda superior / inferior en la entrada | **54.45** / 51.57 |
| Vela de la señal (09:59, check de las 10:00) | O 56.23 · **H 56.355** ≥ 54.45 ✔ → long |
| Entrada long | 10:00 @ **56.31** |
| Stop inicial | máx(banda superior, VWAP) = VWAP = **55.22** |
| Salida | el precio no vuelve a la banda ni al VWAP → EOD 15:59 @ 57.75 |
| Resultado | **+2.56 %** (MAE 0.99 %, MFE 3.53 %) |

```bash
make noise-band TICKER=TQQQ LOOKBACK=14
```

---

## 8. `overnight_orb_py_broker` — ORB de la sesión overnight

La misma idea que el ORB, pero la sesión empieza a las **16:00** y termina a las **03:00** del
día siguiente (apertura de Europa). Pensada para futuros, que cotizan casi 24 h.

| Paso | Regla |
|---|---|
| Rango | high / low entre 16:00 y 16:00 + N (5, 10, 15, 30 min o 1 h) |
| Señal | la primera vela posterior al rango que cierra por encima del high (long) o por debajo del low (short) |
| Entrada | open de la vela siguiente; 1 trade por sesión |
| Stop | el otro extremo del rango |
| Salida forzada | open de la primera vela a partir de las 03:00 del día siguiente |
| Viernes | no se opera (salvo `--hold-weekend`, que cierra el lunes a las 03:00) |

Sin ejemplo: todavía no hay backtest guardado. Con acciones (TQQQ) no hay velas entre 20:00 y
04:00, así que la salida de las 03:00 se hace al open de las 04:00.

```bash
make overnight-orb TICKER=TQQQ
```

---

## 9. `mean_reversion_py_broker` — mean reversion tras un gap

| Paso | Regla |
|---|---|
| Universo | cierre previo ≥ 10 $ y **\|gap\| ≥ 3.5 %** (open de 09:30 vs cierre previo, arriba o abajo) |
| Dirección | día anterior **verde** → solo shorts; **rojo** → solo longs |
| Velas | 3 min, solo sesión regular; la de 09:30 es la "vela de apertura" |
| Short | **Higher low (HL):** vela con low > low de la anterior (el último HL es el activo). **Señal:** el low de una vela posterior baja del low del HL activo |
| Long | espejo: **lower high (LH)** y ruptura de su high |
| Anulación | short: alguna vela hace high > high de la vela de apertura (long: low < low de apertura) → sin más trades ese día |
| Entrada | open de la vela siguiente a la señal |
| Stop | `entry ± atr_factor × ATR`, ATR = media del true range de las 5 últimas velas hasta la señal |
| Take profit | ninguno |
| Salida forzada | open de la última vela de la sesión (15:57 con 3 min) |

**Resultados:** `gap3.5_atr1.5`, `gap3.5_atr2`, `gap3.5_atr2.5`.

### Ejemplo: INTC · 2026-11-24 · `gap3.5_atr2`

![mean_reversion INTC](img/mean_reversion.png)

| Concepto | Valor |
|---|---|
| Cierre previo / gap al open | 59.68 / **−3.99 %** (\|gap\| ≥ 3.5 % ✔) |
| Día anterior | **verde** → solo shorts |
| Vela de apertura (09:30) | high **57.54** (nivel de anulación) · low 56.13 |
| HL activo | vela de 09:45, low **56.54** |
| Vela de la señal (09:48) | O 56.81 · H 56.94 · **L 56.42** < 56.54 ✔ (y high < 57.54: no se anula) |
| Entrada short | 09:51 @ **56.64** |
| ATR (5 velas) | 0.571 |
| Stop loss | 56.64 + 2 × 0.571 = **57.782** |
| Salida | EOD 15:57 @ 54.80 |
| Resultado | **+3.25 %** (MAE 0.40 %, MFE 5.47 %) |

```bash
make mean-reversion-chart TICKER=INTC DATE=2026-11-24 TF=3min ATR=2
```
