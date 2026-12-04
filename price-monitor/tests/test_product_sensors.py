import json
from datetime import datetime, timedelta, timezone

import pytest

from price_monitor import product_sensors as sensors
from price_monitor import run_bug_hunter as hunter
from price_monitor import sensor_verification as verify
from price_monitor.signal_history import canonical_url, iso, merge_signals
from price_monitor.utils import advertised_prices

NOW = datetime(2026, 12, 4, 17, tzinfo=timezone.utc)
TITLE = "Console Sony PlayStation 5 Slim 1TB"
STORE = "https://www.amazon.com.br/Console-Sony/dp/B0ABCDEFG1"
SOURCE = {"type": "telegram", "url": "https://t.me/s/test", "name": "La Promotion"}


def signal(source="La Promotion", hours=0, price=449.0, url=STORE, post=1, title=TITLE):
    return dict(source=source, title=title, text=title, price=price, original_price=None,
                currency="BRL", coupon=None, kind="product", external_bug=True,
                url=url, post_url=f"https://t.me/{source.replace(' ', '')}/{post}",
                store_hint="Amazon Brasil", collected_at=iso(NOW), published_at=iso(NOW - timedelta(hours=hours)))


@pytest.mark.parametrize(("post", "expected_price", "before"), [
    ("De R$ 2.999 por R$ 2.399 ou 10x de R$ 239,90", 2399, 2999),
    ("10× de R$ 239,90 ou R$ 2.399 à vista", 2399, None),
    ("Frete R$ 29,90. Produto por R$ 2.399", 2399, None),
    ("Fone R$ 99,90 + frete a partir de R$ 12,00", 99.9, None),
    ("Frete grátis por R$ 99,90", 99.9, None),
    ("Preço: R$ 199,90 com R$ 8 de cashback", 199.9, None),
    ("Cupom de R$ 20 em compras acima de R$ 200", None, None),
    ("10% OFF em compras até R$ 1.000: CUPOMAPPNATALINO", None, None),
    ("Só 12x de R$ 18,50", None, None),
    ("256 GB R$ 700 / 512 GB R$ 900", None, None),
    ("Preço: R$ 150\nFrete grátis", 150, None),
    ("Produto com frete\nR$ 99,90", 99.9, None),
    ("R$ 499,90 no Pix ou R$ 525 no cartão", 499.9, None),
])
def test_message_prices(post, expected_price, before):
    assert advertised_prices(post) == (expected_price, before)


def test_real_channel_formats_and_coupons():
    html = """<div class="tgme_widget_message" data-post="Pechinchou/52">
      <div class="tgme_widget_message_text">CORRE AGORA!<br>•⁠ Console Sony PlayStation 5 Slim 1TB
      <br>🔥 R$ 449 Pix<br>Achado Mercado Livre<br><a href="https://pechin.co/55">Oferta</a>
      <br>➡ Cupom: EXCLUSIVONOMELI</div><time datetime="2026-12-04T17:00:00Z"></time></div>"""
    row, = sensors.telegram_rows(html.encode(), "Pechinchou", NOW)
    assert (row["title"], row["price"], row["coupon"], row["store_hint"]) == (TITLE, 449, "EXCLUSIVONOMELI", "Mercado Livre")
    html = """<div class="tgme_widget_message" data-post="LaPromotion/5"><div class="tgme_widget_message_text">
    🔥 <b>Cupom no APP Magalu</b><br>10% OFF em compras até R$ 1000: <code>CUPOMAPPNATALINO</code></div></div>"""
    row, = sensors.telegram_rows(html.encode(), "La Promotion", NOW)
    assert (row["kind"], row["price"], row["coupon"]) == ("coupon", None, "CUPOMAPPNATALINO")
    assert sensors._coupon("cupom: ABAIXO") is None
    assert sensors._coupon("cupom exclusivo para você") is None
    assert sensors._coupon("Use o cupom LU200") == "LU200"


def test_rss_and_atom():
    rss = b"""<rss><channel><item><title>Moto G86 cai para R$ 1.869</title>
    <description>Sai por R$ 1.869,10 no Magalu com o cupom LU200</description>
    <link>https://loja.example/oferta</link><pubDate>Fri, 04 Dec 2026 09:40:00 -0300</pubDate></item>
    <item><title>Editorial sem oferta</title></item></channel></rss>"""
    row, = sensors.rss_rows(rss, "Oficina da Net", NOW)
    assert row["price"] == 1869.10 and row["coupon"] == "LU200"
    assert row["published_at"] == "2026-12-04T12:40:00Z"
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Caneta por R$ 20</title>
    <link rel="self" href="https://example.org/atom"/><link rel="alternate" href="https://example.org/1"/>
    <updated>2026-12-04T10:00:00Z</updated></entry></feed>"""
    assert sensors.rss_rows(atom, "RSS", NOW)[0]["url"] == "https://example.org/1"
    with pytest.raises(ValueError):
        sensors.telegram_rows(b"<html>Access denied</html>", "Canal", NOW)


def test_canonical_urls_keep_the_seller_and_variation():
    assert canonical_url(STORE + "?tag=af1&utm_source=canal") == canonical_url("https://amazon.com.br/dp/B0ABCDEFG1")
    assert canonical_url(STORE + "?seller=Loja1") != canonical_url(STORE + "?seller=Loja2")
    assert canonical_url("https://loja.example/item?id=5") != canonical_url("https://loja.example/item?id=6")
    assert canonical_url(STORE + "#variation_id=12") != canonical_url(STORE + "#variation_id=13")


def test_cross_channel_drop_repost_recovery_and_expiry():
    first = signal(hours=3, price=649)
    second = signal("Promobit", 2, 449, STORE + "?tag=outra", 2)
    rows = merge_signals([second, first], [], NOW)
    row, = rows
    assert (row["price"], row["previous_price"], row["origins"]) == (449, 649, ["La Promotion", "Promobit"])
    changed = row["price_changed_at"]
    repost = signal("Pechinchou", 1, 449, "https://amzn.to/42", 3)
    again, = merge_signals([repost, second, first], rows, NOW)
    assert again["price_changed_at"] == changed and len(again["publications"]) == 3
    assert again["offer_key"] == row["offer_key"]
    retained, = merge_signals([], [again], NOW + timedelta(hours=1))
    assert retained["origins"] == again["origins"] and retained["price"] == 449
    higher = signal("Promobit", 0, 599, STORE, 4)
    fresh, = merge_signals([higher], [again], NOW)
    assert (fresh["price"], fresh["previous_price"]) == (599, None)
    assert merge_signals([], [again], NOW + timedelta(hours=25)) == []


def test_different_models_and_sellers_never_merge_on_the_same_title():
    a = signal(url=STORE + "?seller=a")
    b = signal("Outro", url=STORE + "?seller=b")
    c = signal("Indefinido", url="https://amzn.to/naoIdentificado")
    assert len(merge_signals([a, b, c], [], NOW)) == 3


def test_same_post_edited_and_repolled():
    old, = merge_signals([signal(hours=1, price=600)], [], NOW)
    edited = signal(hours=1, price=450)
    after, = merge_signals([edited], [old], NOW)
    replay, = merge_signals([edited], [after], NOW + timedelta(minutes=15))
    assert after["price_changed_at"] == replay["price_changed_at"] == iso(NOW)
    assert replay["previous_price"] == 600


def test_simultaneous_publications_dont_retrigger_a_drop_on_every_run():
    batch = [signal("A", price=649), signal("B", price=449)]
    first = merge_signals(batch, [], NOW)
    repeated, = merge_signals(batch, first, NOW + timedelta(minutes=15))
    assert repeated["price_changed_at"] == first[0]["price_changed_at"] == iso(NOW)


def test_partial_outage_and_old_format_do_not_promote_coupon_limits(monkeypatch):
    old = signal(hours=1, price=1000, title="Cupom no APP Magalu")
    old["text"] = "Cupom no APP Magalu\n10% OFF em compras até R$ 1000:\nCUPOMAPPNATALINO"
    def collect(source, now):
        if source["name"] == "La Promotion":
            return [], {"ok": False, "items": 0, "message": "indisponível"}
        return [signal("Promobit", price=600)], {"ok": True, "items": 1}
    monkeypatch.setattr(sensors, "_collect", collect)
    out = sensors.build_sensor_feed({"signals": [old]}, sources=[SOURCE, dict(SOURCE, name="Promobit")], now=NOW)
    assert out["signal_count"] == 2 and out["sources"]["La Promotion"]["ok"] is False
    coupon, = [r for r in out["signals"] if r["kind"] == "coupon"]
    assert coupon["price"] is None and coupon["coupon"] == "CUPOMAPPNATALINO"


def shop_html(price=449, availability="InStock", title=TITLE, typ="Offer", currency="BRL"):
    data = {"@type": "Product", "name": title, "url": STORE,
            "offers": {"@type": typ, "price": price, "priceCurrency": currency,
                       "availability": "https://schema.org/" + availability}}
    return ('<script type="application/ld+json">' + json.dumps(data) + '</script>').encode()


def test_only_the_product_offer_confirms_price_and_stock():
    row = signal()
    assert verify.listed_price_matches(shop_html(), STORE, row)
    for html in (shop_html(price=445), shop_html(availability="OutOfStock"), shop_html(title="Capa protetora"),
                 shop_html(currency="USD"), shop_html(typ="AggregateOffer"), b"<p>Frete R$ 449</p>"):
        assert not verify.listed_price_matches(html, STORE, row)
    assert not verify.listed_price_matches(shop_html(), STORE + "?seller=other", row)
    assert not verify.link_kind("https://www.amazon.com.br.example.org/dp/B0ABCDEFG1")
    assert not verify.link_kind("https://amzn.to:8081/deal")
    assert not verify.listed_price_matches(shop_html(title="Console Sony PlayStation 5 Slim 2TB"), STORE, row)


def test_pipeline_retains_source_and_limits_unverified_claims(monkeypatch, tmp_path):
    feed_path = tmp_path / "signals.json"
    monkeypatch.setattr(hunter, "SENSOR_OUTPUT", feed_path)
    monkeypatch.setattr(hunter, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(hunter, "BUG_OUTPUT", tmp_path / "bugs.json")
    monkeypatch.setattr(hunter, "CURRENT_PATH", tmp_path / "current.json")
    monkeypatch.setattr(hunter, "scan_markets", lambda slot: ([], {}))
    incoming = [449, 449, 350]
    def build(previous, now):
        row = signal("Promobit", price=incoming.pop(0))
        row["published_at"] = iso(now)
        return {"signals": merge_signals([row], previous.get("signals", []), now), "signal_count": 1}
    monkeypatch.setattr(hunter, "build_sensor_feed", build)
    monkeypatch.setattr(hunter, "verify_signal", lambda row: (row, "loja não confirmou"))
    for expected_fresh in (True, False, True):
        assert hunter.main() == 0
        result = json.loads((tmp_path / "bugs.json").read_text())
        bug, = result["bugs"]
        assert bug["external_source"] == "Promobit" and bug["fresh"] is expected_fresh
        assert result["confirmed_count"] == 0 and bug["bug_score"] < 70 and not bug["available"]
    assert bug["previous_price"] == 449


def test_catalog_match_needs_same_price_and_recent_store_check():
    sig, = merge_signals([signal()], [], NOW)
    feed = {"signals": [sig]}
    product = dict(url=STORE + "?tag=aff", price=449, category="Games", strict_highlight=True)
    catalog = {"products": [product], "generated_at": iso(NOW)}
    hunter.enrich_signals(feed, catalog, [], NOW)
    assert sig["radar_url"] == product["url"] and sig["revalidated"]
    hunter.enrich_signals(feed, catalog, [], NOW + timedelta(hours=7))
    assert not sig["revalidated"]
    product["price"] = 470
    hunter.enrich_signals(feed, catalog, [], NOW)
    assert sig["radar_url"] is None and not sig["revalidated"]
