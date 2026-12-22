/* AirGuard dashboard controller */
(function () {
  'use strict';
  const AG = window.AirGuard;

  const state = {
    locations: [],
    selectedId: null,
    user: null,
    dashboard: null,
    weather: null,
    historyHours: 24,
    history: [],
    charts: { forecast: null, history: null, pollutant: null },
    map: null,
    stationLayer: null,
    routeLayer: null,
    autoTimer: null,
    historyTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  if (window.Chart) {
    window.Chart.defaults.font.family = "'Inter', -apple-system, 'Segoe UI', Roboto, sans-serif";
    window.Chart.defaults.font.size = 11;
    window.Chart.defaults.color = '#64748b';
  }

  const POLLUTANTS = [
    { key: 'pm25', label: 'PM2.5', unit: 'µg/m³' },
    { key: 'pm10', label: 'PM10', unit: 'µg/m³' },
    { key: 'co', label: 'CO', unit: 'mg/m³' },
    { key: 'no2', label: 'NO₂', unit: 'µg/m³' },
    { key: 'so2', label: 'SO₂', unit: 'µg/m³' },
    { key: 'o3', label: 'O₃', unit: 'µg/m³' },
  ];

  const RISK_STYLES = [
    { color: '#166534', bg: '#dcfce7', text: 'Low risk' },
    { color: '#92400e', bg: '#fef3c7', text: 'Moderate risk' },
    { color: '#9a3412', bg: '#ffedd5', text: 'High risk' },
    { color: '#991b1b', bg: '#fee2e2', text: 'Very high risk' },
  ];

  // Chart.js plugin that paints CPCB AQI colour bands behind the line
  const aqiBandsPlugin = {
    id: 'aqiBands',
    beforeDatasetsDraw(chart) {
      const area = chart.chartArea;
      const y = chart.scales.y;
      if (!area || !y) return;
      const ctx = chart.ctx;
      const bands = [
        [0, 50, 'rgba(22,163,74,.07)'], [50, 100, 'rgba(101,163,13,.07)'],
        [100, 200, 'rgba(245,158,11,.07)'], [200, 300, 'rgba(249,115,22,.07)'],
        [300, 400, 'rgba(220,38,38,.07)'], [400, 500, 'rgba(127,29,29,.07)'],
      ];
      ctx.save();
      ctx.beginPath();
      ctx.rect(area.left, area.top, area.right - area.left, area.bottom - area.top);
      ctx.clip();
      bands.forEach(([lo, hi, color]) => {
        const top = y.getPixelForValue(hi);
        const bottom = y.getPixelForValue(lo);
        const from = Math.max(top, area.top);
        const to = Math.min(bottom, area.bottom);
        if (to > from) {
          ctx.fillStyle = color;
          ctx.fillRect(area.left, from, area.right - area.left, to - from);
        }
      });
      ctx.restore();
    },
  };

  document.addEventListener('DOMContentLoaded', init);

  async function init() {
    AG.setupSidebar();
    bindEvents();
    try {
      const me = await AG.api('/api/me');
      state.user = me.user;
    } catch (err) {
      if (err.status === 401) { window.location.href = '/login'; return; }
    }
    await loadLocations();
    if (!state.locations.length) {
      showError('No active monitoring locations are available. Ask an administrator to add a location.');
      return;
    }
    const params = new URLSearchParams(window.location.search);
    const wanted = Number(params.get('location_id'));
    const stored = Number(localStorage.getItem('airguard.location'));
    const valid = (id) => state.locations.some((l) => l.id === id);
    if (wanted && valid(wanted)) state.selectedId = wanted;
    else if (stored && valid(stored)) state.selectedId = stored;
    else if (state.user && valid(state.user.default_location_id)) state.selectedId = state.user.default_location_id;
    else state.selectedId = state.locations[0].id;

    $('locationSelect').value = state.selectedId;
    populateRouteSelects();
    await refreshAll(true);
    initMap();
    renderStations();

    state.autoTimer = setInterval(() => { if (!document.hidden) { loadDashboard(true); loadWeather(true); } }, 60000);
    state.historyTimer = setInterval(() => { if (!document.hidden) loadHistory(true); }, 300000);
  }

  function bindEvents() {
    $('locationSelect').addEventListener('change', (e) => {
      state.selectedId = Number(e.target.value);
      localStorage.setItem('airguard.location', String(state.selectedId));
      $('routeOrigin').value = state.selectedId;
      if ($('routeDestination').value === String(state.selectedId)) pickAlternateDestination();
      refreshAll(true);
      focusMapOnSelected();
    });
    $('refreshBtn').addEventListener('click', () => {
      loadLocations().then(() => refreshAll(true));
    });
    $('historyTabs').addEventListener('click', (e) => {
      const btn = e.target.closest('.tab-btn');
      if (!btn) return;
      document.querySelectorAll('#historyTabs .tab-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      state.historyHours = Number(btn.dataset.hours);
      loadHistory();
    });
    $('editProfileBtn').addEventListener('click', openProfileModal);
    $('profileForm').addEventListener('submit', saveProfile);
    $('passwordForm').addEventListener('submit', changePassword);
    $('emailForm').addEventListener('submit', changeEmail);
    $('findRouteBtn').addEventListener('click', findRoute);
    $('markAllReadBtn').addEventListener('click', markAllRead);
    $('alertList').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-read-alert]');
      if (btn) markAlertRead(Number(btn.dataset.readAlert), btn);
    });
    document.querySelectorAll('[data-close-modal]').forEach((btn) => btn.addEventListener('click', closeProfileModal));
    $('profileModal').addEventListener('click', (e) => { if (e.target === $('profileModal')) closeProfileModal(); });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !$('profileModal').hidden) closeProfileModal();
    });
  }

  // ------------------------------------------------------------------
  // Data loading
  // ------------------------------------------------------------------

  async function loadLocations() {
    try {
      const data = await AG.api('/api/locations');
      state.locations = data.locations || [];
      const select = $('locationSelect');
      select.innerHTML = state.locations.map((loc) =>
        '<option value="' + loc.id + '">' + AG.escapeHtml(loc.name) + '</option>').join('');
      populateRouteSelects();
      renderStations();
    } catch (err) {
      showError(err.message);
    }
  }

  function populateRouteSelects() {
    const opts = state.locations.map((loc) =>
      '<option value="' + loc.id + '">' + AG.escapeHtml(loc.name) + '</option>').join('');
    const origin = $('routeOrigin');
    const dest = $('routeDestination');
    const profileLoc = $('profileLocation');
    const prevOrigin = Number(origin.value);
    const prevDest = Number(dest.value);
    origin.innerHTML = opts;
    dest.innerHTML = opts;
    profileLoc.innerHTML = '<option value="">No default area</option>' + opts;
    origin.value = state.locations.some((l) => l.id === prevOrigin) ? prevOrigin : state.selectedId;
    dest.value = state.locations.some((l) => l.id === prevDest) && prevDest !== Number(origin.value)
      ? prevDest : suggestionForDestination();
    if (state.user && state.user.default_location_id !== undefined) {
      profileLoc.value = state.user.default_location_id || '';
    }
  }

  function suggestionForDestination() {
    const other = state.locations.find((l) => l.id !== state.selectedId);
    return other ? other.id : state.selectedId;
  }

  function pickAlternateDestination() {
    $('routeDestination').value = suggestionForDestination();
  }

  async function refreshAll(first = false) {
    await Promise.all([loadDashboard(!first ? true : false), loadHistory(!first), loadWeather(true)]);
  }

  async function loadWeather(silent = false) {
    try {
      const w = await AG.api('/api/locations/' + state.selectedId + '/weather');
      state.weather = w;
      renderWeather(w);
    } catch (err) {
      if (!silent) console.warn('Weather failed', err);
      renderWeather(null);
    }
  }

  function renderWeather(w) {
    const hero = $('weatherHero');
    if (!hero) return;
    const cur = w && w.current;
    if (!cur) {
      hero.dataset.sky = 'cloudy';
      $('weatherIcon').innerHTML = AG.weatherIcon('cloudy');
      $('weatherTemp').innerHTML = '–<span>°C</span>';
      $('weatherCond').textContent = 'Weather is not available right now.';
      $('weatherFeels').textContent = '';
      $('weatherProvider').textContent = 'No weather source';
      $('weatherStats').innerHTML = '';
      $('weatherDays').innerHTML = '';
      return;
    }
    hero.dataset.sky = cur.sky || 'clear';
    $('weatherIcon').innerHTML = AG.weatherIcon(cur.icon);
    $('weatherTemp').innerHTML = (cur.temperature !== null && cur.temperature !== undefined ? Math.round(cur.temperature) : '–') + '<span>°C</span>';
    $('weatherCond').textContent = cur.condition || 'Current weather';
    const feels = [];
    if (cur.feels_like !== null && cur.feels_like !== undefined) feels.push('Feels like ' + Math.round(cur.feels_like) + '°C');
    feels.push('Updated ' + AG.timeHM(w.updated_at || cur.observed_at));
    $('weatherFeels').textContent = feels.join(' · ');
    $('weatherProvider').textContent = AG.providerLabel(w.provider);
    const stats = [];
    if (cur.feels_like !== null && cur.feels_like !== undefined) stats.push(['Feels like', Math.round(cur.feels_like) + '°']);
    if (cur.humidity !== null && cur.humidity !== undefined) stats.push(['Humidity', Math.round(cur.humidity) + '%']);
    if (cur.wind_speed !== null && cur.wind_speed !== undefined) {
      stats.push(['Wind', Math.round(cur.wind_speed) + ' km/h' + (cur.wind_direction !== null && cur.wind_direction !== undefined ? ' ' + AG.compass(cur.wind_direction) : '')]);
    }
    if (cur.pressure !== null && cur.pressure !== undefined) stats.push(['Pressure', Math.round(cur.pressure) + ' hPa']);
    if (cur.cloud_cover !== null && cur.cloud_cover !== undefined) stats.push(['Clouds', Math.round(cur.cloud_cover) + '%']);
    if (cur.precipitation !== null && cur.precipitation !== undefined) stats.push(['Rain', Number(cur.precipitation).toFixed(1) + ' mm']);
    if (cur.sunrise) stats.push(['Sunrise', AG.timeHM(cur.sunrise)]);
    if (cur.sunset) stats.push(['Sunset', AG.timeHM(cur.sunset)]);
    $('weatherStats').innerHTML = stats.slice(0, 6).map(([l, v]) =>
      '<div class="weather-stat"><span>' + l + '</span><b>' + v + '</b></div>').join('');
    $('weatherDays').innerHTML = (w.daily || []).slice(0, 7).map((d) => AG.weatherDayTile(d)).join('');
  }

  async function loadDashboard(silent = false) {
    try {
      const data = await AG.api('/api/dashboard?location_id=' + state.selectedId);
      state.dashboard = data;
      if (data.user) state.user = data.user;
      hideError();
      $('loadingState').hidden = true;
      $('dashboardContent').hidden = false;
      const indicator = $('liveIndicator');
      indicator.textContent = 'Updated ' + new Date().toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit', hour12: true });
      renderAll(data);
    } catch (err) {
      if (err.status === 401) { window.location.href = '/login'; return; }
      showError(err.message);
      if (!silent) $('loadingState').hidden = true;
    }
  }

  async function loadHistory(silent = false) {
    try {
      const data = await AG.api('/api/locations/' + state.selectedId + '/history?hours=' + state.historyHours);
      state.history = data.readings || [];
      renderHistoryCharts();
    } catch (err) {
      if (!silent) console.warn('History failed', err);
    }
  }

  // ------------------------------------------------------------------
  // Rendering
  // ------------------------------------------------------------------

  function renderAll(d) {
    const demo = d.data_mode === 'demo';
    $('demoBanner').hidden = !demo;
    renderCurrent(d);
    renderPollutants(d.current);
    renderRisk(d);
    renderForecast(d);
    renderAlerts(d.alerts || [], d.unread_alerts || 0);
    if (d.user && d.user.name) {
      $('sideUserName').textContent = d.user.name;
      $('sideAvatar').textContent = d.user.name.charAt(0).toUpperCase();
    }
    updateStationsLocally(d);
  }

  function renderCurrent(d) {
    const loc = d.location;
    const cur = d.current;
    $('heroLocation').textContent = loc.name;
    $('heroLocation2').textContent = loc.district ? loc.name + ', ' + loc.district : loc.name;
    $('topbarSub').textContent = loc.name + ' · ' + (loc.latitude.toFixed(3) + ', ' + loc.longitude.toFixed(3));
    const weatherPlace = $('weatherPlace');
    if (weatherPlace) weatherPlace.textContent = '· ' + loc.name;

    const scale = $('aqiScale');
    scale.innerHTML = AG.AQI_BANDS.map((b) => '<span style="background:' + b.color + '"></span>').join('');

    if (!cur) {
      $('aqiValue').textContent = '–';
      $('aqiRing').style.background = 'conic-gradient(#e2e8f0 0deg, #e2e8f0 360deg)';
      $('aqiCategory').textContent = 'No data yet';
      $('aqiCategory').style.background = '#f1f5f9';
      $('aqiCategory').style.color = '#475569';
      $('aqiMessage').textContent = 'No reading has been stored for this location yet. Wait for the next collection or press Refresh.';
      $('dataSourceBadge').textContent = '—';
      $('updatedAt').textContent = '';
      $('mainPollutant').textContent = '';
      return;
    }

    const band = AG.bandFor(cur.aqi);
    const pct = Math.max(3, Math.min(500, cur.aqi) / 500 * 360);
    $('aqiValue').textContent = Math.round(cur.aqi);
    $('aqiValue').style.color = band.color;
    $('aqiRing').style.background = 'conic-gradient(' + band.color + ' ' + pct + 'deg, #e2e8f0 ' + pct + 'deg)';
    $('aqiCategory').textContent = band.name;
    $('aqiCategory').style.background = band.color + '1f';
    $('aqiCategory').style.color = band.color;
    $('aqiMessage').textContent = (cur.band && cur.band.message) || '';
    Array.from(scale.children).forEach((el, i) => el.classList.toggle('active', i === band.index));

    const sourceLabels = { demo: 'Demo data', openweather: 'OpenWeather live', 'open-meteo': 'Open-Meteo live', 'open-meteo-history': 'Open-Meteo history' };
    const isDemo = cur.source === 'demo';
    $('dataSourceBadge').textContent = sourceLabels[cur.source] || cur.source;
    $('dataSourceBadge').title = isDemo ? 'Simulated data' : 'Real-time data';
    $('dataSourceBadge').style.background = isDemo ? '#fef3c7' : '#dcfce7';
    $('dataSourceBadge').style.color = isDemo ? '#92400e' : '#166534';
    $('updatedAt').textContent = 'Last updated ' + AG.fmtIST(cur.recorded_at) + ' (' + AG.timeAgo(cur.recorded_at) + ')';

    // Main pollutant (highest sub-index)
    const subs = cur.sub_indices || {};
    let topKey = null;
    let topVal = -1;
    Object.keys(subs).forEach((k) => { if (subs[k] > topVal) { topVal = subs[k]; topKey = k; } });
    if (topKey) {
      const p = POLLUTANTS.find((x) => x.key === topKey);
      $('mainPollutant').textContent = 'Main pollutant: ' + (p ? p.label : topKey) + ' (sub-index ' + Math.round(topVal) + ')';
    } else {
      $('mainPollutant').textContent = '';
    }
  }

  function formatPollutant(key, value) {
    if (value === null || value === undefined) return '—';
    return key === 'co' ? Number(value).toFixed(2) : String(Math.round(Number(value) * 10) / 10);
  }

  function renderPollutants(cur) {
    const wrap = $('pollutantMetrics');
    const weather = $('weatherRow');
    if (!cur) {
      wrap.innerHTML = '<div class="empty-state" style="grid-column:1/-1">No pollutant data yet.</div>';
      weather.innerHTML = '';
      return;
    }
    const subs = cur.sub_indices || {};
    wrap.innerHTML = POLLUTANTS.map((p) => {
      const val = formatPollutant(p.key, cur[p.key]);
      const sub = subs[p.key];
      const subColor = sub !== undefined ? AG.aqiColor(sub) : '#94a3b8';
      return '<div class="metric">' +
        '<div class="metric-label">' + p.label + '</div>' +
        '<div class="metric-value">' + val + '<small>' + p.unit + '</small></div>' +
        '<div class="metric-sub" style="color:' + subColor + ';font-weight:600">' +
        (sub !== undefined ? 'Sub-index ' + Math.round(sub) : 'No sub-index') + '</div></div>';
    }).join('');

    const chips = [];
    if (cur.temperature !== null && cur.temperature !== undefined) chips.push('🌡️ ' + cur.temperature + '°C');
    if (cur.humidity !== null && cur.humidity !== undefined) chips.push('💧 Humidity ' + cur.humidity + '%');
    if (cur.wind_speed !== null && cur.wind_speed !== undefined) chips.push('💨 Wind ' + cur.wind_speed + ' km/h');
    if (cur.pressure !== null && cur.pressure !== undefined) chips.push('🧭 ' + cur.pressure + ' hPa');
    chips.push('🕒 IST ' + AG.fmtIST(cur.recorded_at, { day: undefined, month: undefined, year: undefined }));
    weather.innerHTML = chips.map((c) => '<span class="weather-chip">' + c + '</span>').join('');
  }

  function renderRisk(d) {
    const risk = d.risk;
    const badge = $('riskBadge');
    const sub = $('riskSub');
    const advice = $('riskAdvice');
    const chips = $('profileChips');
    const steps = document.querySelectorAll('.risk-step');

    if (!risk) {
      badge.textContent = 'No risk data';
      badge.style.background = '#f1f5f9';
      badge.style.color = '#475569';
      sub.textContent = '';
      advice.innerHTML = '';
      steps.forEach((s) => s.classList.remove('on', 'lvl-0', 'lvl-1', 'lvl-2', 'lvl-3'));
      $('riskDisclaimer').textContent = '';
      chips.innerHTML = '';
      return;
    }

    const style = RISK_STYLES[risk.level] || RISK_STYLES[0];
    badge.textContent = style.text;
    const actionEl = $('riskAction');
    actionEl.textContent = risk.action || '';
    actionEl.style.color = style.color;
    badge.style.background = style.bg;
    badge.style.color = style.color;
    sub.textContent = risk.summary || ('At AQI ' + Math.round(risk.aqi));
    steps.forEach((s) => {
      const idx = Number(s.dataset.step);
      s.className = 'risk-step' + (idx <= risk.level ? ' on lvl-' + risk.level : '');
    });
    advice.innerHTML = (risk.advice || []).map((a) => '<li>' + AG.escapeHtml(a) + '</li>').join('');
    $('riskDisclaimer').textContent = risk.disclaimer || '';

    const user = d.user || state.user || {};
    const parts = [];
    parts.push(user.age ? 'Age ' + user.age : '⚠ Age not set');
    if (user.asthma) parts.push('Asthma');
    if (user.respiratory) parts.push('Respiratory');
    if (user.heart_disease) parts.push('Heart');
    if (user.pregnancy) parts.push('Pregnancy');
    if (parts.length === 1) parts.push('No health conditions');
    chips.innerHTML = parts.map((p) => '<span class="chip">' + AG.escapeHtml(p) + '</span>').join('') +
      '<span class="chip" title="You get an alert when AQI reaches this number">Alert at AQI ' + (user.alert_threshold !== undefined ? user.alert_threshold : '—') + '</span>';
    if (risk.profile_complete === false) {
      sub.textContent += ' · using default age 30 (set your age in Edit profile)';
    }
  }

  function sourceLabel(source) {
    if (!source) return 'Baseline model';
    if (source.indexOf('live_history') === 0) return 'Trained on live history';
    if (source.indexOf('synthetic_baseline') === 0) return 'Baseline model';
    return source;
  }

  function renderForecast(d) {
    const list = d.forecast || [];
    const meta = d.forecast_meta || {};
    const source = meta.data_source || (list[0] && list[0].data_source) || '';
    $('forecastSource').textContent = sourceLabel(source);
    $('forecastSource').title = source || '';
    const algo = (meta.algorithm || 'Random Forest Regressor').replace(/ \(.*\)$/, '');
    $('forecastSub').textContent = algo + ' · 7 horizons' + (meta.version ? ' · model ' + meta.version : '');

    destroyChart('forecast');
    const canvas = $('forecastChart');
    const strip = $('forecastStrip');

    if (!list.length) {
      overlayMessage(canvas, 'Forecast will appear after the first data collection.');
      strip.innerHTML = '';
      return;
    }
    clearOverlay(canvas);

    const labels = list.map((f) => AG.dateLabel(f.date));
    const pred = list.map((f) => f.predicted_aqi);
    const lower = list.map((f) => f.lower_bound !== null ? f.lower_bound : f.predicted_aqi);
    const upper = list.map((f) => f.upper_bound !== null ? f.upper_bound : f.predicted_aqi);
    const pointColors = pred.map((v) => AG.aqiColor(v));

    state.charts.forecast = new window.Chart(canvas, {
      type: 'line',
      data: {
        labels,
        datasets: [
          { label: 'Upper bound', data: upper, borderWidth: 0, pointRadius: 0, fill: false },
          { label: '80% range', data: lower, borderWidth: 0, pointRadius: 0, backgroundColor: 'rgba(79,70,229,.12)', fill: '-1' },
          {
            label: 'Predicted AQI', data: pred, borderColor: '#4f46e5', borderWidth: 2.5,
            backgroundColor: 'rgba(79,70,229,.06)', fill: false, tension: 0.35,
            pointRadius: 4, pointHoverRadius: 6, pointBackgroundColor: pointColors, pointBorderColor: '#fff', pointBorderWidth: 2,
          },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: true, labels: { filter: (item) => item.text === 'Predicted AQI', usePointStyle: true, boxWidth: 8 } },
          tooltip: {
            callbacks: {
              label: (ctx) => {
                if (ctx.dataset.label !== 'Predicted AQI') return null;
                const i = ctx.dataIndex;
                const f = list[i];
                const band = AG.bandFor(f.predicted_aqi);
                return 'Predicted: ' + Math.round(f.predicted_aqi) + ' (' + band.name + ') · range ' + Math.round(lower[i]) + '–' + Math.round(upper[i]);
              },
            },
          },
        },
        scales: {
          x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true } },
          y: { beginAtZero: true, suggestedMax: Math.max(200, Math.ceil(Math.max.apply(null, upper) * 1.15 / 50) * 50), grid: { color: '#eef2f7' }, title: { display: true, text: 'AQI' } },
        },
      },
      plugins: [aqiBandsPlugin],
    });

    strip.innerHTML = list.map((f) => {
      const band = AG.bandFor(f.predicted_aqi);
      const weekday = new Date(f.date).toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', weekday: 'short' });
      const dayNum = new Date(f.date).toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short' });
      return '<div class="fc-day" title="80% range: ' + (f.lower_bound !== null ? Math.round(f.lower_bound) : '—') + '–' + (f.upper_bound !== null ? Math.round(f.upper_bound) : '—') + '">' +
        '<div class="d">' + weekday + ' ' + dayNum + '</div>' +
        '<div class="v" style="color:' + band.color + '">' + Math.round(f.predicted_aqi) + '</div>' +
        '<div class="c">' + band.name + '</div>' +
        '<div class="dot" style="background:' + band.color + '"></div></div>';
    }).join('');
  }

  function historyLabel(iso, hours) {
    const d = new Date(iso);
    if (hours <= 24) {
      return d.toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit', hour12: true });
    }
    return d.toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: 'numeric', hour12: true });
  }

  function chartBaseOptions(extra = {}) {
    return Object.assign({
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: { legend: { labels: { usePointStyle: true, boxWidth: 8 } } },
    }, extra);
  }

  function renderHistoryCharts() {
    const rows = state.history;
    const hours = state.historyHours;
    const labels = rows.map((r) => historyLabel(r.recorded_at, hours));

    destroyChart('history');
    const hCanvas = $('historyChart');
    if (!rows.length) {
      overlayMessage(hCanvas, 'No readings in this time range yet.');
    } else {
      clearOverlay(hCanvas);
      state.charts.history = new window.Chart(hCanvas, {
        type: 'line',
        data: {
          labels,
          datasets: [{
            label: 'AQI', data: rows.map((r) => r.aqi),
            borderColor: '#4f46e5', borderWidth: 2.2, tension: 0.3,
            backgroundColor: 'rgba(79,70,229,.08)', fill: true,
            pointRadius: rows.length > 60 ? 0 : 2.5, pointBackgroundColor: rows.map((r) => AG.aqiColor(r.aqi)),
            pointBorderColor: '#fff', pointBorderWidth: 1,
          }],
        },
        options: chartBaseOptions({
          plugins: {
            legend: { display: false },
            tooltip: {
              callbacks: {
                label: (ctx) => {
                  const r = rows[ctx.dataIndex];
                  return 'AQI ' + Math.round(r.aqi) + ' (' + r.category + ') · PM2.5 ' + (r.pm25 !== null ? Math.round(r.pm25) : '—') + ' µg/m³';
                },
              },
            },
          },
          scales: {
            x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 8 } },
            y: { beginAtZero: true, suggestedMax: 150, grid: { color: 'rgba(15,23,42,.04)' }, title: { display: true, text: 'AQI' } },
          },
        }),
        plugins: [aqiBandsPlugin],
      });
    }

    destroyChart('pollutant');
    const pCanvas = $('pollutantChart');
    if (!rows.length) {
      overlayMessage(pCanvas, 'No particulate readings in this range yet.');
    } else {
      clearOverlay(pCanvas);
      state.charts.pollutant = new window.Chart(pCanvas, {
        type: 'line',
        data: {
          labels,
          datasets: [
            { label: 'PM2.5', data: rows.map((r) => r.pm25), borderColor: '#6366f1', backgroundColor: 'rgba(99,102,241,.08)', fill: true, tension: 0.3, borderWidth: 2, pointRadius: rows.length > 40 ? 0 : 2 },
            { label: 'PM10', data: rows.map((r) => r.pm10), borderColor: '#f59e0b', backgroundColor: 'rgba(245,158,11,.06)', fill: true, tension: 0.3, borderWidth: 2, pointRadius: rows.length > 40 ? 0 : 2 },
          ],
        },
        options: chartBaseOptions({
          scales: {
            x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 6 } },
            y: { beginAtZero: true, grid: { color: 'rgba(15,23,42,.04)' }, title: { display: true, text: 'µg/m³' } },
          },
        }),
      });
    }
  }

  function destroyChart(key) {
    if (state.charts[key]) {
      state.charts[key].destroy();
      state.charts[key] = null;
    }
  }

  function overlayMessage(canvas, text) {
    const box = canvas.parentElement;
    let overlay = box.querySelector('.chart-empty');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.className = 'chart-empty';
      box.appendChild(overlay);
    }
    overlay.textContent = text;
  }

  function clearOverlay(canvas) {
    const overlay = canvas.parentElement.querySelector('.chart-empty');
    if (overlay) overlay.remove();
  }

  function renderAlerts(alerts, unread) {
    const badge = $('navAlertBadge');
    if (unread > 0) {
      badge.hidden = false;
      badge.textContent = unread > 99 ? '99+' : String(unread);
    } else {
      badge.hidden = true;
    }
    const list = $('alertList');
    if (!alerts.length) {
      list.innerHTML = '<div class="empty-state">No alerts yet. You will get one when AQI reaches your threshold or your personal risk becomes high.</div>';
      return;
    }
    list.innerHTML = alerts.map((a) =>
      '<div class="alert-item' + (a.read ? '' : ' unread') + '">' +
        '<div class="alert-icon">!</div>' +
        '<div class="alert-body">' +
          '<div class="alert-msg">' + AG.escapeHtml(a.message) + '</div>' +
          '<div class="alert-meta">' +
            '<span>' + AG.fmtIST(a.created_at) + '</span><span>·</span>' +
            '<span>AQI ' + Math.round(a.aqi) + ' · ' + AG.escapeHtml(a.category) + '</span><span>·</span>' +
            '<span>Risk: ' + AG.escapeHtml(a.risk_label) + '</span>' +
            (a.read ? '' : '<button class="btn btn-outline btn-sm" type="button" data-read-alert="' + a.id + '">Mark read</button>') +
          '</div>' +
        '</div>' +
      '</div>').join('');
  }

  // ------------------------------------------------------------------
  // Alerts actions
  // ------------------------------------------------------------------

  async function markAlertRead(id, btn) {
    try {
      await AG.api('/api/alerts/' + id + '/read', { method: 'POST' });
      if (btn) btn.closest('.alert-item').classList.remove('unread');
      btn.remove();
      loadDashboard(true);
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  async function markAllRead() {
    try {
      await AG.api('/api/alerts/read-all', { method: 'POST' });
      AG.toast('All alerts marked as read.', 'success');
      loadDashboard(true);
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  // ------------------------------------------------------------------
  // Profile
  // ------------------------------------------------------------------

  function openProfileModal() {
    const user = (state.dashboard && state.dashboard.user) || state.user;
    if (!user) return;
    $('profileName').value = user.name || '';
    $('profileEmailField').value = user.email || '';
    $('profileAge').value = user.age !== null && user.age !== undefined ? user.age : '';
    $('profileGender').value = user.gender || '';
    $('profileAsthma').checked = !!user.asthma;
    $('profileRespiratory').checked = !!user.respiratory;
    $('profileHeart').checked = !!user.heart_disease;
    $('profilePregnancy').checked = !!user.pregnancy;
    $('profileOther').value = user.other_conditions || '';
    $('profileLocation').value = user.default_location_id || '';
    $('profileThreshold').value = user.alert_threshold !== undefined ? user.alert_threshold : 100;
    $('profileEmail').checked = !!user.notify_email;
    $('profilePhone').value = user.phone || '';
    $('profileSms').checked = !!user.notify_sms;
    $('profileModal').hidden = false;
    setTimeout(() => $('profileName').focus(), 50);
  }

  function closeProfileModal() { $('profileModal').hidden = true; }

  async function saveProfile(e) {
    e.preventDefault();
    const payload = {
      name: $('profileName').value.trim(),
      age: $('profileAge').value === '' ? null : Number($('profileAge').value),
      gender: $('profileGender').value || null,
      asthma: $('profileAsthma').checked,
      respiratory: $('profileRespiratory').checked,
      heart_disease: $('profileHeart').checked,
      pregnancy: $('profilePregnancy').checked,
      other_conditions: $('profileOther').value.trim(),
      default_location_id: $('profileLocation').value ? Number($('profileLocation').value) : null,
      alert_threshold: Number($('profileThreshold').value || 0),
      notify_email: $('profileEmail').checked,
      phone: $('profilePhone').value.trim(),
      notify_sms: $('profileSms').checked,
    };
    try {
      const res = await AG.api('/api/me/profile', { method: 'PUT', body: payload });
      state.user = res.user;
      AG.toast('Profile saved. Risk recalculated.', 'success');
      closeProfileModal();
      loadDashboard(true);
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  async function changeEmail(e) {
    e.preventDefault();
    try {
      const res = await AG.api('/api/me/email', {
        method: 'POST',
        body: { new_email: $('newEmail').value, current_password: $('emailPassword').value },
      });
      $('emailForm').reset();
      $('profileEmailField').value = res.user.email;
      AG.toast(res.message, 'success');
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  async function changePassword(e) {
    e.preventDefault();
    try {
      await AG.api('/api/me/password', {
        method: 'POST',
        body: { current_password: $('currentPassword').value, new_password: $('newPassword').value },
      });
      $('passwordForm').reset();
      AG.toast('Password updated.', 'success');
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  // ------------------------------------------------------------------
  // Map & green route
  // ------------------------------------------------------------------

  function initMap() {
    if (state.map || typeof window.L === 'undefined') return;
    state.map = window.L.map('routeMap', { scrollWheelZoom: false }).setView([11.017, 76.967], 12);
    window.L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(state.map);
    state.stationLayer = window.L.layerGroup().addTo(state.map);
    state.routeLayer = window.L.layerGroup().addTo(state.map);
    renderStations();
    focusMapOnSelected();
  }

  function stationIcon(aqi, name) {
    const color = AG.aqiColor(aqi);
    const label = aqi !== null && aqi !== undefined ? String(Math.round(aqi)) : '–';
    return window.L.divIcon({
      className: '',
      html: '<div class="station-pin" style="background:' + color + '">' + label + '</div>',
      iconSize: [30, 30], iconAnchor: [15, 15],
      tooltipAnchor: [0, -14],
    });
  }

  function renderStations() {
    if (!state.map || !state.stationLayer) return;
    state.stationLayer.clearLayers();
    state.locations.forEach((loc) => {
      const latest = loc.latest;
      const aqi = latest ? latest.aqi : null;
      const marker = window.L.marker([loc.latitude, loc.longitude], { icon: stationIcon(aqi, loc.name), keyboard: false });
      const band = AG.bandFor(aqi);
      marker.bindTooltip(
        '<b>' + AG.escapeHtml(loc.name) + '</b><br>' +
        (latest ? 'AQI ' + Math.round(aqi) + ' · ' + band.name + '<br><span style="color:#64748b">' + AG.timeAgo(latest.recorded_at) + '</span>' : 'No data yet'),
        { direction: 'top', offset: [0, -6] }
      );
      marker.addTo(state.stationLayer);
    });
  }

  function updateStationsLocally(d) {
    if (!d || !d.current) return;
    const loc = state.locations.find((l) => l.id === d.location.id);
    if (loc) {
      loc.latest = d.current;
      renderStations();
    }
  }

  function focusMapOnSelected() {
    if (!state.map) return;
    const loc = state.locations.find((l) => l.id === state.selectedId);
    if (loc && state.routeLayer && state.routeLayer.getLayers().length === 0) {
      state.map.setView([loc.latitude, loc.longitude], 13, { animate: false });
    }
  }

  async function findRoute() {
    const originId = Number($('routeOrigin').value);
    const destId = Number($('routeDestination').value);
    if (!originId || !destId) { AG.toast('Select an origin and a destination.', 'warn'); return; }
    if (originId === destId) { AG.toast('Origin and destination must be different.', 'warn'); return; }
    const btn = $('findRouteBtn');
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Finding routes…';
    try {
      const data = await AG.api('/api/route', {
        method: 'POST',
        body: { origin_location_id: originId, destination_location_id: destId },
      });
      renderRoutes(data);
    } catch (err) {
      AG.toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  }

  function renderRoutes(data) {
    initMap();
    if (!state.map) return;
    state.routeLayer.clearLayers();
    const routes = data.routes || [];
    const allPoints = [];

    routes.forEach((route) => {
      const points = route.polyline || [];
      if (!points.length) return;
      allPoints.push.apply(allPoints, points);
      const isBest = !!route.recommended;
      const line = window.L.polyline(points, {
        color: isBest ? '#16a34a' : '#94a3b8',
        weight: isBest ? 6 : 4,
        opacity: isBest ? 0.92 : 0.75,
        dashArray: route.provider === 'estimate' ? '8 8' : null,
      });
      line.bindTooltip(route.label + (isBest ? ' · Greenest' : '') + '<br>Avg exposure AQI ' + (route.avg_exposure_aqi !== null ? route.avg_exposure_aqi : '—'));
      line.addTo(state.routeLayer);
    });
    if (allPoints.length) {
      state.map.fitBounds(allPoints, { padding: [28, 28] });
    }

    const esc = AG.escapeHtml;
    const maxAvg = Math.max.apply(null, routes.map((r) => r.avg_exposure_aqi || 0).concat([1]));

    // Trip header: AQI at the start and at the destination
    let header = '';
    if (data.origin && data.destination) {
      const end = (label, e) => '<div class="trip-end"><div class="trip-end-label">' + label + '</div>' +
        '<div class="trip-end-name">' + esc(e.name) + '</div>' +
        '<div class="trip-end-aqi" style="color:' + e.color + '">AQI ' + (e.aqi !== null ? e.aqi : '—') + '</div>' +
        '<div class="trip-end-cat">' + esc(e.category) + '</div></div>';
      header = '<div class="trip-ends">' + end('From', data.origin) + '<div class="trip-arrow">→</div>' + end('To', data.destination) + '</div>';
    }

    // Verdict + personal advice
    let verdict = '';
    if (data.verdict) {
      verdict = '<div class="route-verdict"><div class="route-verdict-title">Recommendation</div>' +
        '<div class="route-verdict-text">' + esc(data.verdict) + '</div></div>';
    }
    let personal = '';
    if (data.personal) {
      const st = RISK_STYLES[data.personal.level] || RISK_STYLES[0];
      personal = '<div class="route-personal" style="border-color:' + st.color + '33;background:' + st.bg + '">' +
        '<div class="route-personal-title" style="color:' + st.color + '">For your health: ' + esc(data.personal.action) + '</div>' +
        '<div class="route-personal-sub">' + esc(data.personal.summary) + '</div>' +
        '<ul>' + (data.personal.advice || []).map((x) => '<li>' + esc(x) + '</li>').join('') + '</ul></div>';
    }

    const cards = routes.map((route) => {
      const avg = route.avg_exposure_aqi;
      const color = AG.aqiColor(avg);
      const isBest = !!route.recommended;
      const pct = avg !== null ? Math.max(8, Math.round(avg / maxAvg * 100)) : 0;
      const areas = (route.areas || []).map((a) =>
        '<span class="area-chip" title="' + esc(a.category) + '"><i style="background:' + a.color + '"></i>' + esc(a.name) + ' <b>' + a.aqi + '</b></span>'
      ).join('<span class="area-sep">›</span>');
      const roadChips = (route.roads || []).map((r) =>
        '<span class="road-chip' + (r.major ? ' major' : '') + '" title="' + (r.major ? 'Main road' : 'Local road') + '">' + esc(r.name) + ' <b>' + r.km + ' km</b></span>'
      ).join('<span class="area-sep">›</span>');
      const extra = route.extra_exposure_pct > 0
        ? '<div class="summary">About <b>' + route.extra_exposure_pct + '% more</b> pollution exposure than the greenest route.</div>'
        : (isBest ? '<div class="summary">Lowest pollution exposure for this trip.</div>' : '');
      return '<div class="route-card' + (isBest ? ' best' : '') + '">' +
        '<div class="route-card-head"><h4>' + esc(route.label) + ' · ' + esc(route.summary || 'Driving route') + '</h4>' +
        '<span class="route-badge' + (isBest ? ' best' : '') + '">' + esc(route.tag || '') + '</span></div>' +
        '<div class="route-stats">' +
          '<span><em>Distance</em><b>' + route.distance_km + ' km</b></span>' +
          '<span><em>Travel time</em><b>' + route.duration_min + ' min</b></span>' +
          '<span><em>Average air quality</em><b style="color:' + color + '">AQI ' + (avg !== null ? Math.round(avg) : '—') + '</b></span>' +
          '<span><em>Worst spot</em><b>AQI ' + (route.max_exposure_aqi !== null ? Math.round(route.max_exposure_aqi) : '—') + '</b></span>' +
          (route.main_road_share_pct !== null && route.main_road_share_pct !== undefined ? '<span><em>On main roads</em><b>' + route.main_road_share_pct + '%</b></span>' : '') +
        '</div>' +
        '<div class="exposure-bar" title="Relative pollution exposure"><span style="width:' + pct + '%;background:' + color + '"></span></div>' +
        (roadChips ? '<div class="route-areas"><em>Roads on this route</em><div>' + roadChips + '</div></div>' : '') +
        (areas ? '<div class="route-areas route-monitors"><em>Air monitors nearby</em><div>' + areas + '</div></div>' : '') +
        extra + '</div>';
    }).join('');
    $('routeCards').innerHTML = header + verdict + personal + (cards || '<div class="empty-state">No routes found.</div>') +
      '<div class="route-legend">Average air quality = nearest monitoring areas along the road, plus extra for busy main roads. Lower is better.</div>';

    const providerNames = { google: 'Google Directions', osrm: 'OSRM routing', estimate: 'Straight-line estimate' };
    const notes = [];
    notes.push('Routing: ' + (providerNames[data.provider] || data.provider));
    notes.push((data.stations_used || 0) + ' monitoring stations used for exposure');
    (data.notes || []).forEach((n) => notes.push(n));
    if (data.disclaimer) notes.push(data.disclaimer);
    const notesEl = $('routeNotes');
    notesEl.hidden = false;
    notesEl.textContent = notes.join(' · ');
  }

  // ------------------------------------------------------------------
  // Errors
  // ------------------------------------------------------------------

  function showError(message) {
    const el = $('dataError');
    el.textContent = message;
    el.hidden = false;
  }

  function hideError() {
    $('dataError').hidden = true;
  }
})();
