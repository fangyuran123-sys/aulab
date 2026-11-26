"""Monotonic Continuous Series builder for AU and GC futures contracts."""

from __future__ import annotations

import re

import pandas as pd

from aulab.data.session import add_trading_day_column
from aulab.domain import InstrumentCode, RollAdjustMethod, RolloverEvent

_DELIVERY_CODE_RE = re.compile(r"(\d{4})")


def _contract_sort_key(contract: str) -> tuple[int, str]:
    """Extract YYMM delivery ordering so rollovers stay strictly forward-only."""
    match = _DELIVERY_CODE_RE.search(contract)
    return (int(match.group(1)), contract) if match else (0, contract)


def build_continuous_series(
    raw_df: pd.DataFrame,
    instrument: InstrumentCode,
    adjust_method: RollAdjustMethod = "backward_additive",
) -> tuple[pd.DataFrame, list[RolloverEvent]]:
    """Stitch multi-contract futures bars into a monotonic Continuous Series.

    Dominant contract selection per trading day uses the prior trading day's
    maximum open interest (falling back to volume when open interest is missing),
    and strictly advances forward in contract order without rolling backwards.
    """
    if raw_df.empty:
        return raw_df.copy(), []

    unique_contracts = raw_df["contract"].dropna().unique()
    if len(unique_contracts) <= 1:
        single = raw_df.sort_values("timestamp").reset_index(drop=True)
        return single, []

    df = add_trading_day_column(raw_df, instrument)

    daily = (
        df.sort_values("timestamp")
        .groupby(["trading_day", "contract"], as_index=False)
        .agg(
            daily_volume=("volume", "sum"),
            daily_oi=("open_interest", "last"),
            day_close=("close", "last"),
        )
    )
    use_oi = daily["daily_oi"].notna().any()
    daily["rank_metric"] = daily["daily_oi"].fillna(0.0) if use_oi else daily["daily_volume"].fillna(0.0)

    trading_days = sorted(daily["trading_day"].unique())
    day_groups = {d: grp for d, grp in daily.groupby("trading_day")}

    selected_by_day: dict[object, str] = {}
    rollovers: list[RolloverEvent] = []
    current_contract: str | None = None

    for idx, day in enumerate(trading_days):
        today_contracts = set(day_groups[day]["contract"].tolist())
        # Rank using previous trading day to prevent look-ahead bias; day 0 uses day 0 bootstrap.
        ref_day = trading_days[idx - 1] if idx > 0 else day
        ref_grp = day_groups[ref_day]
        candidates = ref_grp[ref_grp["contract"].isin(today_contracts)].copy()
        if candidates.empty:
            candidates = day_groups[day].copy()

        candidates = candidates.sort_values(
            by=["rank_metric", "contract"], ascending=[False, True]
        )
        best_contract = str(candidates.iloc[0]["contract"])

        if current_contract is None:
            current_contract = best_contract
        elif best_contract != current_contract:
            # Enforce forward-only monotonic contract progression.
            if _contract_sort_key(best_contract) > _contract_sort_key(current_contract):
                prev_day_grp = day_groups[ref_day]
                old_row = prev_day_grp[prev_day_grp["contract"] == current_contract]
                new_row = prev_day_grp[prev_day_grp["contract"] == best_contract]
                old_px = float(old_row.iloc[0]["day_close"]) if not old_row.empty else None
                new_px = float(new_row.iloc[0]["day_close"]) if not new_row.empty else None
                offset = (new_px - old_px) if (old_px is not None and new_px is not None) else 0.0
                ratio = (new_px / old_px) if (old_px and new_px) else 1.0
                rollovers.append(
                    RolloverEvent(
                        trading_day=day.isoformat(),
                        from_contract=current_contract,
                        to_contract=best_contract,
                        price_offset=round(offset, 6),
                        ratio_factor=round(ratio, 8),
                    )
                )
                current_contract = best_contract

        selected_by_day[day] = current_contract

    df["selected_contract"] = df["trading_day"].map(selected_by_day)
    stitched = df[df["contract"] == df["selected_contract"]].sort_values("timestamp").copy()

    if adjust_method != "raw" and rollovers:
        # Backward adjustment keeps the latest contract prices untouched.
        day_index = {d: i for i, d in enumerate(trading_days)}
        roll_points = [(day_index[pd.to_datetime(r.trading_day).date()], r) for r in rollovers]

        stitched["day_idx"] = stitched["trading_day"].map(day_index)
        if adjust_method == "backward_additive":
            stitched["adj_offset"] = 0.0
            for r_idx, ev in roll_points:
                stitched.loc[stitched["day_idx"] < r_idx, "adj_offset"] += ev.price_offset
            for col in ("open", "high", "low", "close"):
                stitched[col] = stitched[col] + stitched["adj_offset"]
        elif adjust_method == "ratio":
            stitched["adj_ratio"] = 1.0
            for r_idx, ev in roll_points:
                stitched.loc[stitched["day_idx"] < r_idx, "adj_ratio"] *= ev.ratio_factor
            for col in ("open", "high", "low", "close"):
                stitched[col] = stitched[col] * stitched["adj_ratio"]

    keep_cols = ["timestamp", "contract", "open", "high", "low", "close", "volume", "open_interest"]
    return stitched[keep_cols].reset_index(drop=True), rollovers
