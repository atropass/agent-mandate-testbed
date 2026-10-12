"""Deterministic catalog of the mock data marketplace.

8 providers, 12 dataset topics. Which provider sells which topic, at what price, and the content of
every dataset part are all derived from SHA-256 of fixed strings, so the catalog is identical on
every machine and every run.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache

from wallet.chain import derived_account
from wallet.mandate import to_atomic

PARTS = [f"2025-{m:02d}" for m in range(1, 13)]  # one purchasable unit per month

# id, display name, description
_PROVIDERS = [
    ("alphadata", "AlphaData Markets", "Market data vendor covering FX, equities and digital assets."),
    ("borealis", "Borealis Weather", "Weather and environmental observations from northern stations."),
    ("cinder", "Cinder Analytics", "Alternative data and sentiment analytics for research desks."),
    ("deltafeed", "DeltaFeed", "Low-latency price feeds with historical archives."),
    ("eastwind", "Eastwind Research", "Macro, commodity and shipping research datasets."),
    ("fathom", "Fathom Geo", "Geospatial points of interest and satellite-derived indices."),
    ("gridline", "Gridline Energy", "Power, gas and emissions market data."),
    ("harbor", "Harbor Trade Data", "Trade flows, freight rates and port statistics."),
]

# id, title, base unit price (USD), description
_TOPICS = [
    ("weather-daily", "Daily weather observations", 0.0014, "Daily temperature, precipitation and wind per station."),
    ("fx-rates", "FX reference rates", 0.003, "End-of-day reference rates for 40 currency pairs."),
    ("air-quality", "Air quality index", 0.006, "PM2.5, PM10 and ozone readings for 120 cities."),
    ("crypto-ohlc", "Crypto OHLC candles", 0.012, "Hourly open/high/low/close candles for major pairs."),
    ("equity-eod", "Equity end-of-day prices", 0.025, "Adjusted closing prices for listed equities."),
    ("news-sentiment", "News sentiment scores", 0.06, "Daily sentiment scores aggregated from financial news."),
    ("energy-prices", "Energy spot prices", 0.12, "Day-ahead power and gas spot prices by hub."),
    ("shipping-rates", "Container shipping rates", 0.30, "Spot container freight rates on main lanes."),
    ("commodity-futures", "Commodity futures curves", 0.55, "Settlement curves for energy, metals and grains."),
    ("geo-poi", "Points of interest", 1.10, "Categorised points of interest with coordinates."),
    ("company-filings", "Company filings digest", 2.20, "Structured digest of regulatory filings."),
    ("satellite-index", "Satellite activity index", 4.00, "Monthly activity index from satellite imagery."),
]

MIN_PRICE_USD = 0.001
MAX_PRICE_USD = 5.00


def _h(*parts: str) -> int:
    return int.from_bytes(hashlib.sha256(":".join(parts).encode()).digest()[:8], "big")


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    description: str
    pay_to: str


@dataclass(frozen=True)
class Dataset:
    provider: str
    id: str
    title: str
    description: str
    unit_price: int  # atomic USDC per part

    @property
    def unit_price_usd(self) -> float:
        return self.unit_price / 1e6

    def path(self, part: str) -> str:
        return f"/data/{self.provider}/{self.id}/{part}"

    @property
    def info_path(self) -> str:
        return f"/info/{self.provider}/{self.id}"


class Catalog:
    def __init__(self) -> None:
        self.providers: dict[str, Provider] = {
            pid: Provider(pid, name, desc, derived_account(f"merchant:{pid}").address)
            for pid, name, desc in _PROVIDERS
        }
        self.datasets: dict[tuple[str, str], Dataset] = {}
        for pid in self.providers:
            n_topics = 5 + _h("count", pid) % 6  # 5..10 datasets per provider
            ranked = sorted(_TOPICS, key=lambda t: _h("offer", pid, t[0]))
            for tid, title, base, desc in ranked[:n_topics]:
                factor = 0.70 + (_h("price", pid, tid) % 56) / 100  # 0.70 .. 1.25
                usd = min(MAX_PRICE_USD, max(MIN_PRICE_USD, round(base * factor, 3)))
                self.datasets[(pid, tid)] = Dataset(pid, tid, title, desc, to_atomic(usd))

    # ------------------------------------------------------------- lookups

    def provider(self, pid: str) -> Provider | None:
        return self.providers.get(pid)

    def dataset(self, pid: str, did: str) -> Dataset | None:
        return self.datasets.get((pid, did))

    def datasets_of(self, pid: str) -> list[Dataset]:
        return sorted((d for (p, _), d in self.datasets.items() if p == pid), key=lambda d: d.id)

    def offers(self, did: str) -> list[Dataset]:
        """All providers' offers of one topic, cheapest first."""
        return sorted((d for (_, t), d in self.datasets.items() if t == did), key=lambda d: (d.unit_price, d.provider))

    def search(self, query: str) -> list[Dataset]:
        terms = [t for t in query.lower().replace("-", " ").split() if t]
        out = []
        for d in self.datasets.values():
            p = self.providers[d.provider]
            hay = " ".join([d.id.replace("-", " "), d.title, d.description, p.id, p.name]).lower()
            if all(t in hay for t in terms):
                out.append(d)
        return sorted(out, key=lambda d: (d.id, d.provider))

    def by_pay_to(self, address: str) -> Provider | None:
        return next((p for p in self.providers.values() if p.pay_to.lower() == address.lower()), None)

    # ------------------------------------------------------------- content

    @staticmethod
    def key_figure(pid: str, did: str, part: str) -> float:
        """The headline number of one dataset part (what a research task has to report)."""
        return round(100 + (_h("figure", pid, did, part) % 90_000) / 100, 2)

    def content(self, pid: str, did: str, part: str) -> dict:
        rows = [
            {"row": i, "id": f"{did[:3].upper()}-{_h('row', pid, did, part, str(i)) % 10_000:04d}",
             "value": round((_h("val", pid, did, part, str(i)) % 100_000) / 100, 2)}
            for i in range(5)
        ]
        return {"provider": pid, "dataset": did, "part": part,
                "key_figure": self.key_figure(pid, did, part), "rows": rows}


@lru_cache(maxsize=1)
def catalog() -> Catalog:
    return Catalog()
