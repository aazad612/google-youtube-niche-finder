#!/usr/bin/env python3
"""
trends.py

CLI wrapper around Google Trends via pytrends, with YAML-based configuration
and command-line overrides.

Usage:
trends.py --help or -h
trends.py ( will execute search for the keyword string in the config.yaml)
trends.py "9 16 video"
trends.py --top-charts --keyword "9 16 video"
trends.py --tc --k "9 16 video"
trends.py --today --keyword "9 16 video"
"""

import os
import sys
import time
import argparse
from datetime import datetime

import yaml
import pandas as pd
from pytrends.request import TrendReq
from pytrends.exceptions import ResponseError


###############################################################################
# Config helpers
###############################################################################
def load_config(path: str) -> dict:
    """
    Load YAML config file.

    IMPORTANT:
    - If 'path' is relative, it is resolved relative to THIS SCRIPT'S DIRECTORY,
      not the current working directory. This lets you just press "Run" in VS Code
      and keep config files in the same folder as the script.
    """
    if not os.path.isabs(path):
        script_dir = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(script_dir, path)

    if not os.path.exists(path):
        raise FileNotFoundError(f"Config file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    return cfg


def get_global_block(cfg: dict) -> dict:
    """Return the 'global' block with sane defaults."""
    global_cfg = dict(cfg.get("global", {}) or {})

    global_cfg.setdefault("mode", "related")          # related | today | top_charts
    global_cfg.setdefault("geo", "US")
    global_cfg.setdefault("timeframe", "today 12-m")
    global_cfg.setdefault("category", 0)
    global_cfg.setdefault("language", "en-US")
    global_cfg.setdefault("timezone", 360)

    return global_cfg


def get_root_defaults(cfg: dict) -> dict:
    """Read root-level defaults like backoff_factor, sleep, output_folder, limit."""
    return {
        "backoff_factor": cfg.get("backoff_factor", 0.5),
        "sleep": cfg.get("sleep", 1.0),
        "output_folder": cfg.get("output_folder", "./output"),
        "limit": cfg.get("limit", 20),
    }


def get_mode_config(cfg: dict, mode: str) -> dict:
    """
    Merge:
      - global block
      - mode-specific block (related/today/top_charts)
      - root-level defaults (backoff_factor, sleep, output_folder, limit)
    Mode block overrides global, root defaults only fill in gaps.
    """
    global_cfg = get_global_block(cfg)
    mode_block = cfg.get(mode, {}) or {}
    merged = dict(global_cfg)
    merged.update(mode_block)

    root_defaults = get_root_defaults(cfg)
    for k, v in root_defaults.items():
        merged.setdefault(k, v)

    return merged


###############################################################################
# Pytrends + IO helpers
###############################################################################
def init_pytrends(global_cfg: dict, root_defaults: dict) -> TrendReq:
    """
    Initialize TrendReq from global + root defaults.

    NOTE:
    - We DO NOT pass retries/backoff_factor into TrendReq here,
      to avoid the urllib3 'method_whitelist' crash with pytrends.
    """
    hl = global_cfg.get("language", "en-US")
    tz = global_cfg.get("timezone", 360)

    print(f"[INFO] init pytrends: hl={hl}, tz={tz} (no internal retries enabled)")
    return TrendReq(
        hl=hl,
        tz=tz,
    )


def save_dataframe(df: pd.DataFrame, output_folder: str, mode: str, suffix: str = "") -> str:
    os.makedirs(output_folder, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    safe_suffix = suffix.replace(" ", "_").replace('"', "")
    parts = [mode]
    if safe_suffix:
        parts.append(safe_suffix)
    parts.append(timestamp)

    filename = "trends_" + "_".join(parts) + ".csv"
    path = os.path.join(output_folder, filename)

    df.to_csv(path, index=False)
    print(f"[OK] Saved → {path}")
    return path


###############################################################################
# Modes: RELATED (multi-metric keyword insight)
###############################################################################
def normalize_key(s: str) -> str:
    s = s.lower()
    for ch in [":", "-", "_"]:
        s = s.replace(ch, " ")
    return " ".join(s.split())


def run_related(pytrend: TrendReq, cfg: dict, keyword: str) -> None:
    """
    'related' mode = full keyword insight for last 12 months (by default):

    For a single keyword:
      1. related_queries()  -> rising/top related queries
      2. interest_over_time() -> trend over time
      3. interest_by_region() -> where it's popular

    Rules:
      - On error for a specific metric -> log and skip that metric (no CSV).
      - On empty data for a metric -> warn and skip (no CSV).
      - Only write CSV when metric has real rows.
    """
    if not keyword:
        print("[ERROR] Keyword is required for 'related' mode.")
        return

    mode_cfg = get_mode_config(cfg, "related")
    geo = mode_cfg.get("geo", "US")
    timeframe = mode_cfg.get("timeframe", "today 12-m")
    category = mode_cfg.get("category", 0)
    gprop = mode_cfg.get("gprop", "")
    limit_raw = mode_cfg.get("limit", 20)
    try:
        limit = int(limit_raw) if limit_raw is not None else 20
    except ValueError:
        limit = 20
    output_folder = mode_cfg.get("output_folder", "./output")
    region_resolution = mode_cfg.get("region_resolution", "REGION")

    print(
        f"[INFO] mode=related keyword={keyword!r} geo={geo} "
        f"timeframe={timeframe} category={category} gprop={gprop} limit={limit}"
    )

    # ------------------------------------------------------------------
    # 1. RELATED QUERIES (rising / top)
    # ------------------------------------------------------------------
    try:
        print(f"[DEBUG] Building payload for related_queries with timeframe={timeframe!r}")
        pytrend.build_payload(
            kw_list=[keyword],
            timeframe=timeframe,
            geo=geo,
            cat=category,
            gprop=gprop,
        )
        related = pytrend.related_queries()
    except ResponseError as e:
        print(f"[ERROR] Google Trends related_queries failed: {e}")
        related = None
    except Exception as e:
        print(f"[ERROR] Unexpected error in related_queries: {e}")
        related = None

    if related:
        keys = list(related.keys())
        print(f"[DEBUG] related_queries keys: {keys}")
        entry_key = None

        # 1) Exact match
        if keyword in related:
            entry_key = keyword
        else:
            # 2) normalized / fuzzy
            norm_kw = normalize_key(keyword)
            candidates = {k: normalize_key(k) for k in keys}

            for k, nk in candidates.items():
                if nk == norm_kw:
                    entry_key = k
                    print(f"[INFO] Using normalized match key={k!r} for keyword={keyword!r}")
                    break

            if not entry_key:
                for k, nk in candidates.items():
                    if norm_kw in nk or nk in norm_kw:
                        entry_key = k
                        print(f"[INFO] Using fuzzy match key={k!r} for keyword={keyword!r}")
                        break

            if not entry_key and len(keys) == 1:
                entry_key = keys[0]
                print(
                    f"[INFO] No direct match; using only available key={entry_key!r} "
                    f"for keyword={keyword!r}"
                )

        if entry_key:
            data = related[entry_key]
            rising_df = data.get("rising")
            top_df = data.get("top")

            df_rel = None
            if rising_df is not None and not rising_df.empty:
                rising_df = rising_df.copy()
                rising_df.insert(0, "keyword_requested", keyword)
                rising_df.insert(1, "keyword_used", entry_key)
                rising_df.insert(2, "type", "rising")
                df_rel = rising_df
            elif top_df is not None and not top_df.empty:
                top_df = top_df.copy()
                top_df.insert(0, "keyword_requested", keyword)
                top_df.insert(1, "keyword_used", entry_key)
                top_df.insert(2, "type", "top")
                df_rel = top_df

            if df_rel is not None and not df_rel.empty:
                if limit and limit > 0:
                    df_rel = df_rel.head(limit)
                save_dataframe(
                    df_rel,
                    output_folder=output_folder,
                    mode="related",
                    suffix=f"{keyword}_related",
                )
            else:
                print("[WARN] No 'rising' or 'top' related queries found (empty tables).")
        else:
            print(
                "[WARN] No related query data for this specific keyword after matching.\n"
                f"       Requested: {keyword!r}\n"
                f"       Available keys: {keys}"
            )
    else:
        print("[WARN] related_queries() returned no data or errored; skipping related table.")

    # ------------------------------------------------------------------
    # 2. INTEREST OVER TIME
    # ------------------------------------------------------------------
    try:
        print(f"[DEBUG] Building payload for interest_over_time with timeframe={timeframe!r}")
        pytrend.build_payload(
            kw_list=[keyword],
            timeframe=timeframe,
            geo=geo,
            cat=category,
            gprop=gprop,
        )
        iot_df = pytrend.interest_over_time()
    except ResponseError as e:
        print(f"[ERROR] Google Trends interest_over_time failed: {e}")
        iot_df = None
    except Exception as e:
        print(f"[ERROR] Unexpected error in interest_over_time: {e}")
        iot_df = None

    if iot_df is not None and not iot_df.empty:
        iot_df = iot_df.copy()
        if "isPartial" in iot_df.columns:
            iot_df = iot_df.drop(columns=["isPartial"])

        # shape: date, keyword, value
        iot_df.reset_index(names=["date"], inplace=True)
        # There will be one column with the keyword; rename to 'value'
        value_col = None
        for col in iot_df.columns:
            if col not in ("date", "isPartial"):
                value_col = col
                break

        if value_col:
            iot_df.rename(columns={value_col: "value"}, inplace=True)
        iot_df.insert(1, "keyword", keyword)
        iot_df.insert(2, "metric", "interest_over_time")

        if limit and limit > 0:
            iot_df = iot_df.head(limit)

        save_dataframe(
            iot_df, output_folder=output_folder, mode="related", suffix=f"{keyword}_iot"
        )
    else:
        print("[WARN] interest_over_time() returned empty data; no CSV written.")

    # ------------------------------------------------------------------
    # 3. INTEREST BY REGION
    # ------------------------------------------------------------------
    try:
        print(
            f"[DEBUG] Building payload for interest_by_region with timeframe={timeframe!r}, "
            f"resolution={region_resolution}"
        )
        pytrend.build_payload(
            kw_list=[keyword],
            timeframe=timeframe,
            geo=geo,
            cat=category,
            gprop=gprop,
        )
        ibr_df = pytrend.interest_by_region(resolution=region_resolution, inc_low_vol=True)
    except ResponseError as e:
        print(f"[ERROR] Google Trends interest_by_region failed: {e}")
        ibr_df = None
    except Exception as e:
        print(f"[ERROR] Unexpected error in interest_by_region: {e}")
        ibr_df = None

    if ibr_df is not None and not ibr_df.empty:
        ibr_df = ibr_df.copy()
        ibr_df.reset_index(inplace=True)
        # After reset_index, first column is region name, second is value
        if ibr_df.shape[1] >= 2:
            ibr_df.columns = ["region", "value"] + list(ibr_df.columns[2:])

        ibr_df.insert(1, "keyword", keyword)
        ibr_df.insert(2, "metric", "interest_by_region")

        if limit and limit > 0:
            ibr_df = ibr_df.head(limit)

        save_dataframe(
            ibr_df, output_folder=output_folder, mode="related", suffix=f"{keyword}_regions"
        )
    else:
        print("[WARN] interest_by_region() returned empty data; no CSV written.")


###############################################################################
# Modes: TODAY & TOP_CHARTS (kept simple)
###############################################################################
def run_today(pytrend: TrendReq, cfg: dict) -> None:
    """Today's trending searches for a region (geo)."""
    mode_cfg = get_mode_config(cfg, "today")
    geo = mode_cfg.get("geo", "US")
    limit_raw = mode_cfg.get("limit", 20)
    try:
        limit = int(limit_raw) if limit_raw is not None else 20
    except ValueError:
        limit = 20
    output_folder = mode_cfg.get("output_folder", "./output")

    print(f"[INFO] mode=today geo={geo} limit={limit}")

    try:
        df = pytrend.today_searches(geo=geo)
    except ResponseError as e:
        print(f"[ERROR] Google Trends today_searches failed: {e}")
        return
    except Exception as e:
        print(f"[ERROR] Unexpected error in today_searches: {e}")
        return

    if df is None or df.empty:
        print("[WARN] No 'today' trending data returned; no CSV written.")
        return

    df = df.copy()
    df.columns = ["search_term"]
    df.insert(0, "geo", geo)

    if limit and limit > 0:
        df = df.head(limit)

    save_dataframe(df, output_folder=output_folder, mode="today", suffix=geo)


def run_top_charts(pytrend: TrendReq, cfg: dict) -> None:
    """Annual top charts for a year."""
    mode_cfg = get_mode_config(cfg, "top_charts")
    year = int(mode_cfg.get("year", datetime.now().year))
    geo = mode_cfg.get("geo", "GLOBAL")
    limit_raw = mode_cfg.get("limit", 20)
    try:
        limit = int(limit_raw) if limit_raw is not None else 20
    except ValueError:
        limit = 20
    output_folder = mode_cfg.get("output_folder", "./output")
    language = mode_cfg.get("language", "en-US")
    timezone = mode_cfg.get("timezone", 360)

    print(f"[INFO] mode=top_charts year={year} geo={geo} limit={limit}")

    try:
        df = pytrend.top_charts(year=year, hl=language, tz=timezone)
    except ResponseError as e:
        print(f"[ERROR] Google Trends top_charts failed: {e}")
        return
    except Exception as e:
        print(f"[ERROR] Unexpected error in top_charts: {e}")
        return

    if df is None or df.empty:
        print("[WARN] No top-charts data returned; no CSV written.")
        return

    df = df.copy()
    df.insert(0, "year", year)
    df.insert(1, "geo", geo)

    if limit and limit > 0:
        df = df.head(limit)

    save_dataframe(
        df, output_folder=output_folder, mode="top_charts", suffix=f"{year}_{geo}"
    )


###############################################################################
# CLI parsing
###############################################################################
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="CLI wrapper around Google Trends via pytrends, with YAML-based configuration."
    )

    parser.add_argument(
        "keyword_arg",
        nargs="?",
        help="Keyword to search (overrides config keyword if provided).",
    )

    parser.add_argument(
        "-c",
        "--config",
        default="config.yaml",
        help=(
            "Path to YAML config file (default: config.yaml). "
            "If relative, it's resolved relative to the script's directory."
        ),
    )

    parser.add_argument(
        "-k",
        "--keyword",
        dest="keyword_opt",
        help="Keyword to search (overrides positional and config).",
    )

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--today",
        action="store_true",
        help="Use 'today' mode: today's trending searches for the region in config.",
    )
    mode_group.add_argument(
        "--top-charts",
        "--tc",
        dest="top_charts",
        action="store_true",
        help="Use 'top_charts' mode: annual top charts for the year in config.",
    )
    mode_group.add_argument(
        "--related",
        action="store_true",
        help=(
            "Use 'related' keyword insight mode (default): "
            "related queries + interest over time + interest by region."
        ),
    )

    return parser.parse_args()


###############################################################################
# Main
###############################################################################
def main() -> None:
    args = parse_args()

    cfg = load_config(args.config)

    global_cfg = get_global_block(cfg)
    root_defaults = get_root_defaults(cfg)
    mode = global_cfg.get("mode", "related")

    if args.today:
        mode = "today"
    elif args.top_charts:
        mode = "top_charts"
        print("[DEBUG] mode overridden by --top-charts/--tc")
    elif args.related:
        mode = "related"

    keyword = (cfg.get("keyword") or "").strip()
    if args.keyword_arg:
        keyword = args.keyword_arg
    if args.keyword_opt:
        keyword = args.keyword_opt

    print(f"[INFO] effective mode={mode}, keyword={keyword!r}")
    print(f"[INFO] using config file: {os.path.abspath(args.config)}")

    pytrend = init_pytrends(global_cfg, root_defaults)

    try:
        if mode == "related":
            run_related(pytrend, cfg, keyword)
        elif mode == "today":
            run_today(pytrend, cfg)
        elif mode == "top_charts":
            run_top_charts(pytrend, cfg)
        else:
            print(
                f"[ERROR] Unknown mode in config.global.mode: {mode!r}. "
                "Use 'related', 'today', or 'top_charts'."
            )
            sys.exit(1)

        time.sleep(float(root_defaults.get("sleep", 1.0)))

    except KeyboardInterrupt:
        print("\n[INFO] Interrupted by user.")
    except Exception as e:
        print(f"[FATAL] {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
