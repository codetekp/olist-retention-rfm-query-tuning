"""Streamlit dashboard — E-Commerce Retention, RFM & Query-Tuning Engine.

    streamlit run app.py

Tabs: 1) RFM segments  2) Cohort retention heatmap + delivery SLA impact
      3) Query plan before/after speed-up (reports/benchmark_results.json)
"""
from __future__ import annotations

import json

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from olist import analytics
from olist.config import REPORTS_DIR
from olist.db import get_engine

st.set_page_config(page_title="Retention, RFM & Query-Tuning Engine", page_icon="📊", layout="wide")

SEGMENT_ORDER = ["Champions", "Loyal", "Potential", "At-Risk", "Hibernating"]
SEGMENT_COLORS = {"Champions": "#1b7f5b", "Loyal": "#3d9bd1", "Potential": "#8fb84a",
                  "At-Risk": "#e08a2c", "Hibernating": "#9a9a9a"}
BEFORE_COLOR, AFTER_COLOR = "#c8553d", "#2a9d8f"


@st.cache_resource(show_spinner=False)
def db_engine():
    engine = get_engine()
    analytics.ensure_views(engine)
    return engine


@st.cache_data(ttl=600, show_spinner="Running SQL…")
def load(name: str) -> pd.DataFrame:
    return getattr(analytics, name)(db_engine())


@st.cache_data(ttl=600, show_spinner=False)
def load_kpis() -> dict:
    return analytics.kpis(db_engine())


def load_benchmark() -> dict | None:
    path = REPORTS_DIR / "benchmark_results.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def brl(x: float) -> str:
    return f"R$ {x:,.0f}"


# ---------------------------------------------------------------------------
st.title("E-Commerce Retention, RFM & Query-Tuning Engine")
st.caption("PostgreSQL 18 · Olist Brazilian E-Commerce schema (3NF) · SQL-first analytics")

try:
    kpi = load_kpis()
except Exception as exc:  # database down or not loaded
    st.error(f"Could not query PostgreSQL: {exc}\n\nStart it with `docker compose up -d --wait` "
             "and load data with `python run_all.py`.")
    st.stop()

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Orders", f"{kpi['orders']:,}")
c2.metric("Real customers", f"{kpi['unique_customers']:,}", help="Distinct customer_unique_id")
c3.metric("Delivered revenue", f"R${kpi['delivered_revenue'] / 1e6:,.1f}M",
          help=f"{brl(kpi['delivered_revenue'])} — price + freight of delivered orders")
c4.metric("Repeat customers", f"{kpi['repeat_customer_pct']:.2f}%")
c5.metric("Avg review score", f"{kpi['avg_review_score']:.2f} / 5")

tab_rfm, tab_cohort, tab_perf = st.tabs(
    ["1 · RFM Segments", "2 · Cohort Retention & Delivery SLA", "3 · Query Plan Before / After"])

# ---------------------------------------------------------------------------
# Tab 1 — RFM
# ---------------------------------------------------------------------------
with tab_rfm:
    seg = load("rfm_segment_summary")
    st.subheader("Customer segments by Recency, Frequency & Monetary value")
    st.markdown("Scored with `NTILE(5)` per **`customer_unique_id`** (the real person). "
                "`customer_id` is re-issued for every order, so grouping by it would make everyone a one-time buyer.")

    left, right = st.columns([3, 2])
    with left:
        share = seg.melt(id_vars="segment", value_vars=["pct_customers", "pct_revenue"],
                         var_name="metric", value_name="pct")
        share["metric"] = share["metric"].map({"pct_customers": "% of customers", "pct_revenue": "% of revenue"})
        fig = px.bar(share, x="segment", y="pct", color="metric", barmode="group", text_auto=".1f",
                     category_orders={"segment": SEGMENT_ORDER},
                     color_discrete_sequence=["#9db4c0", "#1b7f5b"],
                     labels={"pct": "%", "segment": "", "metric": ""})
        fig.update_layout(height=380, margin=dict(t=10, b=10), legend=dict(orientation="h", y=1.08))
        st.plotly_chart(fig)
    with right:
        fig = px.pie(seg, names="segment", values="revenue", hole=0.55, color="segment",
                     color_discrete_map=SEGMENT_COLORS, category_orders={"segment": SEGMENT_ORDER})
        fig.update_traces(textinfo="label+percent")
        fig.update_layout(height=380, margin=dict(t=10, b=10), showlegend=False,
                          annotations=[dict(text="Revenue<br>share", showarrow=False, font_size=14)])
        st.plotly_chart(fig)

    st.dataframe(
        seg.rename(columns={
            "segment": "Segment", "customers": "Customers", "pct_customers": "% customers",
            "revenue": "Revenue (R$)", "pct_revenue": "% revenue", "avg_recency_days": "Avg recency (days)",
            "avg_frequency": "Avg orders", "avg_monetary": "Avg spend (R$)", "pct_repeat_buyers": "% repeat"}),
        hide_index=True,
        column_config={"Revenue (R$)": st.column_config.NumberColumn(format="%.2f"),
                       "Avg spend (R$)": st.column_config.NumberColumn(format="%.2f")})

    grid = load("rfm_score_grid")
    g1, g2 = st.columns([3, 2])
    with g1:
        pivot = grid.pivot(index="r_score", columns="f_score", values="customers").sort_index(ascending=False)
        fig = px.imshow(pivot, text_auto=",", aspect="auto", color_continuous_scale="Teal",
                        labels=dict(x="Frequency score (F)", y="Recency score (R)", color="Customers"))
        fig.update_layout(height=360, margin=dict(t=30, b=10), title="Customers per R × F cell")
        st.plotly_chart(fig)
    with g2:
        ident = load("customer_identity_check").iloc[0]
        st.markdown("**Why the grain matters**")
        st.metric("customer_id values", f"{int(ident['customer_ids']):,}")
        st.metric("customer_unique_id values", f"{int(ident['unique_customers']):,}")
        st.metric("Orders per customer_unique_id", f"{ident['orders_per_unique_customer']:.4f}",
                  delta=f"vs {ident['orders_per_customer_id']:.4f} per customer_id", delta_color="off")

# ---------------------------------------------------------------------------
# Tab 2 — Cohorts & SLA
# ---------------------------------------------------------------------------
with tab_cohort:
    st.subheader("Monthly acquisition cohorts — retention Month 0 → Month 12")
    matrix = load("cohort_retention_matrix")
    min_size = st.slider("Hide cohorts smaller than (customers)", 0, 2000, 100, step=50)
    show_m0 = st.toggle("Include Month 0 (always 100%) in the colour scale", value=False)
    m = matrix[matrix["cohort_customers"] >= min_size].copy()
    month_cols = [f"m{i}" for i in range(0 if show_m0 else 1, 13)]
    heat = m.set_index(m["cohort_month"].astype(str).str[:7] + "  (n=" + m["cohort_customers"].astype(int)
                       .map("{:,}".format) + ")")[month_cols]
    heat.columns = [c.replace("m", "M") for c in month_cols]
    fig = px.imshow(heat, text_auto=".2f", aspect="auto", color_continuous_scale="YlGnBu",
                    labels=dict(x="Months since first purchase", y="Cohort", color="Retention %"))
    fig.update_layout(height=max(420, 26 * len(heat)), margin=dict(t=10, b=10))
    st.plotly_chart(fig)

    curve = load("cohort_average_curve")
    a1, a2 = st.columns([3, 2])
    with a1:
        fig = px.line(curve[curve["month_number"] > 0], x="month_number", y="weighted_retention_pct",
                      markers=True, labels={"month_number": "Months since first purchase",
                                            "weighted_retention_pct": "Retention % (size-weighted)"},
                      title="Average retention curve (only cohorts old enough to be observed)")
        fig.update_layout(height=320, margin=dict(t=40, b=10))
        st.plotly_chart(fig)
    with a2:
        m1 = curve.loc[curve["month_number"] == 1, "weighted_retention_pct"].iloc[0]
        st.metric("Month-1 retention", f"{m1:.2f}%")
        st.metric("Repeat customers (lifetime)", f"{kpi['repeat_customer_pct']:.2f}%")
        st.caption("Olist is an acquisition-driven marketplace: almost every customer buys once. "
                   "Retention lifts are therefore cheap wins against a very low base.")

    st.divider()
    st.subheader("Delivery SLA → customer satisfaction")
    impact = load("review_impact_by_delivery")
    on_late = load("review_on_time_vs_late").set_index("delivery_status")
    s1, s2, s3 = st.columns(3)
    s1.metric("Avg review — on time", f"{on_late.loc['On time', 'avg_review_score']:.2f}")
    s2.metric("Avg review — late", f"{on_late.loc['Late', 'avg_review_score']:.2f}",
              delta=f"{on_late.loc['Late', 'score_drop_vs_on_time']:.2f} vs on time")
    s3.metric("Share of reviewed deliveries that were late",
              f"{100 * on_late.loc['Late', 'reviewed_orders'] / on_late['reviewed_orders'].sum():.1f}%")

    b1, b2 = st.columns(2)
    with b1:
        fig = px.bar(impact, x="delivery_bucket", y="avg_review_score", text_auto=".2f",
                     color="pct_negative_reviews", color_continuous_scale="OrRd",
                     labels={"delivery_bucket": "", "avg_review_score": "Avg review score",
                             "pct_negative_reviews": "% 1–2★"},
                     title="Review score by lateness")
        fig.update_layout(height=360, margin=dict(t=40, b=10), yaxis_range=[0, 5])
        st.plotly_chart(fig)
    with b2:
        states = load("state_late_delivery").sort_values("late_rate_pct")
        fig = px.bar(states, x="late_rate_pct", y="customer_state", orientation="h",
                     hover_data=["delivered_orders", "avg_delivery_days", "avg_days_late_when_late"],
                     color="pp_vs_national", color_continuous_scale="RdYlGn_r", color_continuous_midpoint=0,
                     labels={"late_rate_pct": "Late deliveries %", "customer_state": "",
                             "pp_vs_national": "pp vs national"},
                     title="Late-delivery rate by customer state")
        fig.add_vline(x=float(states["national_late_rate_pct"].iloc[0]), line_dash="dash",
                      annotation_text="national")
        fig.update_layout(height=max(360, 16 * len(states)), margin=dict(t=40, b=10))
        st.plotly_chart(fig)

    growth = load("monthly_revenue_growth")
    fig = go.Figure()
    fig.add_bar(x=growth["month"], y=growth["revenue"], name="Delivered revenue", marker_color="#9db4c0")
    fig.add_scatter(x=growth["month"], y=growth["rolling_3m_avg_revenue"], name="3-month rolling avg",
                    mode="lines", line=dict(color="#1b7f5b", width=3))
    fig.add_scatter(x=growth["month"], y=growth["mom_growth_pct"].clip(-100, 150), name="MoM growth % (clipped)",
                    yaxis="y2", mode="lines+markers", line=dict(color="#e08a2c", dash="dot"))
    fig.update_layout(title="Monthly revenue, rolling average (window) and MoM growth (LAG)", height=380,
                      yaxis=dict(title="R$"), yaxis2=dict(title="MoM %", overlaying="y", side="right"),
                      legend=dict(orientation="h", y=1.12), margin=dict(t=60, b=10))
    st.plotly_chart(fig)

# ---------------------------------------------------------------------------
# Tab 3 — Query tuning
# ---------------------------------------------------------------------------
with tab_perf:
    st.subheader("EXPLAIN (ANALYZE, BUFFERS) — before vs. after targeted indexes")
    bench = load_benchmark()
    run_col, info_col = st.columns([1, 4])
    with run_col:
        if st.button("Re-run benchmark", type="primary"):
            from olist.benchmark import run_benchmark
            with st.spinner("Dropping indexes, measuring, indexing, re-measuring…"):
                run_benchmark(save=True, verbose=False)
            st.rerun()
    if bench is None:
        info_col.info("No benchmark results yet. Run `python sql/05_indexing_benchmark.py` or press the button.")
        st.stop()
    info_col.caption(f"{bench['method']} · PostgreSQL {bench['postgres_version']} · run {bench['generated_at']}")

    rows = []
    for q in bench["queries"]:
        rows.append({"query": q["title"].split(" ", 1)[0], "phase": "Before", "ms": q["before"]["median_ms"]})
        rows.append({"query": q["title"].split(" ", 1)[0], "phase": "After", "ms": q["after"]["median_ms"]})
    cols = st.columns(len(bench["queries"]))
    for col, q in zip(cols, bench["queries"]):
        col.metric(q["title"].split(" ", 1)[0] + " speed-up", f"{q['speedup']:.1f}x",
                   delta=f"-{q['reduction_ms']:.2f} ms ({q['reduction_pct']:.0f}%)", delta_color="inverse")
    fig = px.bar(pd.DataFrame(rows), x="query", y="ms", color="phase", barmode="group", text_auto=".2f",
                 color_discrete_map={"Before": BEFORE_COLOR, "After": AFTER_COLOR},
                 labels={"ms": "Median execution time (ms)", "query": "", "phase": ""})
    fig.update_layout(height=360, margin=dict(t=10, b=10), legend=dict(orientation="h", y=1.1))
    st.plotly_chart(fig)

    table = pd.DataFrame([{
        "Query": q["title"], "Before (ms)": q["before"]["median_ms"], "After (ms)": q["after"]["median_ms"],
        "Reduction (ms)": q["reduction_ms"], "Speed-up": f"{q['speedup']:.1f}x",
        "Buffers hit/read before": f"{q['before']['shared_hit']:,}/{q['before']['shared_read']:,}",
        "Buffers hit/read after": f"{q['after']['shared_hit']:,}/{q['after']['shared_read']:,}",
    } for q in bench["queries"]])
    st.dataframe(table, hide_index=True)

    for q in bench["queries"]:
        with st.expander(q["title"]):
            p1, p2 = st.columns(2)
            for col, phase in ((p1, "before"), (p2, "after")):
                d = q[phase]
                col.markdown(f"**{phase.title()}** — median **{d['median_ms']:.2f} ms** "
                             f"(runs: {', '.join(f'{t:.2f}' for t in d['runs_ms'])})")
                col.dataframe(pd.DataFrame(d["scans"]), hide_index=True)
            st.code(q["sql"], language="sql")
            with st.popover("Raw EXPLAIN JSON (after)"):
                st.json(q["after"]["plan"], expanded=False)

    st.markdown("**Indexes applied** (`sql/05_indexes.sql`)")
    st.dataframe(pd.DataFrame(bench["indexes"]), hide_index=True)
