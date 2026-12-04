"""Confere um anúncio externo com a oferta publicada pela própria loja."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from .bug_rules import score_product
from .fast_market_scan import SOURCES
from .signal_history import SHORT_DOMAINS, canonical_url, host_of, store_for, web_url
from .utils import normalize_text


RETAIL_PATHS = {cfg["host"]: cfg["product"] for cfg in SOURCES.values()}
RETAIL_PATHS.update({"kabum.com.br": re.compile(r"^/produto/\d+"),
                     "terabyteshop.com.br": re.compile(r"^/produto/\d+")})
FORWARDERS = SHORT_DOMAINS | {"www.pechinchou.com.br", "pechinchou.com.br", "www.promobit.com.br", "promobit.com.br"}


def link_kind(url: str) -> str:
    valid = web_url(url)
    if not valid:
        return ""
    parsed = urlsplit(valid)
    if parsed.port not in (443, None):
        return ""
    host = host_of(valid)
    for domain, pattern in RETAIL_PATHS.items():
        if (host == domain or host.endswith("." + domain)) and pattern.search(parsed.path):
            return "product"
    return "redirect" if host in FORWARDERS else ""


def _products(node):
    if isinstance(node, list):
        for child in node:
            yield from _products(child)
    if isinstance(node, dict):
        types = node.get("@type", [])
        if "Product" in (types if isinstance(types, list) else [types]):
            yield node
        for key in ("@graph", "mainEntity"):
            if key in node:
                yield from _products(node[key])


def _same_item(title: str, name: str) -> bool:
    def terms(value):
        return {x for x in normalize_text(value).split() if len(x) > 2 and x not in {"com", "para", "por", "uma", "sem"}}
    a, b = terms(title), terms(name)
    normalized = [normalize_text(value) for value in (title, name)]
    for pattern in (r"\b(\d+)\s*(gb|tb|ml|kg|volts?)\b",
                    r"\b(iphone|rtx|rx|galaxy\s*[as]|playstation)\s*(\d+)\b"):
        left, right = (set(re.findall(pattern, value)) for value in normalized)
        if left and right and not left.intersection(right):
            return False
    return len(a & b) >= 2 and len(a & b) >= len(a) / 2


def listed_price_matches(html: bytes, url: str, row: dict) -> bool:
    page = BeautifulSoup(html, "html.parser", from_encoding="utf-8")
    products = []
    for script in page.select('script[type="application/ld+json"]'):
        try:
            products.extend(_products(json.loads(script.get_text())))
        except (ValueError, TypeError):
            continue
    target = canonical_url(url)
    expected = Decimal(str(row["price"]))
    for product in products:
        advertised_url = product.get("url") or str(product.get("@id") or "").split("#")[0]
        if advertised_url:
            if not isinstance(advertised_url, str) or canonical_url(urljoin(url, advertised_url)) != target:
                continue
        elif len(products) != 1:
            continue
        if not _same_item(row["title"], product.get("name") or ""):
            continue
        offers = product.get("offers") or []
        for offer in offers if isinstance(offers, list) else [offers]:
            if not isinstance(offer, dict) or offer.get("@type") != "Offer":
                continue
            if offer.get("url") and canonical_url(urljoin(url, offer["url"])) != target:
                continue
            available = str(offer.get("availability", "")).split("/")[-1]
            if available not in {"InStock", "LimitedAvailability"} or offer.get("priceCurrency") != "BRL":
                continue
            try:
                value = Decimal(str(offer.get("price")).replace(",", "."))
            except InvalidOperation:
                continue
            if value == expected:
                return True
    return False


def verify_signal(row: dict) -> tuple[dict, str | None]:
    url = row["url"]
    for _ in range(5):
        kind = link_kind(url)
        if not kind:
            break
        with requests.get(url, allow_redirects=False, timeout=(4, 6), stream=True,
                          headers={"User-Agent": "Viagens-Ofertas/1.0"}) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                continue
            if kind != "product" or response.status_code != 200:
                break
            content = bytearray()
            for chunk in response.iter_content(64 * 1024):
                content.extend(chunk)
                if len(content) > 3_000_000:
                    return row, "Aguardando confirmação na loja"
            if listed_price_matches(bytes(content), url, row):
                source = store_for(url)
                row.update(score_product(title=row["title"], price=row["price"], original_price=row.get("original_price"),
                                         source=source, revalidated=True, external_bug_signal=row.get("external_bug", False)))
                row.update(source=source, store_name=source, revalidated=True, available=True,
                           verified_url=url, verification_note="Preço e disponibilidade conferidos na loja")
                return row, None
            break
    return row, "Preço e disponibilidade ainda sem confirmação na loja"
