(async function () {
  const find = id => document.getElementById(id);
  const city = find('sim-city');
  const route = find('sim-route');
  const swap = find('swap-direction');
  const directionLabel = find('direction-label');
  const status = find('sim-fix');
  const coordinates = find('sim-coordinates');
  const timeFormat = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Ho_Chi_Minh', hourCycle: 'h23',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
    day: '2-digit', month: '2-digit', year: '2-digit',
  });
  const centerByCity = { 'TP.HCM': [10.776889, 106.700806], 'Hà Nội': [21.028511, 105.854168] };
  const point = (lat, lon) => [lat / 1e6, lon / 1e6];
  const coordinateLabel = (lat, lon) => lat === null ? '—' :
    point(lat, lon).map(value => value.toFixed(6)).join(', ');
  let timer;
  let direction = 'outbound';
  let selection;
  let stopPolling = false;

  async function read(path) {
    const response = await fetch(path);
    if (!response.ok) throw new Error(`Không đọc được ${path}`);
    return response.json();
  }

  function dateLabel(stamp) {
    const fields = Object.fromEntries(timeFormat.formatToParts(stamp).map(part => [part.type, part.value]));
    return `${fields.hour}:${fields.minute}:${fields.second} ${fields.day}/${fields.month}/${fields.year}`;
  }

  function showStatus(history) {
    const latest = history.at(-1);
    if (!latest) {
      status.textContent = 'Đang chờ mẫu GPS';
      coordinates.textContent = '';
      return;
    }
    const [seq, stamp, lat, lon, filteredLat, filteredLon] = latest;
    const lastFix = history.findLast(row => row[2] !== null);
    const age = lastFix ? Math.max(0, Date.now() - lastFix[6]) : 0;
    const seconds = Math.floor(age / 1000);
    const elapsed = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
      .map(value => String(value).padStart(2, '0')).join(':');
    const fix = lat === null ? 'Mất GPS · Kalman dự đoán' : age > 15000 ? 'GPS đã cũ' : 'Đang có GPS';
    const lastFixLabel = lastFix && (age > (23 * 60 + 59) * 60000
      ? dateLabel(lastFix[1]) : `${elapsed} trước`);
    status.textContent = `${fix} · Mẫu ${seq} · ${dateLabel(stamp)}${lastFixLabel ? ` · Tín hiệu gần nhất ${lastFixLabel}` : ''}`;
    coordinates.textContent = `GPS thô ${coordinateLabel(lat, lon)} · Kalman ${coordinateLabel(filteredLat, filteredLon)}`;
  }

  try {
    find('simulation').hidden = false;
    const [fleet, routeData, metrics, catalog] = await Promise.all([
      read('/fleet'), read('/demo-routes.geojson'), read('/metrics'), read('/api/routes'),
    ]);
    const departures = fleet.filter(([, , , , startsNow]) => startsNow);
    const selectableRoutes = metrics.selectable_routes ?? [];
    let activeRoute = departures[0][2];
    let pendingRoute;
    const routeStatus = find('route-switch-status');
    const cities = [...new Set(departures.map(([, name]) => name))];
    const map = L.map('track-map').setView(centerByCity[cities[0]], 12);
    const tileStatus = find('tile-status');
    const background = map.createPane('offline-basemap');
    background.style.zIndex = 150;
    background.style.pointerEvents = 'none';
    const baseRenderer = L.canvas({pane: 'offline-basemap'});
    const labelPane = map.createPane('offline-labels');
    labelPane.style.zIndex = 350;
    labelPane.style.pointerEvents = 'none';
    const labels = L.layerGroup().addTo(map);
    const baseLayers = new Map();
    let visibleBase;
    let streetNames = [];
    let labelsDrawn = false;
    let showingTiles = false;
    let tilesFailed = false;
    const attribution = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
    map.attributionControl.addAttribution(attribution);

    function drawStreetNames() {
      labels.clearLayers();
      labelsDrawn = !showingTiles && map.getZoom() >= 14 && streetNames.length > 0;
      if (!labelsDrawn) return;
      const bounds = map.getBounds().pad(-0.04);
      const displayed = new Set();
      const boxes = [];
      for (const {name, location} of streetNames) {
        if (displayed.has(name) || !bounds.contains(location)) continue;
        const {x, y} = map.latLngToContainerPoint(location);
        const width = name.length * 6 + 10;
        if (boxes.some(box => Math.abs(box.x - x) < (box.width + width) / 2
          && Math.abs(box.y - y) < 17)) continue;
        const span = document.createElement('span');
        span.textContent = name;
        L.marker(location, {
          pane: 'offline-labels', interactive: false, keyboard: false,
          icon: L.divIcon({className: 'street-name', html: span, iconSize: [0, 0]}),
        }).addTo(labels);
        displayed.add(name);
        boxes.push({x, y, width});
        if (boxes.length === 70) break;
      }
    }

    function updateTileStatus() {
      tileStatus.hidden = !tilesFailed || showingTiles;
      tileStatus.textContent = visibleBase ? 'Đang dùng nền đường phố ngoại tuyến.'
        : 'Đang tải nền đường phố ngoại tuyến…';
      if (showingTiles === labelsDrawn && streetNames.length && map.getZoom() >= 14) drawStreetNames();
    }

    async function showLocalBasemap(cityName) {
      if (visibleBase) map.removeLayer(visibleBase);
      visibleBase = undefined;
      streetNames = [];
      drawStreetNames();
      updateTileStatus();
      if (!baseLayers.has(cityName)) {
        const url = cityName === 'Hà Nội' ? '/base-hanoi.geojson' : '/base-hcm.geojson';
        baseLayers.set(cityName, read(url).then(data => {
          const names = [];
          const priority = ['motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified'];
          for (const {geometry, properties} of data.features) {
            const rank = priority.indexOf(properties.class);
            if (!properties.name || rank === -1) continue;
            const [lon, lat] = geometry.coordinates[Math.floor(geometry.coordinates.length / 2)];
            names.push({name: properties.name, location: [lat, lon], rank, points: geometry.coordinates.length});
          }
          names.sort((a, b) => a.rank - b.rank || b.points - a.points);
          const layer = L.geoJSON(data, {
            renderer: baseRenderer,
            interactive: false,
            style: ({properties}) => {
              const kind = properties.class;
              const water = kind === 'river' || kind === 'canal';
              const main = kind === 'motorway' || kind === 'trunk';
              return {color: water ? '#7ab5d2' : main ? '#a18b6c' : '#b6bdb4',
                weight: water ? 3 : main ? 2 : 1.3, opacity: 0.9};
            },
          });
          return {layer, names};
        }).catch(error => {
          baseLayers.delete(cityName);
          throw error;
        }));
      }
      try {
        const {layer, names} = await baseLayers.get(cityName);
        if (city.value === cityName) {
          visibleBase = layer.addTo(map);
          streetNames = names;
          drawStreetNames();
          updateTileStatus();
        }
      } catch {
        if (city.value === cityName && !showingTiles) {
          tileStatus.hidden = false;
          tileStatus.textContent = 'Chưa tải được nền đường phố. Lộ trình và GPS vẫn hiển thị.';
        }
      }
    }

    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
    }).on('loading', () => { showingTiles = false; })
      .on('tileerror', () => { tilesFailed = true; updateTileStatus(); })
      .on('tileload', () => { showingTiles = true; updateTileStatus(); }).addTo(map);
    map.on('moveend', drawStreetNames);
    const itinerary = L.layerGroup().addTo(map);
    const stopMarkers = L.layerGroup();
    find('sim-stops').addEventListener('toggle', event => {
      if (event.target.open) stopMarkers.addTo(map);
      else stopMarkers.remove();
    });
    const track = L.layerGroup().addTo(map);

    function showTrack(history, roadPosition = null) {
      if (!selection.feature) {
        status.textContent = 'Chưa có dữ liệu vị trí cho chiều này.';
        coordinates.textContent = '';
        track.clearLayers();
        return;
      }
      showStatus(history);
      const latest = history.at(-1);
      if (latest && selection.renderedSeq === latest[0]) return;
      selection.renderedSeq = latest?.[0];
      track.clearLayers();
      if (!latest) return;
      for (const [index, color] of [[2, '#bd5a1b'], [4, '#087357']]) {
        let previous = null;
        for (const row of history) {
          if (row[index] === null) {
            previous = null;
            continue;
          }
          const current = point(row[index], row[index + 1]);
          if (previous) {
            L.polyline([previous, current], {
              color, weight: index === 4 ? 4 : 2, dashArray: index === 4 && row[2] === null ? '5 5' : null,
            }).addTo(track);
          }
          previous = current;
        }
        if (latest[index] !== null) {
          L.circleMarker(point(latest[index], latest[index + 1]), {
            radius: index === 4 ? 6 : 9, color, fillColor: color, fillOpacity: 0.7, weight: 2,
          }).addTo(track);
        }
      }
      if (roadPosition) {
        L.circleMarker(roadPosition, {
          className: 'road-vehicle', radius: 6, color: '#fff', fillColor: '#234895',
          fillOpacity: 1, weight: 2,
        }).bindTooltip('Vị trí xe mô phỏng').addTo(track);
      }
    }

    function featureFor(routeId, travelDirection) {
      return routeData.features.find(({properties: p}) =>
        p.city === city.value && p.route_id === routeId && p.direction === travelDirection);
    }

    async function showPublishedTrip(routeId, current) {
      const summary = find('sim-stops-label');
      const source = find('sim-source');
      const service = find('sim-service');
      const list = find('sim-stop-list');
      stopMarkers.clearLayers();
      list.replaceChildren();
      source.hidden = true;
      service.hidden = true;
      summary.textContent = 'Đang tải trạm dừng…';
      try {
        const query = new URLSearchParams({city: city.value, route: routeId, direction});
        const {variant, stops} = await read(`/api/published-trip?${query}`);
        if (selection !== current) return;
        summary.textContent = stops.length ? `${stops.length} trạm dừng theo chiều`
          : 'Chưa có danh sách trạm dừng cho chiều này';
        if (variant) {
          source.href = variant.source_url;
          source.hidden = false;
          const fields = [variant.schedule, variant.headway, variant.fare].filter(Boolean);
          service.textContent = fields.join(' · ');
          service.hidden = !fields.length;
          if (!current.feature && variant.has_path && !variant.usable_shape) {
            find('sim-route-note').textContent = 'Tọa độ đường công bố có đoạn gián đoạn. Có thể xem các trạm đã công bố bên dưới.';
          }
        }
        const locations = [];
        for (const stop of stops) {
          const item = document.createElement('li');
          item.textContent = stop.street ? `${stop.name} · ${stop.street}` : stop.name;
          list.append(item);
          if (stop.latitude === null || stop.longitude === null) continue;
          const name = document.createElement('span');
          name.textContent = `${stop.sequence}. ${stop.name}`;
          const location = [stop.latitude, stop.longitude];
          locations.push(location);
          L.circleMarker(location, {
            radius: 4, color: '#325aa2', fillColor: '#fff', fillOpacity: 1, weight: 1.5,
          }).bindTooltip(name).addTo(stopMarkers);
        }
        if (!current.feature && locations.length) {
          map.fitBounds(locations, {padding: [28, 28], animate: false, maxZoom: 15});
        }
      } catch {
        if (selection === current) summary.textContent = 'Chưa tải được trạm dừng';
      }
    }

    function selectTrip() {
      const routeId = selectableRoutes.length ? activeRoute : Number(route.value);
      const selected = departures.find(([, cityName, id, travelDirection]) =>
        cityName === city.value && (selectableRoutes.length || id === routeId) && travelDirection === direction);
      const feature = featureFor(routeId, direction);
      selection = { id: selected[0], feature };
      showPublishedTrip(routeId, selection);
      const routeInfo = catalog[city.value]?.[routeId];
      directionLabel.textContent = direction === 'outbound' ? 'Chuyến đi' : 'Chuyến về';
      find('sim-path').textContent = feature
        ? `Tuyến ${feature.properties.code} · ${feature.properties.origin} → ${feature.properties.destination}`
        : `Tuyến ${routeInfo.code} · ${routeInfo.name}`;
      find('sim-route-note').textContent = feature
        ? (feature.properties.note ?? '') : 'Chưa có dữ liệu lộ trình cho chiều này. Xe chưa được hiển thị.';
      itinerary.clearLayers();
      showTrack([]);
      if (!feature) {
        map.setView(centerByCity[city.value], 12, { animate: false });
        return;
      }
      const path = L.geoJSON(feature, { style: {color: '#325aa2', weight: 4, opacity: 0.65} }).addTo(itinerary);
      const ends = [feature.geometry.coordinates[0], feature.geometry.coordinates.at(-1)];
      ends.forEach(([lon, lat], index) => {
        L.circleMarker([lat, lon], { radius: 5, color: '#325aa2', fillColor: '#fff', fillOpacity: 1 })
          .bindTooltip(index === 0 ? feature.properties.origin : feature.properties.destination).addTo(itinerary);
      });
      map.fitBounds(path.getBounds(), { padding: [28, 28], animate: false });
    }

    function selectCity() {
      showLocalBasemap(city.value);
      const routeIds = selectableRoutes.length ? selectableRoutes.map(Number)
        : [...new Set(departures.filter(([, name]) => name === city.value).map(([, , id]) => id))];
      route.replaceChildren(...routeIds.map(id => {
        const info = catalog[city.value][id];
        return new Option(`${info.code} · ${info.name}`, id);
      }));
      find('route-control').hidden = routeIds.length === 1;
      if (selectableRoutes.length) route.value = String(activeRoute);
      selectTrip();
    }

    async function changeRoute() {
      if (!selectableRoutes.length) {
        selectTrip();
        return;
      }
      const desired = Number(route.value);
      if (desired === activeRoute) return;
      pendingRoute = desired;
      route.disabled = true;
      routeStatus.hidden = false;
      routeStatus.textContent = 'Đang đổi tuyến…';
      try {
        const code = selectableRoutes.find(value => Number(value) === desired);
        const response = await fetch('/route', {
          method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(code),
        });
        if (!response.ok) throw new Error();
      } catch {
        pendingRoute = undefined;
        route.disabled = false;
        route.value = String(activeRoute);
        routeStatus.textContent = 'Chưa đổi được tuyến. Hãy thử lại.';
      }
    }

    async function refresh() {
      const current = selection;
      try {
        const {history, road_position, route_id} = await read(`/track?vehicle=${current.id}`);
        if (selectableRoutes.length && route_id !== activeRoute) {
          activeRoute = route_id;
          if (!pendingRoute || pendingRoute === activeRoute) {
            pendingRoute = undefined;
            route.disabled = false;
            routeStatus.hidden = true;
            route.value = String(activeRoute);
          }
          selectTrip();
        }
        if (selection.id === current.id && (!selectableRoutes.length || route_id === activeRoute)) {
          showTrack(history, road_position);
        }
      } catch {
        if (selection === current) status.textContent = 'Mất kết nối với trình mô phỏng';
      }
      if (!stopPolling) timer = setTimeout(refresh, 400);
    }

    city.replaceChildren(...cities.map(name => new Option(name, name)));
    find('city-control').hidden = cities.length === 1;
    city.addEventListener('change', selectCity);
    route.addEventListener('change', changeRoute);
    swap.addEventListener('click', () => {
      direction = direction === 'outbound' ? 'inbound' : 'outbound';
      selectTrip();
    });
    window.addEventListener('pagehide', () => { stopPolling = true; clearTimeout(timer); });
    selectCity();
    refresh();
  } catch {
    status.textContent = 'Không tải được bản đồ hoặc danh sách chuyến';
  }
}());
