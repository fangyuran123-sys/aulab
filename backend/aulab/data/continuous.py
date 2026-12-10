"""Monotonic Continuous Series builder for AU and GC futures contracts."""

from __future__ import annotations

import re

import pandas as pd

from aulab.data.session import add_trading_day_column
from aulab.domain import InstrumentCode, RollAdjustMethod, RolloverEvent

_DELIVERY_YYYYMM_RE = re.compile(r"(20\d{2})(0[1-9]|1[0-2])")
_DELIVERY_YYMM_RE = re.compile(r"(\d{2})(0[1-9]|1[0-2])")
_CME_MONTH_CODE_RE = re.compile(r"([FGHJKMNQUVXZ])(\d{1,2})(?:[^A-Za-z0-9]|$)")
_FUTURES_MONTH_MAP: dict[str, int] = {
    "F": 1,
    "G": 2,
    "H": 3,
    "J": 4,
    "K": 5,
    "M": 6,
    "N": 7,
    "Q": 8,
    "U": 9,
    "V": 10,
    "X": 11,
    "Z": 12,
}


def _delivery_month(contract: str, bar_year: int) -> int:
    """Extract YYYYMM delivery ordering for both SHFE (au2506) and COMEX (GCZ25/GCG26/GCZ5)."""
    upper = contract.upper()
    m6 = _DELIVERY_YYYYMM_RE.search(upper)
    if m6:
        return int(m6.group(1)) * 100 + int(m6.group(2))
    m4 = _DELIVERY_YYMM_RE.search(upper)
    if m4:
        return (2000 + int(m4.group(1))) * 100 + int(m4.group(2))
    mc = _CME_MONTH_CODE_RE.search(upper)
    if mc:
        month = _FUTURES_MONTH_MAP[mc.group(1)]
        yr_raw = mc.group(2)
        if len(yr_raw) == 2:
            year = 2000 + int(yr_raw)
        else:
            decade = bar_year - bar_year % 10
            year = min(
                (decade + int(yr_raw) + shift for shift in (0, -10, 10)),
                key=lambda candidate: abs(candidate - bar_year),
            )
        return year * 100 + month
    return 0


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

    df = add_trading_day_column(raw_df, instrument).sort_values("timestamp")

    daily = (
        df.groupby(["trading_day", "contract"], as_index=False)
        .agg(
            first_bar=("timestamp", "first"),
            daily_volume=("volume", "sum"),
            daily_oi=("open_interest", "last"),
            day_close=("close", "last"),
        )
    )
    trading_days = sorted(daily["trading_day"].unique())
    day_groups = {d: grp for d, grp in daily.groupby("trading_day")}

    selected_by_day: dict[object, str | None] = {}
    rollovers: list[RolloverEvent] = []
    current_contract: str | None = None
    current_month = 0

    for idx, day in enumerate(trading_days):
        today = day_groups[day]
        opening = today["first_bar"].min()
        opening_months = {
            contract: _delivery_month(contract, opening.year)
            for contract in today.loc[today["first_bar"] == opening, "contract"]
        }
        eligible = {
            contract for contract, month in opening_months.items()
            if current_contract is None or contract == current_contract or month > current_month
        }
        if not eligible:
            # Preserve the current delivery month across gaps so later days cannot roll backwards.
            selected_by_day[day] = current_contract
            continue

        target_contract = current_contract if current_contract in eligible else None
        prior = day_groups[trading_days[idx - 1]].set_index("contract") if idx else None
        if prior is not None:
            ranked = prior.loc[prior.index.isin(opening_months)]
            metric = "daily_oi" if ranked["daily_oi"].notna().any() else "daily_volume"
            order = ranked[metric].fillna(0.0).sort_values(ascending=False, kind="stable").index
            if target_contract is None:
                target_contract = next((contract for contract in order if contract in eligible), None)
            elif len(order) and order[0] in eligible:
                target_contract = order[0]

        if target_contract is None:
            target_contract = min(
                eligible, key=lambda contract: (opening_months[contract] == 0, opening_months[contract], contract)
            )

        if current_contract is not None and target_contract != current_contract:
            assert prior is not None
            old_px = prior["day_close"].get(current_contract)
            new_px = prior["day_close"].get(target_contract)
            offset = new_px - old_px if old_px is not None and new_px is not None else 0.0
            ratio = new_px / old_px if old_px and new_px else 1.0
            rollovers.append(
                RolloverEvent(
                    trading_day=day.isoformat(),
                    from_contract=current_contract,
                    to_contract=target_contract,
                    price_offset=round(offset, 6),
                    ratio_factor=round(ratio, 8),
                )
            )
        current_contract = target_contract
        current_month = max(current_month, opening_months[current_contract])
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
