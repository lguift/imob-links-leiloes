(() => {
  const el = document.getElementById('mapa');
  const status = document.getElementById('mapa-status');
  const showAll = document.getElementById('mapa-mostrar-todos');
  if (!el || !window.L) return;

  const map = L.map(el, { scrollWheelZoom: true }).setView([-14.2, -51.9], 4);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>'
  }).addTo(map);
  const group = L.markerClusterGroup({ chunkedLoading: true, maxClusterRadius: 48 });
  map.addLayer(group);

  let coordinates = {};
  let currentList = [];
  let onlyMarker = null;

  function normalize(value) {
    return String(value ?? '').trim().normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, ' ');
  }
  function keyFor(item) {
    const address = item['Endereço mapa'] || item['Endereço'] || '';
    return [address, item['Cidade'], item['UF']].map(normalize).join('|');
  }
  function makePopup(item) {
    const box = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = String(item['Endereço'] || item['Endereço mapa'] || 'Imóvel');
    box.appendChild(title);
    const place = [item['Cidade'], item['UF']].filter(Boolean).join(' - ');
    if (place) {
      const p = document.createElement('div');
      p.textContent = place;
      box.appendChild(p);
    }
    const price = item['Preço'];
    if (price) {
      const p = document.createElement('div');
      p.textContent = 'Preço anunciado: ' + price;
      box.appendChild(p);
    }
    if (item['Link']) {
      const link = document.createElement('a');
      link.href = item['Link'];
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = 'Abrir anúncio oficial da Caixa';
      link.style.display = 'inline-block';
      link.style.marginTop = '7px';
      box.appendChild(link);
    }
    return box;
  }
  function draw(list) {
    currentList = Array.isArray(list) ? list : [];
    onlyMarker = null;
    showAll.hidden = true;
    group.clearLayers();
    const bounds = [];
    let mapped = 0;
    for (const item of currentList) {
      const point = coordinates[keyFor(item)];
      if (!point || !Number.isFinite(Number(point.lat)) || !Number.isFinite(Number(point.lon))) continue;
      const marker = L.marker([Number(point.lat), Number(point.lon)]);
      marker.bindPopup(makePopup(item));
      marker.on('click', () => {
        onlyMarker = marker;
        group.clearLayers();
        group.addLayer(marker);
        map.setView(marker.getLatLng(), 16);
        showAll.hidden = false;
      });
      group.addLayer(marker);
      bounds.push([Number(point.lat), Number(point.lon)]);
      mapped++;
    }
    if (bounds.length > 1) map.fitBounds(bounds, { padding: [28, 28], maxZoom: 13 });
    else if (bounds.length === 1) map.setView(bounds[0], 13);
    else map.setView([-14.2, -51.9], 4);
    const waiting = Math.max(0, currentList.length - mapped);
    status.textContent = currentList.length.toLocaleString('pt-BR') + ' imóveis filtrados · ' +
      mapped.toLocaleString('pt-BR') + ' no mapa · ' + waiting.toLocaleString('pt-BR') +
      ' aguardando localização confirmada';
  }
  showAll.addEventListener('click', () => {
    onlyMarker = null;
    draw(currentList);
  });
  window.addEventListener('imoveis:filtrados', event => draw(event.detail?.lista || []));

  fetch('./mapa-coordenadas.json', { cache: 'no-store' })
    .then(response => {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return response.json();
    })
    .then(data => {
      coordinates = data && data.properties && typeof data.properties === 'object' ? data.properties : {};
      draw(currentList);
    })
    .catch(() => {
      status.textContent = 'As localizações ainda estão sendo preparadas. Os filtros continuam funcionando.';
    });
})();
