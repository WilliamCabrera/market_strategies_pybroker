"""After-hours spikes (>= X% from the 16:00 close to the AH high) and what happens the next day.

Pass 1 (every day): per ticker, rth_close (last close < 16:00), AH high (16:00-20:00), AH volume.
Events: ah_high / rth_close - 1 >= MIN_SPIKE and AH volume / $ volume over thresholds.
Pass 2 (next trading day of each event): does the premarket high (04:00-09:30) or the RTH high
(09:30-16:00) break the AH high? When (first minute whose high > level)? How far above?

Usage: .venv/bin/python analysis/after_hours_spike.py [--min-spike 0.4] [--min-ah-vol 500000]
                                                        [--min-ah-dollar 1000000]
Outputs: analysis/results/ah_spike_events.parquet + summary printed.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data/us_stocks_sip/minute_aggs_v1"
OUT = ROOT / "analysis/results"


def day_files():
    return sorted(p for p in DATA.glob("*/*/*.parquet") if "_" not in p.stem)


def minutes(col="window_start"):
    t = pl.col(col)
    return t.dt.hour().cast(pl.Int32) * 60 + t.dt.minute().cast(pl.Int32)


def pass1(path_str):
    df = pl.scan_parquet(path_str).with_columns(m=minutes())
    rth = (df.filter((pl.col("m") >= 570) & (pl.col("m") < 960))
             .group_by("ticker")
             .agg(rth_close=pl.col("close").sort_by("m").last(),
                  rth_volume=pl.col("volume").sum()))
    ah = (df.filter(pl.col("m") >= 960)
            .group_by("ticker")
            .agg(ah_high=pl.col("high").max(),
                 ah_high_time=pl.col("window_start").sort_by("high", descending=True).first(),
                 ah_max_close=pl.col("close").max(),
                 ah_close=pl.col("close").sort_by("m").last(),
                 ah_volume=pl.col("volume").sum(),
                 ah_dollar=(pl.col("volume") * pl.col("close")).sum()))
    out = rth.join(ah, on="ticker").with_columns(
        date=pl.lit(Path(path_str).stem).str.to_date(),
        ah_spike=pl.col("ah_high") / pl.col("rth_close") - 1,
    )
    return out.filter(pl.col("ah_spike") >= 0.2).collect()  # loose; filtered later


def pass2(args):
    path_str, events = args  # events: list of (ticker, level)
    ev = pl.DataFrame(events, schema=["ticker", "level"], orient="row").lazy()
    df = (pl.scan_parquet(path_str)
            .filter(pl.col("ticker").is_in(ev.select("ticker").collect()["ticker"].to_list()))
            .filter(pl.col("window_start").dt.hour() < 16)
            .with_columns(m=minutes())
            .join(ev, on="ticker"))
    pm = pl.col("m") < 570
    rth = pl.col("m") >= 570
    brk = pl.col("high") > pl.col("level")
    res = df.group_by("ticker").agg(
        nd_open=pl.col("open").filter(rth).sort_by(pl.col("m").filter(rth)).first(),
        nd_pm_first_open=pl.col("open").sort_by("m").first(),
        nd_pm_high=pl.col("high").filter(pm).max(),
        nd_pm_volume=pl.col("volume").filter(pm).sum(),
        nd_rth_high=pl.col("high").filter(rth).max(),
        nd_rth_low=pl.col("low").filter(rth).min(),
        nd_close=pl.col("close").filter(rth).sort_by(pl.col("m").filter(rth)).last(),
        nd_rth_volume=pl.col("volume").filter(rth).sum(),
        nd_hod_m=pl.col("m").sort_by("high", descending=True).first(),  # 04:00-16:00
        nd_break_m=pl.col("m").filter(brk).min(),
    )
    return res.with_columns(nd_date=pl.lit(Path(path_str).stem).str.to_date()).collect()


def hhmm(col):
    return pl.format("{}:{}", (pl.col(col) // 60).cast(pl.Utf8).str.zfill(2),
                     (pl.col(col) % 60).cast(pl.Utf8).str.zfill(2))


def fmt_m(x):
    return "-" if x is None else f"{int(x)//60:02d}:{int(round(x))%60:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-spike", type=float, default=0.40)
    ap.add_argument("--min-ah-vol", type=float, default=500_000)
    ap.add_argument("--min-ah-dollar", type=float, default=1_000_000)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()

    files = day_files()
    next_file = {files[i].stem: files[i + 1] for i in range(len(files) - 1)}
    OUT.mkdir(parents=True, exist_ok=True)
    raw_path = OUT / "ah_candidates_raw.parquet"

    if raw_path.exists():
        raw = pl.read_parquet(raw_path)
    else:
        with ProcessPoolExecutor(a.workers) as ex:
            raw = pl.concat([d for d in ex.map(pass1, map(str, files), chunksize=4) if d.height])
        raw.write_parquet(raw_path)

    events = raw.filter((pl.col("ah_spike") >= a.min_spike)
                        & (pl.col("ah_volume") >= a.min_ah_vol)
                        & (pl.col("ah_dollar") >= a.min_ah_dollar))
    events = events.filter(pl.col("date").cast(pl.Utf8).is_in(list(next_file)))

    jobs = []
    for d, g in events.group_by("date"):
        jobs.append((str(next_file[str(d[0])]), list(zip(g["ticker"], g["ah_high"]))))
    with ProcessPoolExecutor(a.workers) as ex:
        nd = pl.concat(list(ex.map(pass2, jobs)))

    nxt = pl.DataFrame({"date": [f.stem for f in files[:-1]], "nd_date": [f.stem for f in files[1:]]}
                       ).with_columns(pl.all().str.to_date())
    ev = (events.join(nxt, on="date").join(nd, on=["ticker", "nd_date"], how="left")
          .with_columns(
              pm_break=pl.col("nd_pm_high") > pl.col("ah_high"),
              rth_break=pl.col("nd_rth_high") > pl.col("ah_high"),
              any_break=pl.col("nd_break_m").is_not_null(),
              nd_open_vs_level=pl.col("nd_open") / pl.col("ah_high") - 1,
              nd_max_vs_level=pl.max_horizontal("nd_pm_high", "nd_rth_high") / pl.col("ah_high") - 1,
              nd_close_vs_level=pl.col("nd_close") / pl.col("ah_high") - 1,
              ah_close_vs_high=pl.col("ah_close") / pl.col("ah_high") - 1,
          )
          .with_columns(nd_break_time=hhmm("nd_break_m"), nd_hod_time=hhmm("nd_hod_m"))
          .sort("date", "ticker"))
    ev.write_parquet(OUT / "ah_spike_events.parquet")

    traded = ev.filter(pl.col("nd_rth_high").is_not_null())
    n = traded.height
    print(f"\nFiltros: AH spike >= {a.min_spike:.0%}, AH vol >= {a.min_ah_vol:,.0f}, "
          f"AH $vol >= {a.min_ah_dollar:,.0f}")
    print(f"Eventos: {ev.height}  (con datos al día siguiente: {n}), "
          f"{ev['date'].min()} -> {ev['date'].max()}, tickers únicos: {ev['ticker'].n_unique()}")
    print(f"Spike AH mediana {traded['ah_spike'].median():.1%}, media {traded['ah_spike'].mean():.1%}")
    print(f"Cierre AH vs high AH: mediana {traded['ah_close_vs_high'].median():.1%}")

    def pct(mask):
        k = traded.filter(mask).height
        return f"{k}/{n} = {k / n:.1%}"

    print(f"\n¿Supera el high AH al día siguiente?")
    print(f"  Premarket high > nivel : {pct(pl.col('pm_break'))}")
    print(f"  RTH high > nivel       : {pct(pl.col('rth_break'))}")
    print(f"  Cualquiera (04-16h)    : {pct(pl.col('any_break'))}")
    print(f"  Solo RTH (no en PM)    : {pct(pl.col('rth_break') & ~pl.col('pm_break'))}")
    print(f"  Abre (09:30) ya encima : {pct(pl.col('nd_open') > pl.col('ah_high'))}")

    b = traded.filter(pl.col("any_break"))
    if b.height:
        bm = b["nd_break_m"]
        print(f"\nHora de la primera ruptura (n={b.height}): mediana {fmt_m(bm.median())}, "
              f"media {fmt_m(bm.mean())}")
        for lo, hi, lab in [(240, 420, "04:00-07:00"), (420, 540, "07:00-09:00"), (540, 570, "09:00-09:30"),
                            (570, 600, "09:30-10:00"), (600, 660, "10:00-11:00"), (660, 960, "11:00-16:00")]:
            k = b.filter((pl.col("nd_break_m") >= lo) & (pl.col("nd_break_m") < hi)).height
            print(f"    {lab}: {k} ({k / b.height:.1%})")
        print(f"  Máximo sobre el nivel tras romper: mediana {b['nd_max_vs_level'].median():.1%}, "
              f"media {b['nd_max_vs_level'].mean():.1%}")
        print(f"  Cierre vs nivel (los que rompen): mediana {b['nd_close_vs_level'].median():.1%}")
    nb = traded.filter(~pl.col("any_break"))
    if nb.height:
        print(f"\nLos que NO rompen (n={nb.height}): máx del día vs nivel mediana "
              f"{nb['nd_max_vs_level'].median():.1%}; cierre vs nivel mediana {nb['nd_close_vs_level'].median():.1%}")
    print(f"\nHOD (04-16h) del día siguiente: mediana {fmt_m(traded['nd_hod_m'].median())}")
    print(f"\nDetalle: {OUT / 'ah_spike_events.parquet'}")


if __name__ == "__main__":
    main()
