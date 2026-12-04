from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "docs" / "index.html"


def install_multisource_panel(html: str) -> str:
    if 'id="productSensorSource"' in html:
        return html
    old_filter = "fillSelect($('#source'),[...configured,...(data.filters?.sources||[]),...ps.map(x=>x.source)],'Todas as lojas');fillSelect($('#category'),data.filters?.categories||ps.map(x=>x.category),'Todas as categorias');"
    changes = {
        '<script>\nconst $=': '<script src="./product-offers.js"></script>\n<script>\nconst $=',
        '<span>Fonte</span><b>La Promotion</b>': '<span>Fontes respondendo</span><b id="productSensorSourceCount">—</b>',
        '<select id="productSensorKind">': '<select id="productSensorSource" aria-label="Fonte da publicação"><option value="">Todas as fontes</option></select><select id="productSensorKind" aria-label="Tipo de sinal">',
        '<select id="productSensorBug">': '<select id="productSensorBug" aria-label="Filtrar sinais"><option value="drop">Quedas de preço</option>',
        '<option value="drop">Quedas de preço</option><option value="">Todos os sinais</option>': '<option value="">Todos os sinais</option><option value="drop">Quedas de preço</option>',
        '.sensor-filters{grid-template-columns:1.2fr 2fr 1fr}': '.sensor-filters{grid-template-columns:1fr 1fr 1.8fr 1fr}',
        '<div class="note"><b>Benchmark:</b> a La Promotion entra como sensor público. Um post externo não vira confirmação automática; ele serve para medir onde nosso scanner ainda está cego e para reagir rapidamente a uma oferta nova.</div>': '<div class="source-row" id="productSensorHealth"></div><div class="note">As publicações ficam visíveis por 24 horas. A confirmação exige que a loja informe o mesmo preço e disponibilidade.</div>',
        "['productSensorKind','productSensorQuery','productSensorBug']": "['productSensorSource','productSensorKind','productSensorQuery','productSensorBug']",
        'placeholder="Produto, modelo ou loja…"': 'aria-label="Buscar ofertas" placeholder="Produto, modelo, loja ou cupom…"',
        'function statusBadges(x){let a=[];': 'function statusBadges(x){if(x.sensor_only)return sensorStatus(x)+catalogOriginNote(x);let a=[];',
        "return a.join('')}\nfunction products(": "return a.join('')+catalogOriginNote(x)}\nfunction products(",
        old_filter: 'catalogFilters();',
        '${money(x.price)}</td><td class="ref">${money(x.baseline_price': '${money(x.price)}${priceChange(x)}</td><td class="ref">${money(x.baseline_price',
        '${safe(x.url)}" target="_blank" rel="noopener">Abrir</a>${x.post_url?': '${safe(x.verified_url||x.url)}" target="_blank" rel="noopener">Abrir</a>${x.post_url?',
    }
    for old, new in changes.items():
        if old not in html:
            raise ValueError(f"Marcador do painel ausente: {old[:75]}")
        html = html.replace(old, new, 1)
    for name, call in (('products', 'return filteredOffers()'), ('renderProductSensors', 'drawOfferSensors()'),
                       ('productSensorMetrics', 'updateOfferSensors()')):
        html, count = re.subn(rf'^function {name}\(\)\{{[^\n]*\}}$', f'function {name}(){{{call}}}', html, count=1, flags=re.M)
        if count != 1:
            raise ValueError(f"Função do painel ausente: {name}")
    return html


def main() -> None:
    html = PATH.read_text(encoding="utf-8")
    if 'id="productUpdated"' not in html:
        html = html.replace('<main id="productsApp">', '<main id="productsApp">\n  <span id="productUpdated" hidden></span>', 1)
    html = install_multisource_panel(html)
    required = [
        'id="productBugPanel"', 'id="productBugRows"', 'id="productSensorPanel"',
        'id="productSensorRows"', 'id="productCouponPanel"', 'id="productCouponRows"',
        'id="productBugUpdated"', 'id="productTabs"', 'id="productUpdated"',
        'id="productSensorSource"', 'src="./product-offers.js"', 'id="productSensorHealth"',
    ]
    missing = [item for item in required if item not in html]
    if missing:
        raise RuntimeError("IDs ausentes no painel: " + ", ".join(missing))
    PATH.write_text(html, encoding="utf-8")
    print("Painel de produtos finalizado.")


if __name__ == "__main__":
    main()
