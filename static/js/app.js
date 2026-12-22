/* AirGuard shared front-end helpers */
(function () {
  'use strict';

  const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';

  const AQI_BANDS = [
    { max: 50, name: 'Good', color: '#16a34a' },
    { max: 100, name: 'Satisfactory', color: '#65a30d' },
    { max: 200, name: 'Moderate', color: '#f59e0b' },
    { max: 300, name: 'Poor', color: '#f97316' },
    { max: 400, name: 'Very Poor', color: '#dc2626' },
    { max: 500, name: 'Severe', color: '#7f1d1d' },
  ];

  async function api(path, options = {}) {
    const opts = Object.assign({ method: 'GET' }, options);
    const method = (opts.method || 'GET').toUpperCase();
    const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
    if (opts.body !== undefined && opts.body !== null) {
      if (!(opts.body instanceof FormData)) {
        headers['Content-Type'] = 'application/json';
        if (typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
      }
    }
    if (method !== 'GET' && method !== 'HEAD') headers['X-CSRF-Token'] = CSRF;
    opts.headers = headers;

    let res;
    try {
      res = await fetch(path, opts);
    } catch (networkError) {
      const err = new Error('Network error. Check that the server is running.');
      err.status = 0;
      throw err;
    }
    let data = null;
    const text = await res.text();
    if (text) { try { data = JSON.parse(text); } catch (e) { data = null; } }
    if (!res.ok) {
      const message = (data && (data.error || data.message)) || ('Request failed (HTTP ' + res.status + ').');
      const err = new Error(message);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function toast(message, type = 'info') {
    const root = document.getElementById('toast-root');
    if (!root) return;
    const el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.textContent = message;
    root.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity .3s';
      setTimeout(() => el.remove(), 320);
    }, type === 'error' ? 6000 : 4000);
  }

  function escapeHtml(value) {
    return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  function bandFor(aqi) {
    if (aqi === null || aqi === undefined || isNaN(Number(aqi))) {
      return { max: null, name: 'Unknown', color: '#94a3b8', index: -1 };
    }
    const value = Number(aqi);
    for (let i = 0; i < AQI_BANDS.length; i++) {
      if (value <= AQI_BANDS[i].max) return Object.assign({ index: i }, AQI_BANDS[i]);
    }
    const last = AQI_BANDS[AQI_BANDS.length - 1];
    return Object.assign({ index: AQI_BANDS.length - 1 }, last);
  }

  function aqiColor(aqi) { return bandFor(aqi).color; }

  function fmtIST(iso, extra = {}) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    return d.toLocaleString('en-IN', Object.assign({
      timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short',
      hour: 'numeric', minute: '2-digit', hour12: true,
    }, extra));
  }

  function timeAgo(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    const diff = Math.max(0, (Date.now() - d.getTime()) / 1000);
    if (diff < 60) return 'just now';
    if (diff < 3600) return Math.floor(diff / 60) + ' min ago';
    if (diff < 86400) return Math.floor(diff / 3600) + ' h ago';
    return Math.floor(diff / 86400) + ' d ago';
  }

  function dateLabel(iso) {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso || '—');
    return d.toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', weekday: 'short', day: 'numeric', month: 'short' });
  }

  function debounce(fn, wait = 300) {
    let timer = null;
    return function () {
      const args = arguments;
      clearTimeout(timer);
      timer = setTimeout(() => fn.apply(this, args), wait);
    };
  }

  // ------------------------------------------------------------------
  // Weather helpers
  // ------------------------------------------------------------------

  // Inline SVG weather icons. `key` comes from the backend weather service
  // (clear-day, clear-night, partly-day, partly-night, cloudy, fog, drizzle,
  // rain, showers, thunder, snow).
  function weatherIcon(key, cls) {
    const raw = String(key || 'cloudy');
    const base = raw.replace(/-(day|night)$/, '');
    const night = raw.endsWith('-night');

    const SUN = '<circle cx="32" cy="32" r="10.5" fill="#fbbf24"/>' +
      '<g stroke="#fbbf24" stroke-width="4" stroke-linecap="round"><path d="M32 8v6M32 50v6M8 32h6M50 32h6M15 15l4.2 4.2M44.8 44.8 49 49M49 15l-4.2 4.2M19.2 44.8 15 49"/></g>';
    const SUN_SMALL = '<g transform="translate(18 18)"><circle cx="0" cy="0" r="8.5" fill="#fbbf24"/>' +
      '<g stroke="#fbbf24" stroke-width="3.4" stroke-linecap="round"><path d="M0-15v4M0 11v4M-15 0h4M11 0h4M-10.5-10.5l2.8 2.8M7.7 7.7l2.8 2.8M10.5-10.5 7.7-7.7M-7.7 7.7l-2.8 2.8"/></g></g>';
    const MOON = '<path d="M41 12a21 21 0 1 0 11 33A17.5 17.5 0 0 1 41 12Z" fill="#e2e8f0"/>' +
      '<circle cx="47" cy="17" r="1.6" fill="#fef9c3"/><circle cx="53" cy="26" r="1.2" fill="#fef9c3"/>';
    const CLOUD = '<g fill="#f8fbff"><circle cx="22" cy="36" r="10"/><circle cx="34" cy="29" r="13"/>' +
      '<circle cx="45" cy="37" r="9.5"/><rect x="18" y="36" width="31" height="12" rx="6"/></g>';
    const CLOUD_BACK = '<g fill="#ffffff" opacity=".5" transform="translate(3 -8) scale(.92)">' +
      '<circle cx="22" cy="36" r="10"/><circle cx="34" cy="29" r="13"/><circle cx="45" cy="37" r="9.5"/>' +
      '<rect x="18" y="36" width="31" height="12" rx="6"/></g>';

    let inner = '';
    if (base === 'clear') {
      inner = night
        ? MOON + '<circle cx="15" cy="16" r="1.4" fill="#e2e8f0"/><circle cx="21" cy="42" r="1.2" fill="#cbd5e1"/>'
        : SUN;
    } else if (base === 'partly') {
      inner = night
        ? '<g transform="translate(2 -2) scale(.92)">' + MOON + '</g>' +
          '<g transform="translate(8 10) scale(.84)">' + CLOUD + '</g>'
        : SUN_SMALL + '<g transform="translate(8 10) scale(.84)">' + CLOUD + '</g>';
    } else if (base === 'cloudy') {
      inner = CLOUD_BACK + CLOUD;
    } else if (base === 'fog') {
      inner = '<g transform="translate(0 -7)">' + CLOUD + '</g>' +
        '<g stroke="#e2e8f0" stroke-width="3.6" stroke-linecap="round"><path d="M13 49h38M17 56h30M22 62h20"/></g>';
    } else if (base === 'drizzle') {
      inner = '<g transform="translate(0 -2)">' + CLOUD + '</g>' +
        '<g fill="#7dd3fc"><circle cx="22" cy="54" r="2.4"/><circle cx="32" cy="56" r="2.4"/>' +
        '<circle cx="42" cy="54" r="2.4"/><circle cx="27" cy="61" r="2"/><circle cx="37" cy="61" r="2"/></g>';
    } else if (base === 'showers') {
      inner = '<g transform="translate(0 -3)">' + CLOUD + '</g>' +
        '<g stroke="#7dd3fc" stroke-width="4" stroke-linecap="round"><path d="M22 51l-4 8M32 51l-4 8M42 51l-4 8M50 51l-3 6"/></g>';
    } else if (base === 'rain') {
      inner = '<g transform="translate(0 -3)">' + CLOUD + '</g>' +
        '<g stroke="#7dd3fc" stroke-width="4" stroke-linecap="round"><path d="M24 51l-3 8M34 51l-3 8M44 51l-3 8"/></g>';
    } else if (base === 'thunder') {
      inner = '<g transform="translate(0 -4)">' + CLOUD + '</g>' +
        '<path d="M35 46 26 58h7l-3 7 14-14h-7l4-5Z" fill="#fde047"/>';
    } else if (base === 'snow') {
      inner = '<g transform="translate(0 -3)">' + CLOUD + '</g>' +
        '<g fill="#e0f2fe"><circle cx="22" cy="54" r="2.6"/><circle cx="32" cy="58" r="2.6"/>' +
        '<circle cx="42" cy="54" r="2.6"/></g>';
    } else {
      inner = CLOUD;
    }
    return '<svg class="wx-icon ' + (cls || '') + '" viewBox="0 0 64 64" aria-hidden="true" focusable="false">' + inner + '</svg>';
  }

  const WIND_DIRS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
  function compass(deg) {
    if (deg === null || deg === undefined || isNaN(Number(deg))) return '';
    return WIND_DIRS[Math.round(Number(deg) / 45) % 8];
  }

  // Show HH:MM in IST. Handles full ISO timestamps and local naive strings
  // such as "2026-12-21T06:30" (Open-Meteo sunrise/sunset, already IST).
  function timeHM(value) {
    if (!value) return '—';
    const text = String(value);
    const naive = text.match(/T(\d{2}):(\d{2})/);
    const hasZone = /Z$|[+-]\d{2}:?\d{2}$/.test(text);
    let hours, minutes;
    if (naive && !hasZone) {
      hours = Number(naive[1]);
      minutes = Number(naive[2]);
    } else {
      const d = new Date(text);
      if (isNaN(d.getTime())) return '—';
      const parts = d.toLocaleTimeString('en-IN', {
        timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit', hour12: true,
      });
      return parts;
    }
    const suffix = hours >= 12 ? 'PM' : 'AM';
    const h12 = ((hours + 11) % 12) + 1;
    return h12 + ':' + String(minutes).padStart(2, '0') + ' ' + suffix;
  }

  function providerLabel(provider) {
    return ({
      openweather: 'OpenWeather live',
      'open-meteo': 'Open-Meteo live',
      reading: 'From latest reading',
      demo: 'Simulated',
    })[provider] || 'Weather unavailable';
  }

  function weatherDayTile(day) {
    if (!day) return '';
    const d = new Date(day.date + 'T12:00:00+05:30');
    const ok = !isNaN(d.getTime());
    const wd = ok ? d.toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', weekday: 'short' }) : '';
    const dn = ok ? d.toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short' }) : '';
    const tmax = day.tmax !== null && day.tmax !== undefined ? Math.round(day.tmax) + '°' : '–';
    const tmin = day.tmin !== null && day.tmin !== undefined ? Math.round(day.tmin) + '°' : '';
    const pop = day.precip_prob !== null && day.precip_prob !== undefined
      ? '<span class="pop">' + Math.round(day.precip_prob) + '% rain</span>' : '';
    return '<div class="wx-day" title="' + escapeHtml(day.condition || '') + '">' +
      '<span class="wd">' + wd + '<small>' + dn + '</small></span>' +
      weatherIcon(day.icon, 'sm') +
      '<span class="temps"><b>' + tmax + '</b>' + (tmin ? ' <i>' + tmin + '</i>' : '') + '</span>' +
      pop + '</div>';
  }

  function setupSidebar() {
    const sidebar = document.getElementById('sidebar');
    const backdrop = document.getElementById('sidebarBackdrop');
    const menuBtn = document.getElementById('menuBtn');
    if (!sidebar) return;
    const close = () => {
      sidebar.classList.remove('open');
      if (backdrop) backdrop.hidden = true;
    };
    const open = () => {
      sidebar.classList.add('open');
      if (backdrop) backdrop.hidden = false;
    };
    if (menuBtn) menuBtn.addEventListener('click', () => {
      if (sidebar.classList.contains('open')) close(); else open();
    });
    if (backdrop) backdrop.addEventListener('click', close);
    const navItems = Array.from(document.querySelectorAll('[data-nav]'));
    navItems.forEach((item) => {
      item.addEventListener('click', () => {
        navItems.forEach((n) => n.classList.remove('active'));
        item.classList.add('active');
        close();
      });
    });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
  }

  // ------------------------------------------------------------------
  // Landing page
  // ------------------------------------------------------------------

  async function initLanding() {
    const strip = document.getElementById('cityStrip');
    if (!strip) return;
    let items = [];
    try {
      const data = await api('/api/locations');
      items = data.locations || [];
      if (!items.length) {
        strip.innerHTML = '<div class="empty-state">No monitoring locations are configured yet.</div>';
      } else {
        strip.innerHTML = items.map((loc) => {
          const latest = loc.latest;
          const aqi = latest ? Math.round(latest.aqi) : null;
          const band = bandFor(aqi);
          const temp = latest && latest.temperature !== null && latest.temperature !== undefined
            ? Math.round(latest.temperature) + '°C' : '';
          const hum = latest && latest.humidity !== null && latest.humidity !== undefined
            ? Math.round(latest.humidity) + '%' : '';
          const wx = temp ? '<div class="cw">' + temp + (hum ? ' · ' + hum + ' humidity' : '') + '</div>' : '';
          return '<a class="city-chip" href="' + (document.body.dataset.auth === '1' ? '/dashboard' : '/login') + '" style="text-decoration:none;color:inherit">' +
            '<div style="min-width:0"><div class="n">' + escapeHtml(loc.name) + '</div>' +
            '<div class="c" style="color:' + band.color + '">' + (latest ? escapeHtml(band.name) : 'No data yet') + '</div>' + wx + '</div>' +
            '<div class="a" style="color:' + band.color + '">' + (aqi !== null ? aqi : '–') + '</div></a>';
        }).join('');
      }
    } catch (err) {
      strip.innerHTML = '<div class="empty-state">Live snapshot is unavailable right now.</div>';
      return;
    }
    loadLandingWeather(items);
  }

  async function loadLandingWeather(items) {
    const box = document.getElementById('landingWeather');
    if (!box || !items || !items.length) return;
    const first = items[0];
    try {
      const w = await api('/api/locations/' + first.id + '/weather');
      const cur = w.current;
      if (!cur) throw new Error('no weather');
      box.dataset.sky = cur.sky || 'clear';
      const place = document.getElementById('lwPlace');
      if (place) place.textContent = first.name + (first.district ? ', ' + first.district : '');
      const prov = document.getElementById('lwProvider');
      if (prov) prov.textContent = providerLabel(w.provider);
      const iconEl = document.getElementById('lwIcon');
      if (iconEl) iconEl.innerHTML = weatherIcon(cur.icon);
      const tempEl = document.getElementById('lwTemp');
      if (tempEl) tempEl.innerHTML = (cur.temperature !== null && cur.temperature !== undefined ? Math.round(cur.temperature) : '–') + '<span>°C</span>';
      const condEl = document.getElementById('lwCond');
      if (condEl) {
        const feels = cur.feels_like !== null && cur.feels_like !== undefined
          ? ' · Feels like ' + Math.round(cur.feels_like) + '°C' : '';
        condEl.textContent = (cur.condition || '') + feels;
      }
      const stats = [];
      if (cur.humidity !== null && cur.humidity !== undefined) stats.push(['Humidity', Math.round(cur.humidity) + '%']);
      if (cur.wind_speed !== null && cur.wind_speed !== undefined) {
        stats.push(['Wind', Math.round(cur.wind_speed) + ' km/h' + (cur.wind_direction !== null && cur.wind_direction !== undefined ? ' ' + compass(cur.wind_direction) : '')]);
      }
      if (cur.pressure !== null && cur.pressure !== undefined) stats.push(['Pressure', Math.round(cur.pressure) + ' hPa']);
      if (cur.cloud_cover !== null && cur.cloud_cover !== undefined) stats.push(['Clouds', Math.round(cur.cloud_cover) + '%']);
      if (cur.sunrise) stats.push(['Sunrise', timeHM(cur.sunrise)]);
      if (cur.sunset) stats.push(['Sunset', timeHM(cur.sunset)]);
      const statsEl = document.getElementById('lwStats');
      if (statsEl) statsEl.innerHTML = stats.map(([l, v]) =>
        '<div class="lw-stat"><span>' + l + '</span><b>' + v + '</b></div>').join('');
      const daysEl = document.getElementById('lwDays');
      if (daysEl) daysEl.innerHTML = (w.daily || []).slice(0, 7).map(weatherDayTile).join('');
    } catch (err) {
      const condEl = document.getElementById('lwCond');
      if (condEl) condEl.textContent = 'Live weather is unavailable right now.';
    }
  }

  function setupPasswordToggles() {
    document.querySelectorAll('input[type="password"]').forEach(function (input) {
      if (input.dataset.pwToggle) return;
      input.dataset.pwToggle = '1';
      var wrap = document.createElement('div');
      wrap.className = 'pw-wrap';
      input.parentNode.insertBefore(wrap, input);
      wrap.appendChild(input);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'pw-toggle';
      btn.textContent = 'Show';
      btn.setAttribute('aria-label', 'Show password');
      btn.addEventListener('click', function () {
        var show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        btn.textContent = show ? 'Hide' : 'Show';
        btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
      });
      wrap.appendChild(btn);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setupPasswordToggles);
  else setupPasswordToggles();

  window.AirGuard = {
    api, toast, escapeHtml, bandFor, aqiColor, AQI_BANDS,
    fmtIST, timeAgo, dateLabel, debounce, setupSidebar, initLanding,
    weatherIcon, weatherDayTile, compass, timeHM, providerLabel,
  };
})();
