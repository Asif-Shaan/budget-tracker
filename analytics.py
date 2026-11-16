"""
analytics.py — Data analysis and visualization for the Budget Tracker.

Responsibilities:
  • Uses pandas to pull and process active cycle expenses from Google Sheets.
  • Groups data by category and computes key spending metrics.
  • Generates high-quality visual charts (pie chart and bar chart) via matplotlib & seaborn.
  • Returns charts as in-memory image byte streams (BytesIO) ready for Telegram delivery.
"""

import io
import logging
from datetime import datetime, timedelta
from typing import Any

import matplotlib
matplotlib.use("Agg")  # Non-interactive backend safe for background/server execution
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import pandas as pd
import seaborn as sns

import config
import sheets_db

logger = logging.getLogger(__name__)

# ── Aesthetic Styling ────────────────────────────────────────────────────────
sns.set_theme(style="whitegrid", palette="muted")
plt.rcParams.update({
    "font.sans-serif": "DejaVu Sans",
    "axes.edgecolor": "#CCCCCC",
    "axes.linewidth": 0.8,
})

# Distinct, professional palette for the 6 strict categories
CATEGORY_COLORS: dict[str, str] = {
    "Grocery":          "#2ECC71",  # Emerald Green
    "Fixed Essentials": "#3498DB",  # Blue
    "Outside Food":     "#E67E22",  # Carrot Orange
    "Gym":              "#9B59B6",  # Amethyst Purple
    "Travel":           "#E74C3C",  # Coral Red
    "Miscellaneous":    "#7F8C8D",  # Slate Gray
}


# ─────────────────────────────────────────────────────────────────────────────
# DATA EXTRACTION & CLEANING
# ─────────────────────────────────────────────────────────────────────────────
def load_cycle_dataframe() -> pd.DataFrame:
    """
    Pulls rows from Google Sheets, sanitizes types, and filters to the rolling window.
    """
    _ws, rows = sheets_db.get_active_worksheet_data()

    if not rows or len(rows) < 2:
        return pd.DataFrame(columns=["Date", "Category", "Amount (₹)", "Description"])

    headers = [h.strip() for h in rows[0]]
    data = rows[1:]

    df = pd.DataFrame(data, columns=headers)

    # Normalize column names
    col_map = {c: c.strip() for c in df.columns}
    df.rename(columns=col_map, inplace=True)

    # Convert Amount
    if "Amount (₹)" in df.columns:
        df["Amount (₹)"] = pd.to_numeric(df["Amount (₹)"], errors="coerce").fillna(0.0)
    elif "Amount" in df.columns:
        df["Amount (₹)"] = pd.to_numeric(df["Amount"], errors="coerce").fillna(0.0)
    else:
        df["Amount (₹)"] = 0.0

    # Convert Date
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"], format="%Y-%m-%d", errors="coerce")
    else:
        df["Date"] = pd.to_datetime(datetime.now().strftime("%Y-%m-%d"))

    df["Category"] = df.get("Category", pd.Series(dtype=str)).fillna("Miscellaneous").astype(str).str.strip()
    df["Description"] = df.get("Description", pd.Series(dtype=str)).fillna("").astype(str).str.strip()

    # Drop unparseable dates
    df = df.dropna(subset=["Date"]).reset_index(drop=True)

    # Filter to rolling 30-day window
    cutoff_date = datetime.now() - timedelta(days=config.REPORT_CYCLE_DAYS)
    df = df[df["Date"] >= cutoff_date].reset_index(drop=True)

    return df


# ─────────────────────────────────────────────────────────────────────────────
# CHART GENERATION
# ─────────────────────────────────────────────────────────────────────────────
def _fig_to_stream(fig: plt.Figure) -> io.BytesIO:
    """Exports matplotlib figure to a PNG BytesIO buffer."""
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160, bbox_inches="tight")
    buf.seek(0)
    plt.close(fig)
    return buf


def generate_pie_chart(df: pd.DataFrame) -> io.BytesIO:
    """
    Generates a clean donut/pie chart showing expense distribution by category.
    """
    if df.empty or df["Amount (₹)"].sum() <= 0:
        fig, ax = plt.subplots(figsize=(6, 4))
        ax.text(0.5, 0.5, "No expense entries recorded yet in this cycle.",
                ha="center", va="center", fontsize=12, color="#555555")
        ax.axis("off")
        return _fig_to_stream(fig)

    cat_totals = df.groupby("Category")["Amount (₹)"].sum().sort_values(ascending=False)
    colors = [CATEGORY_COLORS.get(c, "#95A5A6") for c in cat_totals.index]

    fig, ax = plt.subplots(figsize=(8, 6))
    wedges, texts, autotexts = ax.pie(
        cat_totals.values,
        labels=cat_totals.index,
        colors=colors,
        autopct="%1.1f%%",
        startangle=140,
        pctdistance=0.78,
        wedgeprops={"edgecolor": "white", "linewidth": 2, "antialiased": True},
    )

    for at in autotexts:
        at.set_fontsize(9)
        at.set_weight("bold")

    # Center circle for donut style
    centre_circle = plt.Circle((0, 0), 0.55, fc="white")
    ax.add_artist(centre_circle)

    ax.set_title(
        f"Spending Distribution by Category\n(Past {config.REPORT_CYCLE_DAYS} Days)",
        fontsize=13,
        fontweight="bold",
        pad=16,
    )

    # Detailed legend with exact totals
    legend_entries = [f"{cat}: ₹{amt:,.2f}" for cat, amt in cat_totals.items()]
    ax.legend(
        wedges,
        legend_entries,
        title="Categories",
        loc="center left",
        bbox_to_anchor=(1, 0, 0.5, 1),
        fontsize=9,
    )

    fig.tight_layout()
    return _fig_to_stream(fig)


def generate_bar_chart(df: pd.DataFrame) -> io.BytesIO:
    """
    Generates a stacked bar chart showing day-by-day spending trend by category.
    """
    if df.empty or df["Amount (₹)"].sum() <= 0:
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.text(0.5, 0.5, "No expense trend available yet.",
                ha="center", va="center", fontsize=12, color="#555555")
        ax.axis("off")
        return _fig_to_stream(fig)

    # Group by Day & Category
    df_trend = df.copy()
    df_trend["Day"] = df_trend["Date"].dt.strftime("%d %b")

    pivot = (
        df_trend.groupby(["Day", "Category"])["Amount (₹)"]
        .sum()
        .unstack(fill_value=0)
    )

    # Order columns by standard category list
    present_cols = [c for c in config.EXPENSE_CATEGORIES if c in pivot.columns]
    for c in pivot.columns:
        if c not in present_cols:
            present_cols.append(c)
    pivot = pivot[present_cols]

    colors = [CATEGORY_COLORS.get(c, "#95A5A6") for c in pivot.columns]

    fig, ax = plt.subplots(figsize=(10, 5))
    pivot.plot(
        kind="bar",
        stacked=True,
        ax=ax,
        color=colors,
        edgecolor="white",
        linewidth=0.8,
    )

    ax.set_title(
        f"Daily Spending Trend (Past {config.REPORT_CYCLE_DAYS} Days)",
        fontsize=13,
        fontweight="bold",
        pad=14,
    )
    ax.set_xlabel("Date", fontsize=10, fontweight="bold")
    ax.set_ylabel("Amount (₹)", fontsize=10, fontweight="bold")
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"₹{int(x):,}"))

    ax.set_xticklabels(pivot.index, rotation=45, ha="right", fontsize=9)
    ax.legend(title="Category", fontsize=8, loc="upper right")
    fig.tight_layout()

    return _fig_to_stream(fig)


# ─────────────────────────────────────────────────────────────────────────────
# SUMMARY STATISTICS & REPORT COMPILATION
# ─────────────────────────────────────────────────────────────────────────────
def compute_summary_stats(df: pd.DataFrame) -> dict[str, Any]:
    """
    Calculates total spending, category totals, and highlights top expense category.
    """
    if df.empty:
        return {
            "total_spend": 0.0,
            "category_breakdown": {},
            "top_category": "None",
            "transaction_count": 0,
            "date_range": ("N/A", "N/A"),
        }

    total = float(df["Amount (₹)"].sum())
    breakdown = df.groupby("Category")["Amount (₹)"].sum().to_dict()
    top_cat = max(breakdown, key=breakdown.get) if breakdown else "None"

    min_date = df["Date"].min().strftime("%d %b %Y")
    max_date = df["Date"].max().strftime("%d %b %Y")

    return {
        "total_spend": round(total, 2),
        "category_breakdown": {k: round(float(v), 2) for k, v in breakdown.items()},
        "top_category": top_cat,
        "transaction_count": len(df),
        "date_range": (min_date, max_date),
    }


def build_full_report() -> dict[str, Any]:
    """
    Orchestrates report generation for on-demand (/report) and scheduled deliveries.
    Returns:
      {
        "summary": dict,
        "pie_chart": BytesIO,
        "bar_chart": BytesIO,
        "tab_name": str,
      }
    """
    df = load_cycle_dataframe()
    summary = compute_summary_stats(df)
    pie_stream = generate_pie_chart(df)
    bar_stream = generate_bar_chart(df)

    active_ws = sheets_db.get_or_create_active_worksheet()

    return {
        "summary": summary,
        "pie_chart": pie_stream,
        "bar_chart": bar_stream,
        "tab_name": active_ws.title,
    }
