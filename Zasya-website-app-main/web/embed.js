// Map for embed.html (the mobile app's WebView). The app drives it with window.zasya.* calls
// and receives {type, ...} messages back through ReactNativeWebView.postMessage.
// Kept in a file because the Content-Security-Policy allows no inline scripts.
// Every installed app version loads this page: functions and messages are only ever added.
(function () {
  var send = function (msg) {
    if (window.ReactNativeWebView) window.ReactNativeWebView.postMessage(JSON.stringify(msg));
  };
  var theme = new URLSearchParams(location.search).get('theme');
  if (theme === 'dark') document.documentElement.dataset.theme = 'dark';

  // "Reduce motion" on the phone: no animated zooms, pans or fades.
  var rm = !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
  // Leaflet's own choice unless motion is reduced (an explicit true would also animate long pans).
  var anim = rm ? false : undefined;
  var map = L.map('map', {
    zoomControl: false, attributionControl: true, zoomAnimation: !rm, fadeAnimation: !rm, markerZoomAnimation: !rm,
  }).setView([47.918, 106.917], 12);
  // markercluster 1.5.3 on Leaflet 1.9: hasLayer(undefined) throws (same patch as web/app.js)
  var hasLayer = map.hasLayer;
  map.hasLayer = function (l) { return !!l && hasLayer.call(map, l); };

  // Tiles from the provider the server is set up with (ZASYA_TILE_URL and ZASYA_TILE_ATTRIBUTION;
  // the CSP allows images from that host only): from config.js, loaded just before this file, so
  // they start at once; from /api/meta if it is missing; OpenStreetMap's if neither answers. The
  // map is usable (pins, taps) before they arrive. Tile providers ask for a Referer (OSM's policy;
  // keys tied to a site); the page itself is Referrer-Policy: no-referrer.
  var OSM = {
    url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  };
  function tileConf(m) {
    var url = m && m.tile_url, attribution = m && m.tile_attribution;
    if (typeof url !== 'string' || !/^https?:\/\/[^\s"'<>\\]+$/.test(url) || url.indexOf('{z}') < 0) return null;
    return { url: url, attribution: typeof attribution === 'string' ? attribution : '' };
  }
  function addTiles(conf) {
    L.tileLayer(conf.url, {
      maxZoom: 19, attribution: conf.attribution, referrerPolicy: 'strict-origin-when-cross-origin',
    }).addTo(map);
  }
  var early = tileConf(window.ZASYA_CONFIG);
  if (early) addTiles(early);
  else {
    fetch('/api/meta', { cache: 'no-store' })
      .then(function (res) { return res.ok ? res.json() : null; })
      .catch(function () { return null; })
      .then(function (m) { addTiles(tileConf(m) || OSM); });
  }

  var ORDER = ['ok', 'l1', 'l2', 'l3', 'l4'];
  function level(i) {
    if (i.status === 'fixed') return 'ok';
    var n = i.report_count;
    return n >= 10 ? 'l4' : n >= 5 ? 'l3' : n >= 2 ? 'l2' : 'l1';
  }
  var cluster = L.markerClusterGroup({
    showCoverageOnHover: false, maxClusterRadius: 45,
    iconCreateFunction: function (c) {
      var kids = c.getAllChildMarkers(), top = 'ok';
      kids.forEach(function (m) { if (ORDER.indexOf(m.options.level) > ORDER.indexOf(top)) top = m.options.level; });
      var s = kids.length >= 10 ? 42 : 36;
      return L.divIcon({ html: '<div class="cluster ' + top + '">' + kids.length + '</div>', className: '', iconSize: [s, s] });
    },
  });
  map.addLayer(cluster);

  var me = null, meCircle = null, pick = null, pickOrigin = null, pickMax = 100;
  // What the app's search bar (top) and list sheet (bottom) cover, in px; `view` is the sheet at its
  // lowest, the edge of the area whose issues the app lists. All 0 for older apps and the pick map.
  var insets = { top: 0, bottom: 0, view: 0 }, attrMoved = false, viewTimer = null;
  var markers = new Map(), byId = new Map(), selId = null, selPos = null, revealPending = false;

  // An open issue whose fix photo is being checked (fix_pending; missing from older apps = false)
  // gets a small accent dot on its pin (.pin.pend).
  function pinIcon(i, sel) {
    var lv = level(i), s = { ok: 26, l1: 26, l2: 29, l3: 32, l4: 36 }[lv];
    var pend = i.status === 'open' && !!i.fix_pending;
    return L.divIcon({
      className: sel ? 'sel' : '', iconSize: [s, s + 7], iconAnchor: [s / 2, s + 8],
      html: '<div class="pin ' + lv + (pend ? ' pend' : '') + '">' + (i.status === 'fixed' ? '✓' : i.report_count) + '</div>',
    });
  }
  // Pans a point into the band the search bar and the sheet leave free (if it isn't there yet).
  function ensureVisible(ll) {
    var sz = map.getSize(), x0 = 24, x1 = sz.x - 24, y0 = insets.top + 48, y1 = sz.y - insets.bottom - 16;
    if (y1 - y0 < 40 || x1 - x0 < 40) return;
    var p = map.latLngToContainerPoint(ll);
    if (p.x >= x0 && p.x <= x1 && p.y >= y0 && p.y <= y1) return;
    map.panBy([p.x - (x0 + x1) / 2, p.y - (y0 + y1) / 2], { animate: anim });
  }
  // Shows the selected pin: out of its cluster if need be, else where the app said it is (a pin
  // that is not loaded yet, e.g. an issue just reported), else once the pins arrive.
  function reveal() {
    revealPending = false;
    var m = selId != null ? markers.get(selId) : null;
    if (m) {
      if (m._icon) ensureVisible(m.getLatLng());
      else cluster.zoomToShowLayer(m, function () { ensureVisible(m.getLatLng()); });
      return;
    }
    if (selPos) {
      if (map.getZoom() < 14) window.zasya.setView(selPos.lat, selPos.lng, 16);
      else ensureVisible(selPos);
      return;
    }
    if (selId != null) revealPending = true;
  }
  // Tells the app which box of the map is in view (between the search bar and the lowest sheet).
  function postView() {
    clearTimeout(viewTimer);
    viewTimer = setTimeout(function () {
      var sz = map.getSize(), top = insets.top, bot = sz.y - insets.view;
      if (bot - top < 40) { top = 0; bot = sz.y; }
      var nw = map.containerPointToLatLng([0, top]), se = map.containerPointToLatLng([sz.x, bot]);
      send({ type: 'view', bbox: [se.lat, nw.lng, nw.lat, se.lng], zoom: map.getZoom() });
    }, 120);
  }

  window.zasya = {
    setTheme: function (t) { document.documentElement.dataset.theme = t === 'dark' ? 'dark' : 'light'; },
    setIssues: function (list) {
      cluster.clearLayers();
      markers.clear();
      byId.clear();
      cluster.addLayers(list.map(function (i) {
        var sel = i.id === selId;
        var m = L.marker([i.lat, i.lng], {
          level: level(i),
          zIndexOffset: sel ? 100000 : i.report_count * 10,
          icon: pinIcon(i, sel),
        });
        m.on('click', function () { send({ type: 'select', id: i.id, lat: i.lat, lng: i.lng }); });
        markers.set(i.id, m);
        byId.set(i.id, i);
        return m;
      }));
      if (revealPending) reveal();
    },
    // Highlights one pin (ink outline, raised above the others) and brings it into view; null clears
    // the highlight without moving the map.
    setSelected: function (id, lat, lng) {
      var prev = selId != null ? markers.get(selId) : null;
      if (prev) prev.setIcon(pinIcon(byId.get(selId), false)).setZIndexOffset(byId.get(selId).report_count * 10);
      selId = id == null ? null : +id;
      selPos = selId != null && lat != null && lng != null ? L.latLng(+lat, +lng) : null;
      revealPending = false;
      if (selId == null) return;
      var m = markers.get(selId);
      if (m) m.setIcon(pinIcon(byId.get(selId), true)).setZIndexOffset(100000);
      reveal();
    },
    setInsets: function (o) {
      if (!o || typeof o !== 'object') return;
      var grew = (+o.bottom || 0) > insets.bottom;
      insets = { top: Math.max(0, +o.top || 0), bottom: Math.max(0, +o.bottom || 0), view: Math.max(0, +o.view || 0) };
      document.documentElement.style.setProperty('--inset-top', insets.top + 'px');
      if (!attrMoved) { attrMoved = true; map.attributionControl.setPosition('topright'); }
      if (grew && selId != null) reveal(); // keep the selected pin above a sheet that just grew
      postView();
    },
    // Centres the point in the band the search bar and the sheet leave free (exactly as before
    // when the app sets no insets).
    setView: function (lat, lng, zoom) {
      var z = zoom || map.getZoom(), dy = (insets.bottom - insets.top) / 2;
      map.setView(dy ? map.unproject(map.project([lat, lng], z).add([0, dy]), z) : [lat, lng], z, { animate: anim });
    },
    fitBounds: function (s, w, n, e, maxZoom) {
      map.fitBounds([[s, w], [n, e]], {
        paddingTopLeft: [24, insets.top + 24], paddingBottomRight: [24, insets.bottom + 24], maxZoom: maxZoom || 16, animate: anim,
      });
    },
    setUser: function (lat, lng, acc) {
      if (!me) {
        me = L.marker([lat, lng], { icon: L.divIcon({ className: '', html: '<div class="me"></div>', iconSize: [14, 14] }), interactive: false }).addTo(map);
        // Colours from CSS (.me-acc), so the circle follows the theme.
        meCircle = L.circle([lat, lng], { radius: acc || 20, weight: 1, className: 'me-acc', interactive: false }).addTo(map);
      } else {
        me.setLatLng([lat, lng]);
        meCircle.setLatLng([lat, lng]).setRadius(acc || 20);
      }
    },
    // Draggable pin for fine-tuning a report's location, limited to maxMeters from the GPS fix.
    setPick: function (lat, lng, maxMeters) {
      pickOrigin = L.latLng(lat, lng);
      pickMax = maxMeters || 100;
      if (!pick) {
        pick = L.marker(pickOrigin, {
          draggable: true,
          icon: L.divIcon({ className: 'pick', html: '<div class="pin">●</div>', iconSize: [32, 39], iconAnchor: [16, 40] }),
        }).addTo(map);
        pick.on('dragend', function () {
          var p = pick.getLatLng();
          var clamped = false;
          if (p.distanceTo(pickOrigin) > pickMax) { pick.setLatLng(pickOrigin); p = pickOrigin; clamped = true; }
          send({ type: 'pick', lat: p.lat, lng: p.lng, clamped: clamped });
        });
      } else {
        pick.setLatLng(pickOrigin);
      }
      map.setView(pickOrigin, 18);
    },
  };
  map.on('click', function () { send({ type: 'mapTap' }); });
  map.on('moveend', postView);
  map.on('dragstart', function () { send({ type: 'mapDrag' }); });
  postView();
  send({ type: 'ready' });
})();
