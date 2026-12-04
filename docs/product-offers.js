function offerText(value) {
  return String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}

function productSignalOrigins(row) {
  return row.origins || (row.source ? [row.source] : []);
}

function priceChange(row) {
  return row.previous_price > row.price
    ? '<br><small class="official-note">Baixou de ' + esc(money(row.previous_price)) + '</small>'
    : '';
}

function catalogOffers() {
  const rows = (data.products || []).map(row => ({ ...row }));
  const byUrl = new Map(rows.map(row => [row.url, row]));
  for (const signal of productSensorData.signals || []) {
    if (signal.kind !== 'product' || !(signal.price > 0)) continue;
    const retail = byUrl.get(signal.radar_url);
    if (retail && retail.price === signal.price) {
      retail.origins = [...new Set([...(retail.origins || []), ...productSignalOrigins(signal)])];
      retail.coupon ||= signal.coupon;
      continue;
    }
    const previous = signal.previous_price || signal.original_price;
    const savings = previous > signal.price ? previous - signal.price : 0;
    rows.push({
      ...signal, sensor_only: true, origins: productSignalOrigins(signal),
      source: signal.store_hint || signal.source, store_name: signal.store_hint,
      url: signal.verified_url || signal.url, reference_price: previous,
      reference_kind: signal.previous_price ? 'publicação anterior' : previous ? 'preço anunciado' : '',
      difference_pct: savings ? 100 * savings / previous : 0, savings
    });
  }
  return rows;
}

function filteredOffers() {
  const terms = offerText($('#q').value).trim().split(/\s+/).filter(Boolean);
  const source = $('#source').value, category = $('#category').value;
  const min = Number($('#minPrice').value), max = Number($('#maxPrice').value);
  const difference = Number($('#minDiff').value), sort = $('#sort').value;
  const rows = catalogOffers().filter(row => {
    if (view === 'radar' && (row.sensor_only || !(row.difference_pct > 0 || row.highlighted))) return false;
    const haystack = offerText([row.title, row.source, row.store_name, row.category, row.coupon,
      ...(row.watch_terms || []), ...(row.origins || [])].filter(Boolean).join(' '));
    return terms.every(term => haystack.includes(term)) && (!source || source === row.source)
      && (!category || row.category === category) && row.price >= min && (!max || row.price <= max)
      && (row.difference_pct || 0) >= difference;
  });
  if (sort === 'priceAsc') return rows.sort((a, b) => a.price - b.price);
  if (sort === 'priceDesc') return rows.sort((a, b) => b.price - a.price);
  if (sort === 'name') return rows.sort((a, b) => a.title.localeCompare(b.title, 'pt-BR'));
  return rows.sort((a, b) => (b.difference_pct || 0) - (a.difference_pct || 0));
}

function catalogFilters() {
  const rows = catalogOffers(), configured = data.configured_sources || defaultSources;
  $('#productCount').textContent = rows.length;
  $('#sourceCount').textContent = configured.length + Object.keys(productSensorData.sources || {}).length;
  fillSelect($('#source'), [...configured, ...(data.filters?.sources || []), ...rows.map(x => x.source)], 'Todas as lojas');
  fillSelect($('#category'), [...(data.filters?.categories || []), ...rows.map(x => x.category)], 'Todas as categorias');
}

function catalogOriginNote(row) {
  return row.origins?.length ? '<br><small>' + esc(row.origins.join(' · ')) + '</small>' : '';
}

function sensorStatus(row) {
  if (row.revalidated) return '<span class="badge strict">Conferido na loja</span>';
  if (row.external_bug) return '<span class="badge">BUG citado pela fonte</span>';
  return '<span class="badge">Publicado pela fonte</span>';
}

function drawOfferSensors() {
  hideProductPanels();
  $('#productSensorPanel').hidden = false;
  const kind = $('#productSensorKind').value, filter = $('#productSensorBug').value;
  const source = $('#productSensorSource').value;
  const terms = offerText($('#productSensorQuery').value).trim().split(/\s+/).filter(Boolean);
  const body = $('#productSensorRows');
  body.replaceChildren();
  for (const row of productSensorData.signals || []) {
    const origins = productSignalOrigins(row);
    if (kind && kind !== row.kind || source && !origins.includes(source)) continue;
    if (filter === 'bug' && !row.external_bug || filter === 'drop' && !(row.previous_price > row.price)) continue;
    const haystack = offerText([row.title, row.text, row.store_hint, row.coupon, ...origins].join(' '));
    if (!terms.every(term => haystack.includes(term))) continue;
    const date = row.published_at ? new Date(row.published_at).toLocaleString('pt-BR') : '';
    const tr = document.createElement('tr');
    tr.innerHTML = `<td class="prod"><b>${esc(row.title)}</b><small>${esc(origins.join(' · '))} · ${esc(date)}</small></td>
      <td class="price">${money(row.price)}${priceChange(row)}</td>
      <td>${row.coupon ? '<span class="coupon-code">' + esc(row.coupon) + '</span>' : '—'}</td>
      <td>${esc(row.store_hint || '')}</td><td>${sensorStatus(row)}</td>
      <td><a class="btn" href="${esc(safe(row.verified_url || row.url))}" target="_blank" rel="noopener">Abrir</a></td>`;
    body.append(tr);
  }
  $('#productSensorEmpty').hidden = body.childElementCount > 0;
}

function updateOfferSensors() {
  const entries = Object.entries(productSensorData.sources || {});
  $('#productSensorCount').textContent = productSensorData.signal_count || 0;
  $('#productSensorBugCount').textContent = productSensorData.bug_marked_count || 0;
  $('#productSensorCouponCount').textContent = productSensorData.coupon_count || 0;
  $('#productSensorSourceCount').textContent = entries.filter(([,info]) => info.ok).length + '/' + entries.length;
  fillSelect($('#productSensorSource'), entries.map(([name]) => name), 'Todas as fontes');
  const box = $('#productSensorHealth');
  box.replaceChildren();
  for (const [name, info] of entries) {
    const pill = document.createElement('span');
    pill.className = 'source-pill ' + (info.ok ? 'ok' : 'bad');
    pill.textContent = name + ' · ' + (info.ok ? info.items + ' lidos' : 'indisponível');
    if (info.message) pill.title = info.message;
    box.append(pill);
  }
  catalogFilters();
}
