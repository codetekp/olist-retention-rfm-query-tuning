"""Deterministic synthetic generator for all 9 Olist tables.

Produces CSV files with exactly the Kaggle Olist file names and column names
(including Olist's ``product_name_lenght`` typo), at Olist scale
(100,000 orders, 112,650+ order items), with realistic business signal:

* monthly growth curve that follows the real Olist order history
  (including the empty November 2016 and the Black Friday 2017 spike);
* ~3% of real customers come back (customer_unique_id with several orders),
  while every order gets its own customer_id;
* state-dependent delivery estimates and late-delivery rates, with carrier
  congestion around Black Friday and Feb/Mar 2018;
* review scores that drop sharply when an order arrives late.

…and deliberate dirty-data traps for the ETL to handle:

* duplicate ``review_id`` rows (shared reviews across orders + re-exported rows
  with a newer answer timestamp);
* encoding problems: sellers file written in Windows-1252/LATIN1, ~120 review
  lines in LATIN1 inside a UTF-8 file, and double-encoded UTF-8 mojibake
  ("sÃ£o paulo") in geolocation city names; translation file with a UTF-8 BOM;
* missing delivery timestamps on delivered orders, plus a few impossible
  timestamps (delivered/approved before purchase);
* orphan whitespace: padded/upper-cased ids that only join after trimming,
  " sp " states, "  SAO  PAULO " cities, whitespace-only review comments;
* zip prefixes stored as integers (leading zeros lost), geolocation outliers
  outside Brazil, zip prefixes missing from the geolocation file and product
  categories missing from the translation file.
"""
from __future__ import annotations

import argparse
import csv
import io
import time
from pathlib import Path

import numpy as np
import pandas as pd

from olist.config import OLIST_FILES, SYNTHETIC_DIR

START = pd.Timestamp("2016-09-04 00:00:00")
END = pd.Timestamp("2018-08-31 23:59:59")
TS_FMT = "%Y-%m-%d %H:%M:%S"

# Real Olist order counts per purchase month (approx.), used as sampling weights.
MONTHLY_ORDER_WEIGHTS: dict[str, float] = {
    "2016-09": 4, "2016-10": 324, "2016-11": 0, "2016-12": 1,
    "2017-01": 800, "2017-02": 1780, "2017-03": 2682, "2017-04": 2404,
    "2017-05": 3700, "2017-06": 3245, "2017-07": 4026, "2017-08": 4331,
    "2017-09": 4285, "2017-10": 4631, "2017-11": 7544, "2017-12": 5673,
    "2018-01": 7269, "2018-02": 6728, "2018-03": 7211, "2018-04": 6939,
    "2018-05": 6873, "2018-06": 6167, "2018-07": 6292, "2018-08": 6512,
}

# Late-delivery congestion multipliers (Black Friday and the Feb/Mar 2018 truckers' backlog).
CONGESTION: dict[str, float] = {"2017-11": 1.9, "2017-12": 1.6, "2018-02": 2.1, "2018-03": 2.3}

# Hour-of-day purchase profile (Brazil local time).
HOUR_WEIGHTS = np.array([
    2.5, 1.2, 0.5, 0.3, 0.2, 0.2, 0.5, 1.2, 3.0, 4.8, 6.1, 6.4,
    6.0, 6.5, 6.6, 6.4, 6.3, 6.1, 5.8, 5.9, 6.3, 6.4, 6.0, 4.3,
])

# state: (customer share %, zip prefix range, (lat, lng) centre, base late rate,
#         base estimated-delivery days, cities)
STATE_PROFILES: dict[str, tuple] = {
    "SP": (41.9, (1000, 19999), (-23.55, -46.63), 0.055, 17,
           ["são paulo", "campinas", "guarulhos", "santo andré", "são bernardo do campo",
            "osasco", "ribeirão preto", "sorocaba", "santos", "são josé dos campos"]),
    "RJ": (12.9, (20000, 28999), (-22.91, -43.17), 0.130, 25,
           ["rio de janeiro", "niterói", "nova iguaçu", "duque de caxias", "são gonçalo", "petrópolis"]),
    "MG": (11.7, (30000, 39999), (-19.92, -43.94), 0.055, 24,
           ["belo horizonte", "uberlândia", "contagem", "juiz de fora", "betim", "montes claros"]),
    "RS": (5.5, (90000, 99999), (-30.03, -51.23), 0.070, 29,
           ["porto alegre", "caxias do sul", "pelotas", "canoas", "santa maria"]),
    "PR": (5.1, (80000, 87999), (-25.43, -49.27), 0.050, 25,
           ["curitiba", "londrina", "maringá", "ponta grossa", "cascavel"]),
    "SC": (3.7, (88000, 89999), (-27.59, -48.55), 0.100, 26,
           ["florianópolis", "joinville", "blumenau", "itajaí", "chapecó"]),
    "BA": (3.4, (40000, 48999), (-12.97, -38.50), 0.140, 30,
           ["salvador", "feira de santana", "vitória da conquista", "camaçari"]),
    "DF": (2.1, (70000, 72799), (-15.79, -47.88), 0.070, 25, ["brasília", "taguatinga", "ceilândia"]),
    "ES": (2.0, (29000, 29999), (-20.32, -40.34), 0.120, 25, ["vitória", "vila velha", "serra", "cariacica"]),
    "GO": (2.0, (72800, 76799), (-16.69, -49.26), 0.080, 26, ["goiânia", "aparecida de goiânia", "anápolis"]),
    "PE": (1.7, (50000, 56999), (-8.05, -34.95), 0.110, 33,
           ["recife", "jaboatão dos guararapes", "olinda", "caruaru"]),
    "CE": (1.3, (60000, 63999), (-3.73, -38.52), 0.150, 32, ["fortaleza", "caucaia", "juazeiro do norte"]),
    "PA": (1.0, (66000, 68899), (-1.46, -48.50), 0.120, 37, ["belém", "ananindeua", "santarém"]),
    "MT": (0.9, (78000, 78899), (-15.60, -56.10), 0.070, 32, ["cuiabá", "várzea grande", "rondonópolis"]),
    "MA": (0.75, (65000, 65999), (-2.53, -44.30), 0.200, 33, ["são luís", "imperatriz"]),
    "MS": (0.7, (79000, 79999), (-20.44, -54.65), 0.120, 27, ["campo grande", "dourados"]),
    "PB": (0.55, (58000, 58999), (-7.12, -34.90), 0.110, 34, ["joão pessoa", "campina grande"]),
    "PI": (0.5, (64000, 64999), (-5.09, -42.80), 0.160, 33, ["teresina", "parnaíba"]),
    "RN": (0.5, (59000, 59999), (-5.79, -35.21), 0.110, 33, ["natal", "mossoró"]),
    "AL": (0.4, (57000, 57999), (-9.67, -35.74), 0.240, 34, ["maceió", "arapiraca"]),
    "SE": (0.35, (49000, 49999), (-10.91, -37.07), 0.170, 33, ["aracaju", "lagarto"]),
    "TO": (0.3, (77000, 77999), (-10.18, -48.33), 0.130, 32, ["palmas", "araguaína"]),
    "RO": (0.25, (76800, 76999), (-8.76, -63.90), 0.060, 41, ["porto velho", "ji-paraná"]),
    "AM": (0.15, (69000, 69299), (-3.12, -60.02), 0.050, 45, ["manaus", "parintins"]),
    "AC": (0.08, (69900, 69999), (-9.97, -67.81), 0.040, 45, ["rio branco"]),
    "AP": (0.07, (68900, 68999), (0.03, -51.07), 0.050, 45, ["macapá"]),
    "RR": (0.05, (69300, 69399), (2.82, -60.67), 0.120, 45, ["boa vista"]),
}

SELLER_STATE_WEIGHTS: dict[str, float] = {
    "SP": 59.7, "PR": 11.3, "MG": 7.9, "SC": 6.1, "RJ": 5.4, "RS": 4.9, "GO": 1.3, "DF": 1.0,
    "ES": 0.8, "BA": 0.7, "CE": 0.4, "PE": 0.3, "MS": 0.2, "MT": 0.2, "RN": 0.2, "PB": 0.2,
    "RO": 0.1, "MA": 0.05, "PI": 0.05, "AM": 0.03, "SE": 0.03, "PA": 0.03, "AC": 0.01,
}

# (portuguese name, english name, popularity weight, median price BRL)
CATEGORIES: list[tuple[str, str, float, float]] = [
    ("cama_mesa_banho", "bed_bath_table", 11115, 90), ("beleza_saude", "health_beauty", 9670, 130),
    ("esporte_lazer", "sports_leisure", 8641, 115), ("moveis_decoracao", "furniture_decor", 8334, 90),
    ("informatica_acessorios", "computers_accessories", 7827, 115),
    ("utilidades_domesticas", "housewares", 6964, 90), ("relogios_presentes", "watches_gifts", 5991, 200),
    ("telefonia", "telephony", 4545, 70), ("ferramentas_jardim", "garden_tools", 4347, 110),
    ("automotivo", "auto", 4235, 140), ("brinquedos", "toys", 4117, 115), ("cool_stuff", "cool_stuff", 3796, 165),
    ("perfumaria", "perfumery", 3419, 120), ("bebes", "baby", 3065, 135), ("eletronicos", "electronics", 2767, 60),
    ("papelaria", "stationery", 2517, 90),
    ("fashion_bolsas_e_acessorios", "fashion_bags_accessories", 2031, 80), ("pet_shop", "pet_shop", 1947, 110),
    ("moveis_escritorio", "office_furniture", 1691, 160), ("consoles_games", "consoles_games", 1137, 140),
    ("malas_acessorios", "luggage_accessories", 1092, 160),
    ("construcao_ferramentas_construcao", "construction_tools_construction", 929, 150),
    ("eletrodomesticos", "home_appliances", 771, 260), ("instrumentos_musicais", "musical_instruments", 680, 280),
    ("eletroportateis", "small_appliances", 679, 280), ("casa_construcao", "home_construction", 604, 130),
    ("livros_interesse_geral", "books_general_interest", 553, 85), ("alimentos", "food", 510, 55),
    ("moveis_sala", "furniture_living_room", 503, 130), ("casa_conforto", "home_confort", 434, 120),
    ("bebidas", "drinks", 379, 60), ("audio", "audio", 364, 140), ("market_place", "market_place", 311, 120),
    ("climatizacao", "air_conditioning", 297, 185),
    ("industria_comercio_e_negocios", "industry_commerce_and_business", 268, 240),
    ("artigos_de_natal", "christmas_supplies", 153, 60), ("fashion_calcados", "fashion_shoes", 262, 110),
    ("pcs", "computers", 203, 1100), ("agro_industria_e_comercio", "agro_industry_and_commerce", 212, 330),
    ("artes", "art", 209, 120),
    # Present in products but missing from the translation file (as in the real dataset).
    ("pc_gamer", "pc_gamer", 9, 170),
    ("portateis_cozinha_e_preparadores_de_alimentos", "portable_kitchen_food_preparers", 15, 260),
]
UNTRANSLATED = {"pc_gamer", "portateis_cozinha_e_preparadores_de_alimentos"}

POSITIVE_TITLES = ["Recomendo", "Ótimo produto", "Excelente", "Muito bom", "Chegou rápido", "Super recomendo"]
NEGATIVE_TITLES = ["Não recebi", "Péssimo", "Atrasou", "Produto com defeito", "Não recomendo", "Decepção"]
NEUTRAL_TITLES = ["Ok", "Razoável", "Bom", "Normal"]
POSITIVE_MESSAGES = [
    "Produto chegou antes do prazo, ótima qualidade.",
    "Recomendo a loja, entrega rápida e produto conforme anúncio.",
    "Excelente! Superou minhas expectativas.",
    "Comprei para presentear e adorou. Parabéns pelo atendimento.",
    "Tudo certo, produto bem embalado.\nVoltarei a comprar.",
    'Produto "top", exatamente como na descrição.',
]
NEGATIVE_MESSAGES = [
    "Ainda não recebi o produto e o prazo já passou.",
    "Produto chegou com atraso e a embalagem danificada.",
    "Péssimo atendimento, não respondem as mensagens.",
    "Recebi o produto errado, quero devolução.",
    "Entrega muito demorada.\nNão compro mais nessa loja.",
    'Veio faltando peças, "qualidade" duvidosa.',
]
NEUTRAL_MESSAGES = [
    "Produto bom, mas a entrega demorou um pouco.",
    "Atendeu ao esperado.",
    "Qualidade razoável pelo preço.",
]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _hex_ids(rng: np.random.Generator, n: int) -> np.ndarray:
    raw = rng.bytes(16 * n).hex()
    return np.array([raw[i * 32:(i + 1) * 32] for i in range(n)], dtype=object)


def _fmt(ts: pd.Series) -> pd.Series:
    return ts.dt.strftime(TS_FMT)


def _days(x) -> pd.Series | pd.TimedeltaIndex:
    return pd.to_timedelta(x, unit="D")


def _sample_purchase_timestamps(rng: np.random.Generator, n: int,
                                latest_month: str = "2018-08") -> pd.Series:
    months = pd.period_range("2016-09", latest_month, freq="M")
    weights = np.array([MONTHLY_ORDER_WEIGHTS[str(m)] for m in months], dtype=float)
    weights /= weights.sum()
    idx = rng.choice(len(months), size=n, p=weights)
    month_start = months.start_time.values[idx]
    days_in_month = months.days_in_month.values[idx]
    day = rng.integers(0, days_in_month)
    # Black Friday 2017: pull ~22% of November orders onto 24-26 Nov.
    is_nov17 = idx == months.get_loc(pd.Period("2017-11", freq="M")) if "2017-11" <= latest_month \
        else np.zeros(n, dtype=bool)
    bf = is_nov17 & (rng.random(n) < 0.22)
    day = np.where(bf, 23 + rng.integers(0, 3, size=n), day)
    hour = rng.choice(24, size=n, p=HOUR_WEIGHTS / HOUR_WEIGHTS.sum())
    seconds = rng.integers(0, 3600, size=n)
    ts = (pd.Series(month_start) + _days(day) + pd.to_timedelta(hour, unit="h")
          + pd.to_timedelta(seconds, unit="s"))
    return ts.clip(lower=START, upper=END)


# ---------------------------------------------------------------------------
# main generator
# ---------------------------------------------------------------------------
def generate(out_dir: Path = SYNTHETIC_DIR, n_orders: int = 100_000, seed: int = 42,
             min_items: int = 112_650, verbose: bool = True) -> dict:
    t0 = time.perf_counter()
    rng = np.random.default_rng(seed)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    traps: dict[str, int] = {}

    # ---------------- geography: zip prefixes -> (state, city, centroid) -----
    states = list(STATE_PROFILES)
    cust_share = np.array([STATE_PROFILES[s][0] for s in states], dtype=float)
    cust_share /= cust_share.sum()
    zip_frames = []
    for s, share in zip(states, cust_share):
        _, (lo, hi), (lat, lng), _, _, cities = STATE_PROFILES[s]
        k = int(min(hi - lo + 1, max(15, round(19_000 * share))))
        zips = rng.choice(np.arange(lo, hi + 1), size=k, replace=False)
        cw = 1.0 / (np.arange(len(cities)) + 1.0)
        city_idx = rng.choice(len(cities), size=k, p=cw / cw.sum())
        zip_frames.append(pd.DataFrame({
            "zip": zips, "state": s, "city": np.array(cities, dtype=object)[city_idx],
            "lat": np.clip(lat + rng.normal(0, 0.6, k), -33.5, 5.0),
            "lng": np.clip(lng + rng.normal(0, 0.6, k), -73.5, -34.8),
        }))
    zips_df = pd.concat(zip_frames, ignore_index=True)
    zips_by_state = {s: g.index.to_numpy() for s, g in zips_df.groupby("state")}

    def pick_zip_rows(state_arr: np.ndarray) -> np.ndarray:
        out = np.empty(len(state_arr), dtype=np.int64)
        for s in np.unique(state_arr):
            mask = state_arr == s
            pool = zips_by_state[s]
            # a few popular zips per state, long tail for the rest
            w = 1.0 / (np.arange(len(pool)) + 3.0) ** 0.6
            out[mask] = rng.choice(pool, size=mask.sum(), p=w / w.sum())
        return out

    # ---------------- humans (customer_unique_id) and their orders -----------
    k_choices = np.array([1, 2, 3, 4, 5])
    k_probs = np.array([0.9685, 0.0265, 0.0035, 0.0010, 0.0005])
    k = rng.choice(k_choices, size=int(n_orders / 1.03) + 5_000, p=k_probs)
    cum = np.cumsum(k)
    n_humans = int(np.searchsorted(cum, n_orders) + 1)
    k = k[:n_humans].copy()
    k[-1] -= cum[n_humans - 1] - n_orders
    human_state = rng.choice(states, size=n_humans, p=cust_share)
    human_zip_row = pick_zip_rows(human_state)
    human_uid = _hex_ids(rng, n_humans)

    first_ts = _sample_purchase_timestamps(rng, n_humans)
    repeaters = np.flatnonzero(k > 1)
    # repeat buyers start early enough to come back inside the window
    first_ts.iloc[repeaters] = _sample_purchase_timestamps(rng, len(repeaters), "2018-04").to_numpy()

    order_human = np.repeat(np.arange(n_humans), k)
    starts = np.repeat(np.cumsum(k) - k, k)
    pos = np.arange(n_orders) - starts
    gap_days = np.where(pos == 0, 0.0, 1.0 + rng.exponential(95.0, n_orders))
    cum_gap = pd.Series(gap_days).groupby(order_human).cumsum().to_numpy()
    purchase = pd.Series(first_ts.to_numpy()[order_human]) + _days(cum_gap)
    # Repeat orders that would fall after the data window become first orders of
    # new customers (clipping them to the end date would fake a retention spike).
    overflow = (purchase > END).to_numpy()
    n_new = int(overflow.sum())
    if n_new:
        order_human = order_human.copy()
        order_human[overflow] = np.arange(n_humans, n_humans + n_new)
        new_state = rng.choice(states, size=n_new, p=cust_share)
        human_state = np.concatenate([human_state, new_state])
        human_zip_row = np.concatenate([human_zip_row, pick_zip_rows(new_state)])
        human_uid = np.concatenate([human_uid, _hex_ids(rng, n_new)])
        purchase[overflow] = _sample_purchase_timestamps(rng, n_new).to_numpy()
        n_humans += n_new
    purchase = purchase.dt.floor("s")

    n = n_orders
    state = human_state[order_human]
    zip_row = human_zip_row[order_human]
    state_s = pd.Series(state)
    prof_late = state_s.map({s: p[3] for s, p in STATE_PROFILES.items()}).to_numpy(dtype=float)
    prof_est = state_s.map({s: p[4] for s, p in STATE_PROFILES.items()}).to_numpy(dtype=float)

    # ---------------- order status -------------------------------------------
    statuses = np.array(["delivered", "shipped", "canceled", "unavailable", "invoiced",
                         "processing", "approved", "created"])
    normal_p = np.array([0.9765, 0.0095, 0.0060, 0.0060, 0.0010, 0.0008, 0.0001, 0.0001])
    recent_p = np.array([0.55, 0.30, 0.015, 0.015, 0.05, 0.05, 0.01, 0.01])
    recent = (purchase > END - pd.Timedelta(days=21)).to_numpy()
    status = np.where(recent,
                      rng.choice(statuses, size=n, p=recent_p / recent_p.sum()),
                      rng.choice(statuses, size=n, p=normal_p / normal_p.sum()))

    # ---------------- timestamps ---------------------------------------------
    approved = purchase + pd.to_timedelta(rng.exponential(10.0, n) + 0.05, unit="h")
    est_days = np.maximum(7, np.round(prof_est + rng.normal(0, 4, n))).astype(int)
    estimated = purchase.dt.floor("D") + _days(est_days)
    month_key = purchase.dt.strftime("%Y-%m").to_numpy()
    congestion = pd.Series(month_key).map(CONGESTION).fillna(1.0).to_numpy(dtype=float)
    is_late = rng.random(n) < np.minimum(0.6, prof_late * congestion)
    late_days = 1 + rng.geometric(0.17, n)
    delivered_late = estimated + _days(late_days) + pd.to_timedelta(rng.uniform(8, 20, n), unit="h")
    delivered_ok = purchase + _days(rng.uniform(0.30, 0.92, n) * est_days)
    delivered = delivered_late.where(is_late, delivered_ok)
    min_delivered = approved + pd.Timedelta(days=1)
    delivered = delivered.where(delivered > min_delivered, min_delivered + pd.Timedelta(hours=6))
    carrier = approved + (delivered - approved) * rng.uniform(0.15, 0.40, n)

    nat = pd.Series(pd.NaT, index=purchase.index, dtype="datetime64[ns]")
    s_ = pd.Series(status)
    approved_out = approved.where(s_ != "created", nat)
    approved_out = approved_out.where(~((s_ == "canceled") & (rng.random(n) < 0.4)), nat)
    carrier_out = carrier.where(s_.isin(["delivered", "shipped"]) |
                                ((s_ == "canceled") & (rng.random(n) < 0.15)), nat)
    delivered_out = delivered.where(s_ == "delivered", nat)

    delivered_idx = np.flatnonzero(status == "delivered")
    miss_deliv = rng.choice(delivered_idx, size=int(len(delivered_idx) * 0.0035), replace=False)
    delivered_out.iloc[miss_deliv] = pd.NaT
    traps["orders_delivered_missing_customer_date"] = len(miss_deliv)
    remaining = np.setdiff1d(delivered_idx, miss_deliv)
    miss_carrier = rng.choice(remaining, size=int(len(delivered_idx) * 0.001), replace=False)
    carrier_out.iloc[miss_carrier] = pd.NaT
    traps["orders_delivered_missing_carrier_date"] = len(miss_carrier)
    remaining = np.setdiff1d(remaining, miss_carrier)
    bad_deliv = rng.choice(remaining, size=25, replace=False)
    delivered_out.iloc[bad_deliv] = (purchase.iloc[bad_deliv] - pd.Timedelta(days=2)).to_numpy()
    traps["orders_delivered_before_purchase"] = 25
    bad_appr = rng.choice(np.setdiff1d(remaining, bad_deliv), size=10, replace=False)
    approved_out.iloc[bad_appr] = (purchase.iloc[bad_appr] - pd.Timedelta(hours=3)).to_numpy()
    traps["orders_approved_before_purchase"] = 10

    order_id = _hex_ids(rng, n)
    customer_id = _hex_ids(rng, n)

    status_out = s_.copy()
    messy_status = rng.choice(n, size=int(n * 0.004), replace=False)
    status_out.iloc[messy_status] = [f" {v.upper() if i % 2 else v.capitalize()} "
                                     for i, v in enumerate(status_out.iloc[messy_status])]
    traps["orders_status_whitespace_case"] = len(messy_status)
    orders_customer_id = pd.Series(customer_id)
    padded = rng.choice(n, size=120, replace=False)
    orders_customer_id.iloc[padded] = orders_customer_id.iloc[padded] + "  "
    traps["orders_customer_id_padded"] = 120

    orders = pd.DataFrame({
        "order_id": order_id,
        "customer_id": orders_customer_id,
        "order_status": status_out,
        "order_purchase_timestamp": _fmt(purchase),
        "order_approved_at": _fmt(approved_out),
        "order_delivered_carrier_date": _fmt(carrier_out),
        "order_delivered_customer_date": _fmt(delivered_out),
        "order_estimated_delivery_date": _fmt(estimated),
    })

    # ---------------- customers (one row per order) --------------------------
    cust_zip = zips_df.loc[zip_row, "zip"].to_numpy()
    cust_city = pd.Series(zips_df.loc[zip_row, "city"].to_numpy(), dtype=object)
    cust_state = pd.Series(state, dtype=object)
    messy_state = rng.choice(n, size=int(n * 0.01), replace=False)
    cust_state.iloc[messy_state] = [f" {v.lower()} " for v in cust_state.iloc[messy_state]]
    messy_city = rng.choice(n, size=int(n * 0.008), replace=False)
    cust_city.iloc[messy_city] = ["  " + v.upper().replace(" ", "  ") + " " for v in cust_city.iloc[messy_city]]
    traps["customers_state_whitespace_case"] = len(messy_state)
    traps["customers_city_whitespace_case"] = len(messy_city)
    customers = pd.DataFrame({
        "customer_id": customer_id,
        "customer_unique_id": human_uid[order_human],
        "customer_zip_code_prefix": cust_zip,            # int: leading zeros lost, like Olist
        "customer_city": cust_city,
        "customer_state": cust_state,
    }).sample(frac=1.0, random_state=seed).reset_index(drop=True)

    # ---------------- sellers -------------------------------------------------
    n_sellers = 3_000
    s_states = list(SELLER_STATE_WEIGHTS)
    s_w = np.array([SELLER_STATE_WEIGHTS[s] for s in s_states])
    seller_state = rng.choice(s_states, size=n_sellers, p=s_w / s_w.sum())
    seller_zip_row = pick_zip_rows(seller_state)
    seller_id = _hex_ids(rng, n_sellers)
    sellers = pd.DataFrame({
        "seller_id": seller_id,
        "seller_zip_code_prefix": zips_df.loc[seller_zip_row, "zip"].to_numpy(),
        "seller_city": zips_df.loc[seller_zip_row, "city"].to_numpy(),
        "seller_state": seller_state,
    })
    seller_weight = 1.0 / (rng.permutation(n_sellers) + 4.0) ** 1.05

    # ---------------- categories & products ----------------------------------
    n_products = 32_000
    cat_names = np.array([c[0] for c in CATEGORIES], dtype=object)
    cat_w = np.array([c[2] for c in CATEGORIES], dtype=float)
    cat_price = np.array([c[3] for c in CATEGORIES], dtype=float)
    prod_cat_idx = rng.choice(len(CATEGORIES), size=n_products, p=cat_w / cat_w.sum())
    prod_seller = rng.choice(n_sellers, size=n_products, p=seller_weight / seller_weight.sum())
    prod_base_price = np.round(cat_price[prod_cat_idx] * rng.lognormal(0, 0.55, n_products), 2)
    prod_weight = np.clip(rng.lognormal(np.log(700), 1.0, n_products), 50, 40_000).round()
    product_id = _hex_ids(rng, n_products)
    products = pd.DataFrame({
        "product_id": product_id,
        "product_category_name": cat_names[prod_cat_idx],
        "product_name_lenght": rng.integers(10, 77, n_products).astype(float),
        "product_description_lenght": np.clip(rng.lognormal(6.3, 0.7, n_products), 4, 3990).round(),
        "product_photos_qty": (1 + rng.poisson(1.2, n_products)).astype(float),
        "product_weight_g": prod_weight,
        "product_length_cm": np.clip(rng.normal(30, 15, n_products), 7, 105).round(),
        "product_height_cm": np.clip(rng.lognormal(np.log(13), 0.7, n_products), 2, 105).round(),
        "product_width_cm": np.clip(rng.normal(23, 11, n_products), 6, 118).round(),
    })
    no_cat = rng.choice(n_products, size=int(n_products * 0.019), replace=False)
    products.loc[no_cat, ["product_category_name", "product_name_lenght",
                          "product_description_lenght", "product_photos_qty"]] = np.nan
    traps["products_missing_category"] = len(no_cat)
    traps["products_untranslated_category"] = int(products["product_category_name"].isin(UNTRANSLATED).sum())
    pop = 1.0 / (rng.permutation(n_products) + 1.0) ** 0.85

    # ---------------- order items ---------------------------------------------
    has_items = (status != "unavailable") & ~((status == "canceled") & (rng.random(n) < 0.5)) \
        & (status != "created")
    item_order_idx = np.flatnonzero(has_items)
    n_per = rng.choice([1, 2, 3, 4, 5, 6], size=len(item_order_idx),
                       p=[0.885, 0.085, 0.018, 0.007, 0.003, 0.002])
    while n_per.sum() < min_items:
        n_per[rng.integers(0, len(n_per))] += 1
    oi_order = np.repeat(item_order_idx, n_per)
    oi_first = np.repeat(np.cumsum(n_per) - n_per, n_per)
    oi_seq = np.arange(len(oi_order)) - oi_first + 1
    oi_product = rng.choice(n_products, size=len(oi_order), p=pop / pop.sum())
    same = (oi_seq > 1) & (rng.random(len(oi_order)) < 0.7)
    oi_product = np.where(same, oi_product[oi_first], oi_product)
    oi_price = np.maximum(0.85, np.round(prod_base_price[oi_product] * rng.uniform(0.95, 1.05, len(oi_order)), 2))
    dist = prof_est[oi_order] / 20.0
    oi_freight = np.round(np.maximum(0.0, 6.0 + prod_weight[oi_product] / 1000.0 * 1.8 * dist
                                     + rng.normal(4.0, 3.0, len(oi_order)) * dist), 2)
    ship_base = approved.where(approved.notna(), purchase).to_numpy()[oi_order]
    oi_ship = (pd.Series(ship_base) + _days(6) + pd.to_timedelta(rng.uniform(0, 12, len(oi_order)), unit="h")).dt.floor("s")
    order_items = pd.DataFrame({
        "order_id": order_id[oi_order],
        "order_item_id": oi_seq,
        "product_id": product_id[oi_product],
        "seller_id": seller_id[prod_seller[oi_product]],
        "shipping_limit_date": _fmt(oi_ship),
        "price": oi_price,
        "freight_value": oi_freight,
    })
    pad_pid = rng.choice(len(order_items), size=60, replace=False)
    order_items.loc[pad_pid, "product_id"] = [(" " + v) if i % 2 else (v + " ")
                                              for i, v in enumerate(order_items.loc[pad_pid, "product_id"])]
    up_sid = rng.choice(np.setdiff1d(np.arange(len(order_items)), pad_pid), size=40, replace=False)
    order_items.loc[up_sid, "seller_id"] = order_items.loc[up_sid, "seller_id"].str.upper()
    traps["order_items_product_id_padded"] = 60
    traps["order_items_seller_id_uppercase"] = 40

    # ---------------- payments --------------------------------------------------
    order_value = np.zeros(n)
    np.add.at(order_value, oi_order, oi_price + oi_freight)
    no_items = order_value == 0
    order_value[no_items] = np.round(rng.lognormal(4.7, 0.6, no_items.sum()), 2)
    order_value = np.round(order_value, 2)
    ptype = rng.choice(["credit_card", "boleto", "voucher", "debit_card"], size=n,
                       p=[0.74, 0.195, 0.05, 0.015])
    inst = np.where(ptype == "credit_card",
                    1 + rng.binomial(9, np.clip(order_value / 900.0, 0.02, 0.8)), 1)
    inst = np.where((ptype == "credit_card") & (rng.random(n) < 0.02), 12, inst)
    pay_rows = {"order_id": [], "payment_sequential": [], "payment_type": [],
                "payment_installments": [], "payment_value": []}

    def add(idx, seq, typ, ins, val):
        pay_rows["order_id"].append(order_id[idx])
        pay_rows["payment_sequential"].append(np.full(len(idx), seq) if np.isscalar(seq) else seq)
        pay_rows["payment_type"].append(np.full(len(idx), typ, dtype=object) if isinstance(typ, str) else typ)
        pay_rows["payment_installments"].append(np.full(len(idx), ins) if np.isscalar(ins) else ins)
        pay_rows["payment_value"].append(val)

    split = (ptype == "credit_card") & (rng.random(n) < 0.03)
    multi_voucher = (ptype == "voucher") & (rng.random(n) < 0.12)
    not_defined = np.flatnonzero(status == "canceled")[:3]
    single = ~split & ~multi_voucher
    single[not_defined] = False
    idx = np.flatnonzero(single)
    add(idx, 1, ptype[idx], inst[idx], order_value[idx])
    idx = np.flatnonzero(split)
    v1 = np.round(order_value[idx] * rng.uniform(0.1, 0.5, len(idx)), 2)
    add(idx, 1, "voucher", 1, v1)
    add(idx, 2, "credit_card", inst[idx], np.round(order_value[idx] - v1, 2))
    idx = np.flatnonzero(multi_voucher)
    third = np.round(order_value[idx] / 3.0, 2)
    for seq in (1, 2):
        add(idx, seq, "voucher", 1, third)
    add(idx, 3, "voucher", 1, np.round(order_value[idx] - 2 * third, 2))
    add(not_defined, 1, "not_defined", 1, np.zeros(len(not_defined)))
    order_payments = pd.DataFrame({k_: np.concatenate(v) for k_, v in pay_rows.items()})
    order_payments = order_payments.sample(frac=1.0, random_state=seed + 1).reset_index(drop=True)

    # ---------------- reviews ---------------------------------------------------
    reviewed = np.flatnonzero(rng.random(n) < 0.992)
    r_status = status[reviewed]
    r_deliv = delivered_out.iloc[reviewed]
    r_est = estimated.iloc[reviewed]
    days_vs_est = (r_deliv.dt.normalize() - r_est.dt.normalize()).dt.days.to_numpy()
    probs = {
        "on_time": [0.07, 0.025, 0.075, 0.20, 0.63],
        "late_1_3": [0.24, 0.08, 0.15, 0.18, 0.35],
        "late_4_7": [0.42, 0.10, 0.13, 0.13, 0.22],
        "late_8p": [0.60, 0.10, 0.10, 0.08, 0.12],
        "not_delivered": [0.60, 0.08, 0.10, 0.07, 0.15],
    }
    bucket = np.full(len(reviewed), "not_delivered", dtype=object)
    has_d = (r_status == "delivered") & ~np.isnan(days_vs_est.astype(float))
    dve = np.nan_to_num(days_vs_est.astype(float), nan=0.0)
    bucket[has_d & (dve <= 0)] = "on_time"
    bucket[has_d & (dve > 0) & (dve <= 3)] = "late_1_3"
    bucket[has_d & (dve > 3) & (dve <= 7)] = "late_4_7"
    bucket[has_d & (dve > 7)] = "late_8p"
    bucket[(r_status == "delivered") & ~has_d] = "on_time"
    score = np.zeros(len(reviewed), dtype=int)
    for b, p in probs.items():
        m = bucket == b
        score[m] = rng.choice([1, 2, 3, 4, 5], size=m.sum(), p=p)
    anchor = r_deliv.where(r_deliv.notna(), r_est).dt.normalize()
    creation = anchor + _days(1 + rng.integers(0, 3, len(reviewed)))
    answer = (creation + _days(rng.exponential(2.0, len(reviewed)))
              + pd.to_timedelta(rng.integers(3600, 80_000, len(reviewed)), unit="s")).dt.floor("s")

    def pick_text(pool_pos, pool_neu, pool_neg, prob_base):
        out = np.empty(len(reviewed), dtype=object)
        out[:] = None
        has = rng.random(len(reviewed)) < np.where(score <= 2, prob_base * 1.8, prob_base)
        pos_m, neg_m = has & (score >= 4), has & (score <= 2)
        neu_m = has & (score == 3)
        for m, pool in ((pos_m, pool_pos), (neg_m, pool_neg), (neu_m, pool_neu)):
            out[m] = np.array(pool, dtype=object)[rng.integers(0, len(pool), m.sum())]
        return out

    titles = pick_text(POSITIVE_TITLES, NEUTRAL_TITLES, NEGATIVE_TITLES, 0.12)
    messages = pick_text(POSITIVE_MESSAGES, NEUTRAL_MESSAGES, NEGATIVE_MESSAGES, 0.40)
    blank_msg = rng.choice(len(reviewed), size=int(len(reviewed) * 0.005), replace=False)
    messages[blank_msg] = np.array(["   ", "\t", "  \t "], dtype=object)[np.arange(len(blank_msg)) % 3]
    traps["reviews_whitespace_only_comments"] = len(blank_msg)
    review_id = _hex_ids(rng, len(reviewed))
    reviews = pd.DataFrame({
        "review_id": review_id,
        "order_id": order_id[reviewed],
        "review_score": score,
        "review_comment_title": titles,
        "review_comment_message": messages,
        "review_creation_date": _fmt(creation).to_numpy(),
        "review_answer_timestamp": _fmt(answer).to_numpy(),
    })
    # Trap 1: the same review_id attached to two different orders.
    pairs = rng.choice(len(reviews), size=(700, 2), replace=False)
    reviews.loc[pairs[:, 1], "review_id"] = reviews.loc[pairs[:, 0], "review_id"].to_numpy()
    # Trap 2: re-exported rows with a newer answer timestamp.
    redo_idx = rng.choice(np.setdiff1d(np.arange(len(reviews)), pairs.ravel()), size=300, replace=False)
    redo = reviews.loc[redo_idx].copy()
    redo["review_answer_timestamp"] = _fmt(pd.to_datetime(redo["review_answer_timestamp"])
                                           + _days(rng.integers(1, 4, len(redo))))
    reviews = pd.concat([reviews, redo], ignore_index=True)
    reviews = reviews.sample(frac=1.0, random_state=seed + 2).reset_index(drop=True)
    traps["reviews_duplicate_review_id_rows"] = 700 + 300

    # ---------------- geolocation (many points per zip) ------------------------
    used_by_customers = np.unique(human_zip_row)
    missing_geo = rng.choice(used_by_customers, size=60, replace=False)
    missing_geo = np.union1d(missing_geo, rng.choice(np.unique(seller_zip_row), size=5, replace=False))
    geo_zip_rows = np.setdiff1d(np.arange(len(zips_df)), missing_geo)
    pts = 1 + rng.poisson(4.0, len(geo_zip_rows))
    g_row = np.repeat(geo_zip_rows, pts)
    geolocation = pd.DataFrame({
        "geolocation_zip_code_prefix": zips_df.loc[g_row, "zip"].to_numpy(),
        "geolocation_lat": np.round(zips_df.loc[g_row, "lat"].to_numpy() + rng.normal(0, 0.01, len(g_row)), 14),
        "geolocation_lng": np.round(zips_df.loc[g_row, "lng"].to_numpy() + rng.normal(0, 0.01, len(g_row)), 14),
        "geolocation_city": zips_df.loc[g_row, "city"].to_numpy(),
        "geolocation_state": zips_df.loc[g_row, "state"].to_numpy(),
    })
    non_ascii = np.flatnonzero(geolocation["geolocation_city"].map(lambda c: not c.isascii()).to_numpy())
    moj = rng.choice(non_ascii, size=int(len(geolocation) * 0.02), replace=False)
    geolocation.loc[moj, "geolocation_city"] = [c.encode("utf-8").decode("latin-1")
                                                for c in geolocation.loc[moj, "geolocation_city"]]
    outliers = rng.choice(len(geolocation), size=int(len(geolocation) * 0.001), replace=False)
    geolocation.loc[outliers, "geolocation_lat"] = rng.uniform(38.0, 42.0, len(outliers))
    geolocation.loc[outliers, "geolocation_lng"] = rng.uniform(-9.5, -7.0, len(outliers))
    geolocation = geolocation.sample(frac=1.0, random_state=seed + 3).reset_index(drop=True)
    traps["geolocation_mojibake_city"] = len(moj)
    traps["geolocation_coordinate_outliers"] = len(outliers)
    traps["zip_prefixes_missing_from_geolocation"] = len(missing_geo)

    # ---------------- translation -----------------------------------------------
    translation = pd.DataFrame(
        [(pt, en) for pt, en, _, _ in CATEGORIES if pt not in UNTRANSLATED],
        columns=["product_category_name", "product_category_name_english"],
    )

    # ---------------- write files -----------------------------------------------
    paths = {t: out_dir / f for t, f in OLIST_FILES.items()}
    translation.to_csv(paths["product_category_name_translation"], index=False, encoding="utf-8-sig")
    geolocation.to_csv(paths["geolocation"], index=False, encoding="utf-8")
    customers.to_csv(paths["customers"], index=False, encoding="utf-8")
    sellers.to_csv(paths["sellers"], index=False, encoding="cp1252")        # LATIN1 trap
    products.to_csv(paths["products"], index=False, encoding="utf-8", float_format="%.0f")
    orders.to_csv(paths["orders"], index=False, encoding="utf-8")
    order_items.to_csv(paths["order_items"], index=False, encoding="utf-8")
    order_payments.to_csv(paths["order_payments"], index=False, encoding="utf-8")
    traps["reviews_latin1_lines"] = _write_mixed_encoding_csv(reviews, paths["order_reviews"], rng)
    traps["sellers_file_cp1252_encoded"] = 1
    traps["translation_file_utf8_bom"] = 1

    counts = {
        "product_category_name_translation": len(translation), "geolocation": len(geolocation),
        "customers": len(customers), "sellers": len(sellers), "products": len(products),
        "orders": len(orders), "order_items": len(order_items),
        "order_payments": len(order_payments), "order_reviews": len(reviews),
    }
    summary = {"seed": seed, "out_dir": str(out_dir), "row_counts": counts, "traps": traps,
               "unique_customers": int(n_humans), "seconds": round(time.perf_counter() - t0, 2)}
    if verbose:
        print(f"[synthetic] wrote 9 Olist CSVs to {out_dir} in {summary['seconds']}s")
        for t, c in counts.items():
            print(f"[synthetic]   {t:<36} {c:>9,}")
        print(f"[synthetic] dirty-data traps: {sum(traps.values()):,} cells/rows across {len(traps)} trap types")
    return summary


def _write_mixed_encoding_csv(df: pd.DataFrame, path: Path, rng: np.random.Generator) -> int:
    """UTF-8 CSV where ~120 records containing accents are encoded as LATIN1 instead."""
    header = io.StringIO()
    csv.writer(header, lineterminator="\n").writerow(df.columns)
    candidates = np.flatnonzero(
        (df["review_comment_message"].fillna("") + df["review_comment_title"].fillna(""))
        .map(lambda s: not s.isascii()).to_numpy())
    latin_rows = set(rng.choice(candidates, size=min(120, len(candidates)), replace=False).tolist())
    with open(path, "wb") as fh:
        fh.write(header.getvalue().encode("utf-8"))
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        for i, row in enumerate(df.itertuples(index=False, name=None)):
            buf.seek(0)
            buf.truncate(0)
            writer.writerow(["" if v is None or (isinstance(v, float) and np.isnan(v)) else v for v in row])
            fh.write(buf.getvalue().encode("latin-1" if i in latin_rows else "utf-8"))
    return len(latin_rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic Olist CSVs with dirty-data traps.")
    parser.add_argument("--out", type=Path, default=SYNTHETIC_DIR)
    parser.add_argument("--orders", type=int, default=100_000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    generate(args.out, args.orders, args.seed)


if __name__ == "__main__":
    main()
