/* AirGuard admin console controller */
(function () {
  'use strict';
  const AG = window.AirGuard;
  const $ = (id) => document.getElementById(id);
  const shell = $('adminShell');
  const currentUserId = shell ? Number(shell.dataset.userId) : 0;

  const state = {
    overview: null,
    locations: [],
    users: [],
    models: null,
    lookupResults: [],
    editingLocationId: null,
    noticeTimer: null,
  };

  document.addEventListener('DOMContentLoaded', init);

  async function init() {
    AG.setupSidebar();
    bindEvents();
    await Promise.all([loadOverview(), loadUsers(), loadModels(), loadAlerts()]);
    setInterval(() => { if (!document.hidden) loadOverview(); }, 60000);
  }

  function bindEvents() {
    $('addLocationBtn').addEventListener('click', () => openLocationModal(null));
    $('addPresetBtn').addEventListener('click', addPresetAreas);
    $('locLookupBtn').addEventListener('click', lookupLocation);
    $('locLookup').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); lookupLocation(); } });
    $('locationForm').addEventListener('submit', saveLocation);
    $('locationsBody').addEventListener('click', (e) => {
      const edit = e.target.closest('[data-edit-loc]');
      const del = e.target.closest('[data-delete-loc]');
      if (edit) {
        const loc = state.locations.find((l) => l.id === Number(edit.dataset.editLoc));
        if (loc) openLocationModal(loc);
      }
      if (del) deleteLocation(Number(del.dataset.deleteLoc));
    });
    $('usersBody').addEventListener('change', (e) => {
      const sel = e.target.closest('[data-role-select]');
      if (sel) updateUser(Number(sel.dataset.roleSelect), { role: sel.value });
    });
    $('usersBody').addEventListener('click', (e) => {
      const toggle = e.target.closest('[data-toggle-user]');
      const del = e.target.closest('[data-delete-user]');
      if (toggle) {
        const user = state.users.find((u) => u.id === Number(toggle.dataset.toggleUser));
        if (user) updateUser(user.id, { is_active: !user.is_active });
      }
      if (del) deleteUser(Number(del.dataset.deleteUser));
    });
    $('userSearch').addEventListener('input', AG.debounce(() => loadUsers($('userSearch').value.trim()), 250));
    $('retrainBtn').addEventListener('click', retrain);
    $('retrainBtn2').addEventListener('click', retrain);
    $('refreshModelsBtn').addEventListener('click', loadModels);
    $('backfillHistoryBtn').addEventListener('click', backfillHistory);
    $('collectNowBtn').addEventListener('click', collectNow);
    $('refreshAlertsBtn').addEventListener('click', loadAlerts);
    AG.api('/api/locations').then((d) => {
      $('bcLocation').innerHTML = (d.locations || []).map((l) => '<option value="' + l.id + '">' + AG.escapeHtml(l.name) + '</option>').join('');
    }).catch(() => {});
    $('broadcastForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        const res = await AG.api('/api/admin/alerts/broadcast', { method: 'POST', body: { location_id: Number($('bcLocation').value), message: $('bcMessage').value.trim() } });
        AG.toast(res.message, 'success');
        $('bcMessage').value = '';
        loadAlerts();
      } catch (err) { AG.toast(err.message, 'error'); }
    });
    $('settingsForm').addEventListener('submit', saveSettings);
    $('smtpForm').addEventListener('submit', saveSmtp);
    $('smtpTestBtn').addEventListener('click', testSmtp);
    loadSmtp();
    $('locLookupResults').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-lookup-index]');
      if (!btn) return;
      const r = state.lookupResults[Number(btn.dataset.lookupIndex)];
      if (!r) return;
      $('locName').value = r.name || '';
      $('locDistrict').value = r.state || $('locDistrict').value || 'Coimbatore';
      $('locLat').value = r.latitude;
      $('locLng').value = r.longitude;
      $('locLookupResults').innerHTML = '';
    });
    document.querySelectorAll('[data-close-modal]').forEach((btn) => btn.addEventListener('click', closeLocationModal));
    $('locationModal').addEventListener('click', (e) => { if (e.target === $('locationModal')) closeLocationModal(); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeLocationModal(); });
  }

  // ------------------------------------------------------------------
  // Overview
  // ------------------------------------------------------------------

  async function loadOverview() {
    try {
      const data = await AG.api('/api/admin/overview');
      state.overview = data;
      state.locations = data.locations || [];
      renderStats(data.stats);
      renderSystem(data.system);
      renderOverviewLocations(state.locations);
      renderLocations(state.locations);
      renderJobs(data.system);
      populateSettings(data.settings);
      $('overviewUpdated').textContent = 'Updated ' + AG.timeAgo(data.system.server_time);
    } catch (err) {
      if (err.status === 401) window.location.href = '/login';
      else if (err.status === 403) window.location.href = '/dashboard';
      else showNotice(err.message, 'error');
    }
  }

  function renderStats(s) {
    $('statUsers').textContent = s.users;
    $('statLocations').textContent = s.active_locations + ' / ' + s.locations;
    $('statReadings').textContent = s.readings.toLocaleString('en-IN');
    $('statAlerts').textContent = s.alerts.toLocaleString('en-IN');
    $('statReadings24').textContent = s.readings_24h.toLocaleString('en-IN');
    $('statRoutes').textContent = s.route_queries.toLocaleString('en-IN');
  }

  function renderSystem(sys) {
    const openWeatherText = sys.openweather_configured
      ? 'Configured · primary live source'
      : (sys.open_meteo_enabled ? 'Not configured · Open-Meteo live fallback' : (sys.allow_demo_data ? 'Not configured · demo data' : 'Not configured · no data'));
    const rows = [
      ['OpenWeather API (AQI + weather)', sys.openweather_configured, openWeatherText],
      ['Weather feed', true, sys.openweather_configured ? 'OpenWeather current + forecast (Open-Meteo backup)' : (sys.open_meteo_enabled ? 'Open-Meteo current + 7-day forecast' : 'Uses stored reading values')],
      ['Open-Meteo (real-time, no key)', sys.open_meteo_enabled, sys.open_meteo_enabled ? 'Enabled · weather, AQI + history backfill' : 'Disabled'],
      ['Google Maps Directions', sys.google_maps_configured, sys.google_maps_configured ? 'Configured' : 'Not configured · OSRM fallback'],
      ['Firebase Firestore mirror', sys.firebase_configured, sys.firebase_configured ? 'Configured' : 'Not configured'],
      ['SMS alerts', sys.sms_configured, sys.sms_configured ? 'Configured' : 'Not configured'],
      ['Email alerts (SMTP)', sys.smtp_configured, sys.smtp_configured ? 'Configured' : 'Not configured · in-app only'],
      ['Scheduler', sys.scheduler_running, sys.scheduler_running ? 'Running · ' + (sys.scheduler_jobs || []).length + ' jobs' : 'Stopped'],
      ['Database', true, sys.database || 'Configured'],
    ];
    $('systemList').innerHTML = rows.map(([label, ok, text]) =>
      '<div class="system-row"><span>' + AG.escapeHtml(label) + '</span>' +
      '<span class="status-dot ' + (ok ? 'on' : 'off') + '">' + AG.escapeHtml(text) + '</span></div>').join('');
  }

  function renderJobs(sys) {
    const jobs = sys.scheduler_jobs || [];
    const names = { collect_aqi: 'AQI collection', retrain_models: 'Daily model retrain' };
    if (!jobs.length) {
      $('jobsList').innerHTML = '<div class="empty-state">Scheduler is not running in this process.</div>';
      return;
    }
    $('jobsList').innerHTML = jobs.map((j) =>
      '<div class="system-row"><span>' + AG.escapeHtml(names[j.id] || j.id) + '</span>' +
      '<span class="strong">Next run: ' + (j.next_run ? AG.fmtIST(j.next_run) : '—') + '</span></div>').join('');
  }

  function renderOverviewLocations(locations) {
    const body = $('overviewLocationsBody');
    if (!locations.length) {
      body.innerHTML = '<tr><td colspan="5" class="muted">No locations yet.</td></tr>';
      return;
    }
    body.innerHTML = locations.map((loc) => {
      const band = AG.bandFor(loc.latest_aqi);
      const aqiCell = loc.latest_aqi !== null
        ? '<span class="strong" style="color:' + band.color + '">' + Math.round(loc.latest_aqi) + '</span>'
        : '<span class="muted">—</span>';
      return '<tr>' +
        '<td><span class="strong">' + AG.escapeHtml(loc.name) + '</span>' + (loc.active ? '' : ' <span class="chip">inactive</span>') + '</td>' +
        '<td>' + aqiCell + '</td>' +
        '<td>' + (loc.latest_category ? AG.escapeHtml(loc.latest_category) : '—') + '</td>' +
        '<td>' + (loc.latest_source ? ({ demo: 'Demo', openweather: 'OpenWeather', 'open-meteo': 'Open-Meteo', 'open-meteo-history': 'Open-Meteo history' }[loc.latest_source] || loc.latest_source) : '—') + '</td>' +
        '<td class="nowrap">' + (loc.latest_at ? AG.fmtIST(loc.latest_at) : '—') + '</td>' +
        '</tr>';
    }).join('');
  }

  function renderLocations(locations) {
    const body = $('locationsBody');
    if (!locations.length) {
      body.innerHTML = '<tr><td colspan="7" class="muted">No locations yet. Click "+ Add location" or "Add Coimbatore areas".</td></tr>';
      return;
    }
    body.innerHTML = locations.map((loc) =>
      '<tr>' +
      '<td><span class="strong">' + AG.escapeHtml(loc.name) + '</span></td>' +
      '<td>' + AG.escapeHtml(loc.district || '') + '</td>' +
      '<td>' + Number(loc.latitude).toFixed(4) + '</td>' +
      '<td>' + Number(loc.longitude).toFixed(4) + '</td>' +
      '<td>' + (loc.active ? '<span class="chip" style="background:#dcfce7;color:#166534">Active</span>' : '<span class="chip">Inactive</span>') + '</td>' +
      '<td>' + (loc.readings || 0) + '</td>' +
      '<td class="right nowrap">' +
        '<button class="btn btn-outline btn-sm" type="button" data-edit-loc="' + loc.id + '">Edit</button> ' +
        '<button class="btn btn-sm" type="button" style="background:#fee2e2;color:#b91c1c" data-delete-loc="' + loc.id + '">' + (loc.readings > 0 ? 'Deactivate' : 'Delete') + '</button>' +
      '</td></tr>').join('');
  }

  async function addPresetAreas() {
    const btn = $('addPresetBtn');
    btn.disabled = true; btn.textContent = 'Adding areas... (about a minute)';
    try {
      const res = await AG.api('/api/admin/locations/presets', { method: 'POST' });
      AG.toast(res.message, 'success');
      loadOverview();
    } catch (err) { AG.toast(err.message, 'error'); }
    btn.disabled = false; btn.textContent = 'Add Coimbatore areas';
  }

  // ------------------------------------------------------------------
  // Locations
  // ------------------------------------------------------------------

  function openLocationModal(loc) {
    state.editingLocationId = loc ? loc.id : null;
    $('locationModalTitle').textContent = loc ? 'Edit location' : 'Add location';
    $('locId').value = loc ? loc.id : '';
    $('locName').value = loc ? loc.name : '';
    $('locDistrict').value = loc ? loc.district : 'Coimbatore';
    $('locLat').value = loc ? loc.latitude : '';
    $('locLng').value = loc ? loc.longitude : '';
    $('locActive').checked = loc ? !!loc.active : true;
    $('locLookup').value = '';
    $('locLookupResults').innerHTML = '';
    $('locationModal').hidden = false;
    setTimeout(() => $('locName').focus(), 50);
  }

  function closeLocationModal() {
    const modal = $('locationModal');
    if (modal) modal.hidden = true;
  }

  async function lookupLocation() {
    const q = $('locLookup').value.trim();
    if (q.length < 2) { AG.toast('Type at least 2 characters.', 'warn'); return; }
    const btn = $('locLookupBtn');
    btn.disabled = true;
    btn.textContent = 'Searching…';
    try {
      const data = await AG.api('/api/admin/locations/lookup?q=' + encodeURIComponent(q));
      state.lookupResults = data.results || [];
      if (!state.lookupResults.length) {
        $('locLookupResults').innerHTML = '<div class="small muted">No places found. Enter coordinates manually.</div>';
      } else {
        $('locLookupResults').innerHTML = state.lookupResults.map((r, i) =>
          '<button type="button" class="btn btn-outline btn-sm" style="justify-content:flex-start" data-lookup-index="' + i + '">' +
          AG.escapeHtml(r.name) + (r.state ? ', ' + AG.escapeHtml(r.state) : '') + (r.country ? ', ' + AG.escapeHtml(r.country) : '') +
          ' (' + Number(r.latitude).toFixed(4) + ', ' + Number(r.longitude).toFixed(4) + ')</button>').join('');
      }
    } catch (err) {
      AG.toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Search';
    }
  }

  async function saveLocation(e) {
    e.preventDefault();
    const payload = {
      name: $('locName').value.trim(),
      district: $('locDistrict').value.trim() || 'Coimbatore',
      latitude: Number($('locLat').value),
      longitude: Number($('locLng').value),
      active: $('locActive').checked,
    };
    const submit = e.submitter || $('locationForm').querySelector('[type=submit]');
    if (submit) { submit.disabled = true; var oldLabel = submit.textContent; submit.textContent = 'Saving...'; }
    try {
      if (!$('locLat').value || !$('locLng').value) {
        // coordinates left empty: find them from the place name
        const found = await AG.api('/api/admin/locations/lookup?q=' + encodeURIComponent(payload.name));
        const first = (found.results || [])[0];
        if (!first) throw new Error('Could not find coordinates for "' + payload.name + '". Use the search box or type latitude and longitude.');
        payload.latitude = first.latitude; payload.longitude = first.longitude;
      }
      if (state.editingLocationId) {
        await AG.api('/api/admin/locations/' + state.editingLocationId, { method: 'PUT', body: payload });
        AG.toast('Location updated.', 'success');
      } else {
        const res = await AG.api('/api/admin/locations', { method: 'POST', body: payload });
        AG.toast(res.message, 'success');
      }
      closeLocationModal();
      loadOverview();
    } catch (err) { AG.toast(err.message, 'error'); }
    if (submit) { submit.disabled = false; submit.textContent = oldLabel; }
  }

  async function deleteLocation(id) {
    const loc = state.locations.find((l) => l.id === id);
    if (!loc) return;
    const msg = loc.readings > 0
      ? 'This location has stored history, so it will be deactivated and kept for records. Continue?'
      : 'Delete "' + loc.name + '"? This cannot be undone.';
    if (!window.confirm(msg)) return;
    try {
      const res = await AG.api('/api/admin/locations/' + id, { method: 'DELETE' });
      AG.toast(res.message || 'Location removed.', 'success');
      loadOverview();
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  // ------------------------------------------------------------------
  // Users
  // ------------------------------------------------------------------

  async function loadUsers(query = '') {
    try {
      const data = await AG.api('/api/admin/users' + (query ? '?q=' + encodeURIComponent(query) : ''));
      state.users = data.users || [];
      renderUsers(state.users);
    } catch (err) {
      if (err.status !== 401 && err.status !== 403) AG.toast(err.message, 'error');
    }
  }

  function renderUsers(users) {
    const body = $('usersBody');
    if (!users.length) {
      body.innerHTML = '<tr><td colspan="7" class="muted">No users found.</td></tr>';
      return;
    }
    body.innerHTML = users.map((u) => {
      const self = u.id === currentUserId;
      return '<tr>' +
        '<td><span class="strong">' + AG.escapeHtml(u.name) + '</span>' + (self ? ' <span class="chip">you</span>' : '') + '</td>' +
        '<td>' + AG.escapeHtml(u.email) + '</td>' +
        '<td><select class="input" data-role-select="' + u.id + '"' + (self ? ' disabled' : '') + '>' +
          '<option value="user"' + (u.role === 'user' ? ' selected' : '') + '>User</option>' +
          '<option value="admin"' + (u.role === 'admin' ? ' selected' : '') + '>Admin</option>' +
        '</select></td>' +
        '<td>' + (u.default_location_name ? AG.escapeHtml(u.default_location_name) : '<span class="muted">—</span>') + '</td>' +
        '<td>' + (u.is_active ? '<span class="chip" style="background:#dcfce7;color:#166534">Active</span>' : '<span class="chip" style="background:#fee2e2;color:#991b1b">Disabled</span>') + '</td>' +
        '<td class="nowrap">' + AG.fmtIST(u.created_at) + '</td>' +
        '<td class="right nowrap">' +
          '<button class="btn btn-outline btn-sm" type="button" data-toggle-user="' + u.id + '"' + (self ? ' disabled' : '') + '>' + (u.is_active ? 'Disable' : 'Enable') + '</button> ' +
          '<button class="btn btn-danger btn-sm" type="button" data-delete-user="' + u.id + '"' + (self ? ' disabled' : '') + '>Delete</button>' +
        '</td></tr>';
    }).join('');
  }

  async function updateUser(id, payload) {
    try {
      await AG.api('/api/admin/users/' + id, { method: 'PUT', body: payload });
      AG.toast('User updated.', 'success');
      loadUsers($('userSearch').value.trim());
      loadOverview();
    } catch (err) {
      AG.toast(err.message, 'error');
      loadUsers($('userSearch').value.trim());
    }
  }

  async function deleteUser(id) {
    const user = state.users.find((u) => u.id === id);
    if (!user) return;
    if (!window.confirm('Delete user "' + user.name + '" and all their alerts? This cannot be undone.')) return;
    try {
      await AG.api('/api/admin/users/' + id, { method: 'DELETE' });
      AG.toast('User deleted.', 'success');
      loadUsers($('userSearch').value.trim());
      loadOverview();
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  // ------------------------------------------------------------------
  // ML models
  // ------------------------------------------------------------------

  async function loadModels() {
    try {
      const data = await AG.api('/api/admin/models');
      state.models = data;
      renderForecastModel(data.active.forecast);
      renderRiskModel(data.active.risk);
      renderModelHistory(data.history || []);
    } catch (err) {
      if (err.status !== 401 && err.status !== 403) AG.toast(err.message, 'error');
    }
  }

  function importanceList(importances) {
    if (!importances) return '';
    const entries = Object.entries(importances).sort((a, b) => b[1] - a[1]).slice(0, 6);
    return '<div class="mt-3"><div class="small strong" style="margin-bottom:8px">Feature importance</div>' +
      entries.map(([name, value]) =>
        '<div class="small" style="margin-bottom:6px"><div style="display:flex;justify-content:space-between"><span>' +
        AG.escapeHtml(name) + '</span><span class="muted">' + (value * 100).toFixed(1) + '%</span></div>' +
        '<div class="importance-bar"><span style="width:' + Math.max(2, value * 100) + '%"></span></div></div>').join('') + '</div>';
  }

  function metricRow(label, value) {
    return '<dt>' + label + '</dt><dd>' + (value === null || value === undefined || value === '' ? '—' : value) + '</dd>';
  }

  function modelCard(eyebrow, title, registry, body) {
    if (!registry) {
      return '<div class="card"><div class="card-head"><div><div class="eyebrow">' + eyebrow + '</div><div class="card-title">' + title + '</div></div></div>' +
        '<div class="empty-state">No trained model yet. Use “Retrain both models”.</div></div>';
    }
    const reg = registry.registry || registry;
    return '<div class="card"><div class="card-head"><div><div class="eyebrow">' + eyebrow + '</div>' +
      '<div class="card-title">' + title + '</div><div class="card-sub">' + AG.escapeHtml(reg.algorithm || '') + '</div></div>' +
      '<span class="badge small" style="background:#eef2ff;color:#4338ca">v' + AG.escapeHtml(reg.version || '—') + '</span></div>' +
      body(reg, registry) + '</div>';
  }

  function renderForecastModel(active) {
    $('forecastModelCard').innerHTML = modelCard('AQI forecast', 'Random Forest Regressor', active, (reg, wrap) => {
      const m = reg.metrics || {};
      const sourceText = reg.data_source === 'live_history'
        ? 'Live collected history'
        : 'Synthetic baseline (calibrated to latest reading)';
      return '<dl class="kv">' +
        metricRow('Data source', sourceText) +
        metricRow('Trained at', AG.fmtIST(reg.trained_at)) +
        metricRow('Samples', reg.n_samples !== null && reg.n_samples !== undefined ? Number(reg.n_samples).toLocaleString('en-IN') : '—') +
        metricRow('Real history days', wrap.real_days !== undefined ? wrap.real_days : '—') +
        metricRow('Test MAE', m.mae !== null && m.mae !== undefined ? m.mae + ' AQI' : '—') +
        metricRow('Test RMSE', m.rmse !== null && m.rmse !== undefined ? m.rmse : '—') +
        metricRow('Test R²', m.r2 !== null && m.r2 !== undefined ? m.r2 : '—') +
        '</dl>' + importanceList(wrap.feature_importances) +
        (reg.data_source !== 'live_history'
          ? '<div class="disclaimer">Real-data training starts automatically after ' + (state.models ? state.models.min_real_train_days : 60) + ' days of collected history.</div>'
          : '');
    });
  }

  function renderRiskModel(active) {
    $('riskModelCard').innerHTML = modelCard('Health risk', 'Decision Tree Classifier', active, (reg, wrap) => {
      const m = reg.metrics || {};
      const perClass = m.per_class || {};
      const classText = Object.keys(perClass).length
        ? Object.entries(perClass).map(([k, v]) => AG.escapeHtml(k) + ' ' + Math.round(v * 100) + '%').join(' · ')
        : '—';
      return '<dl class="kv">' +
        metricRow('Data source', 'CPCB / WHO guidance rulebook') +
        metricRow('Trained at', AG.fmtIST(reg.trained_at)) +
        metricRow('Training samples', reg.n_samples !== null && reg.n_samples !== undefined ? Number(reg.n_samples).toLocaleString('en-IN') : '—') +
        metricRow('Test accuracy', m.accuracy !== null && m.accuracy !== undefined ? (m.accuracy * 100).toFixed(2) + '%' : '—') +
        metricRow('Per-class recall', classText) +
        '</dl>' + importanceList(wrap.feature_importances) +
        (wrap.tree_rules_preview ? '<details class="mt-2"><summary class="small strong" style="cursor:pointer">Decision tree rules preview</summary><pre class="rules">' + AG.escapeHtml(wrap.tree_rules_preview) + '</pre></details>' : '');
    });
  }

  function renderModelHistory(rows) {
    const body = $('modelHistoryBody');
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="8" class="muted">No training runs recorded yet.</td></tr>';
      return;
    }
    body.innerHTML = rows.map((r) => {
      const m = r.metrics || {};
      let key = '—';
      if (r.model_type === 'forecast' && m.mae !== null && m.mae !== undefined) key = 'MAE ' + m.mae + ' · R² ' + m.r2;
      if (r.model_type === 'risk' && m.accuracy !== null && m.accuracy !== undefined) key = 'Accuracy ' + (m.accuracy * 100).toFixed(2) + '%';
      return '<tr>' +
        '<td><span class="strong">' + (r.model_type === 'forecast' ? 'AQI forecast' : 'Health risk') + '</span></td>' +
        '<td>' + AG.escapeHtml(r.algorithm) + '</td>' +
        '<td>' + AG.escapeHtml(r.version) + '</td>' +
        '<td>' + AG.escapeHtml(r.data_source || '—') + '</td>' +
        '<td>' + (r.n_samples !== null ? Number(r.n_samples).toLocaleString('en-IN') : '—') + '</td>' +
        '<td>' + AG.escapeHtml(key) + '</td>' +
        '<td class="nowrap">' + AG.fmtIST(r.trained_at) + '</td>' +
        '<td>' + (r.active ? '<span class="chip" style="background:#dcfce7;color:#166534">Active</span>' : '<span class="chip">Old</span>') + '</td>' +
        '</tr>';
    }).join('');
  }

  async function retrain() {
    const buttons = [$('retrainBtn'), $('retrainBtn2')];
    const labels = buttons.map((b) => b.textContent);
    buttons.forEach((b) => { b.disabled = true; b.textContent = 'Training…'; });
    showNotice('Training models and regenerating forecasts. This can take a few seconds…', 'info');
    try {
      const res = await AG.api('/api/admin/retrain', { method: 'POST' });
      showNotice(res.message + ' Risk accuracy: ' + ((res.risk.metrics.accuracy || 0) * 100).toFixed(1) + '%. Forecast MAE: ' + (res.forecast.metrics.mae !== null ? res.forecast.metrics.mae + ' AQI' : 'n/a') + '.', 'success');
      AG.toast('Models retrained.', 'success');
      loadModels();
      loadOverview();
    } catch (err) {
      showNotice(err.message, 'error');
      AG.toast(err.message, 'error');
    } finally {
      buttons.forEach((b, i) => { b.disabled = false; b.textContent = labels[i]; });
    }
  }

  async function backfillHistory() {
    if (!window.confirm('Download 90 days of historical daily AQI from Open-Meteo for all active locations and retrain the forecast model? This can take up to a minute.')) return;
    const btn = $('backfillHistoryBtn');
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Backfilling…';
    showNotice('Downloading historical daily AQI and training the forecast model…', 'info');
    try {
      const res = await AG.api('/api/admin/backfill', { method: 'POST', body: { days: 90, force: false, retrain: true } });
      let text = res.message;
      const f = res.models && res.models.forecast;
      if (f) {
        const m = f.metrics || {};
        text += ' Forecast model: ' + (f.data_source === 'live_history' ? 'trained on real history' : 'baseline') + (m.mae !== null && m.mae !== undefined ? ' (MAE ' + m.mae + ' AQI, R² ' + m.r2 + ')' : '') + '.';
      }
      showNotice(text, 'success');
      AG.toast('History backfill finished.', 'success');
      loadModels();
      loadOverview();
    } catch (err) {
      showNotice(err.message, 'error');
      AG.toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  }

  async function collectNow() {
    const btn = $('collectNowBtn');
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Collecting…';
    try {
      const res = await AG.api('/api/admin/collect', { method: 'POST', body: { force: true } });
      let text = 'Collected ' + res.collected + ' of ' + res.locations + ' locations, ' + res.forecasts_generated + ' forecasts refreshed, ' + res.alerts_created + ' alerts created.';
      if (res.errors && res.errors.length) {
        text += ' Errors: ' + res.errors.map((e) => e.location + ': ' + e.error).join('; ');
        showNotice(text, 'warning');
      } else {
        showNotice(text, 'success');
      }
      if (res.errors && res.errors.length) AG.toast('Collection finished with errors.', 'warn');
      else AG.toast('Data collected.', 'success');
      loadOverview();
      loadAlerts();
      loadModels();
    } catch (err) {
      showNotice(err.message, 'error');
      AG.toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  }

  // ------------------------------------------------------------------
  // Alerts & settings
  // ------------------------------------------------------------------

  async function loadAlerts() {
    try {
      const data = await AG.api('/api/admin/alerts?limit=60');
      const body = $('alertsBody');
      const alerts = data.alerts || [];
      if (!alerts.length) {
        body.innerHTML = '<tr><td colspan="8" class="muted">No alerts have been created yet.</td></tr>';
        return;
      }
      body.innerHTML = alerts.map((a) =>
        '<tr>' +
        '<td class="nowrap">' + AG.fmtIST(a.created_at) + '</td>' +
        '<td>' + AG.escapeHtml(a.user_name || '—') + '<div class="tiny muted">' + AG.escapeHtml(a.user_email || '') + '</div></td>' +
        '<td>' + AG.escapeHtml(a.location_name || '—') + '</td>' +
        '<td class="strong">' + Math.round(a.aqi) + '</td>' +
        '<td>' + AG.escapeHtml(a.risk_label) + '</td>' +
        '<td style="max-width:360px">' + AG.escapeHtml(a.message) + '</td>' +
        '<td>' + (a.email_sent ? 'Sent' : '—') + '</td>' +
        '<td>' + (a.sms_sent ? 'Sent' : '—') + '</td>' +
        '</tr>').join('');
    } catch (err) {
      if (err.status !== 401 && err.status !== 403) AG.toast(err.message, 'error');
    }
  }

  function populateSettings(settings) {
    const form = $('settingsForm');
    const active = document.activeElement;
    if (active && form.contains(active)) return; // do not overwrite while editing
    if (!settings) return;
    $('setThreshold').value = settings.default_alert_threshold;
    $('setInterval').value = settings.collection_interval_minutes;
    $('setRetrainHour').value = settings.retrain_hour;
  }

  async function saveSettings(e) {
    e.preventDefault();
    const payload = {
      default_alert_threshold: Number($('setThreshold').value),
      collection_interval_minutes: Number($('setInterval').value),
      retrain_hour: Number($('setRetrainHour').value),
      apply_threshold_to_all: $('setApplyAll').checked,
    };
    try {
      await AG.api('/api/admin/settings', { method: 'PUT', body: payload });
      AG.toast('Settings saved. Scheduler updated.', 'success');
      loadOverview();
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  async function loadSmtp() {
    try {
      const { smtp } = await AG.api('/api/admin/smtp');
      $('smtpHost').value = smtp.host || '';
      $('smtpPort').value = smtp.port || 587;
      $('smtpUser').value = smtp.user || '';
      $('smtpFrom').value = smtp.from_address || '';
      $('smtpTls').checked = !!smtp.tls;
      $('smtpPassword').value = '';
      $('smtpPassword').placeholder = smtp.password_set ? 'Saved (leave empty to keep)' : '';
      const badge = $('smtpBadge');
      badge.textContent = smtp.configured ? 'Email on' : 'Not set';
      badge.className = 'badge ' + (smtp.configured ? 'good' : '');
      if (!$('smtpTestTo').value) $('smtpTestTo').value = '';
    } catch (err) { /* section stays empty */ }
  }

  async function saveSmtp(e) {
    e.preventDefault();
    try {
      const res = await AG.api('/api/admin/smtp', { method: 'PUT', body: {
        host: $('smtpHost').value, port: Number($('smtpPort').value) || 587,
        user: $('smtpUser').value, password: $('smtpPassword').value,
        from_address: $('smtpFrom').value, tls: $('smtpTls').checked } });
      AG.toast(res.message, 'success');
      loadSmtp(); loadOverview();
    } catch (err) { AG.toast(err.message, 'error'); }
  }

  async function testSmtp() {
    const btn = $('smtpTestBtn');
    btn.disabled = true; btn.textContent = 'Sending...';
    try {
      const res = await AG.api('/api/admin/smtp/test', { method: 'POST', body: { to: $('smtpTestTo').value } });
      AG.toast(res.message, 'success');
    } catch (err) { AG.toast(err.message, 'error'); }
    btn.disabled = false; btn.textContent = 'Send test email';
  }

  function showNotice(message, type) {
    const el = $('adminNotice');
    el.className = 'notice ' + (type === 'warning' ? 'demo' : type);
    el.textContent = message;
    el.hidden = false;
    clearTimeout(state.noticeTimer);
    state.noticeTimer = setTimeout(() => { el.hidden = true; }, type === 'error' ? 12000 : 8000);
  }
})();
