# Dashboard de backtest (React + Vite + TypeScript)

Frontend del proyecto, **separado del código Python** (API y backtest). Solo habla con la API
(`strategies/small_caps/py_broker/api_py_broker.py`) por HTTP, bajo el prefijo `/api`.

## Qué muestra
- **Panel de parámetros**:
  - estrategia, params, timeframe, stops y periodo (sacados de `/catalog`), más un rango de fechas;
  - capital inicial, riesgo por trade (% o $) y sizing (compound/fixed);
  - comisiones;
  - símbolo de buy & hold (IWM, SPY, QQQ, otro o ninguno).
  Cada cambio recalcula al momento y se guarda en el hash de la URL, así que una vista se puede compartir.
- **KPIs**: equity final, retorno, CAGR, max drawdown, Sharpe, win rate y trades, cada uno con el valor del buy & hold.
- **Curva de equity** de la estrategia frente al buy & hold (escala lineal o log) y **drawdown** sincronizado debajo (TradingView lightweight-charts).
- **Estrategia vs buy & hold**: métricas lado a lado, más correlación, beta, alpha, exceso de retorno y % de meses en que la estrategia gana.
- **Todas las stats** por sección, con un tooltip de definición en cada una.
- **Tabla de trades** con todas las columnas: tooltip en cada cabecera, orden y paginación en la API, y filtros por ticker, estado y motivo de salida.
  Click en una fila → **gráfico del día** (1min o 15min) con velas, volumen, entrada, salida, stop loss, take profit y umbral de gap.

## Ejecutar
```bash
# Docker (nginx sirve el build y pasa /api/* al contenedor api)
make dashboard-docker-up        # http://127.0.0.1:8011  (DASHBOARD_PORT=...)

# Desarrollo (recarga en caliente); /api -> http://127.0.0.1:8010 (API_TARGET=... para otra)
make dashboard-dev              # http://127.0.0.1:5173
```

## Estructura
```
src/
├── api.ts            cliente y tipos de la API
├── glossary.ts       descripciones de columnas y stats (tooltips)
├── format.ts         formatos ($, %, fechas de NY)
├── theme.ts          tema claro/oscuro y colores para los gráficos
├── App.tsx           layout y estado (parámetros en el hash de la URL)
└── components/       ParamsPanel, EquityChart, Panels (KPIs, comparación, stats), TradesTable, TradeChart, InfoTip
```
