/* AirGuard Assistant: floating chat widget with voice input and spoken replies (English / Tamil) */
(function () {
  'use strict';
  if (window.__airguardChat) return;
  window.__airguardChat = true;

  const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  const KEY_LANG = 'ag_chat_lang', KEY_SPEAK = 'ag_chat_speak', KEY_HIST = 'ag_chat_hist';
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const synth = window.speechSynthesis;
  const state = {
    lang: localStorage.getItem(KEY_LANG) || 'auto',
    speak: localStorage.getItem(KEY_SPEAK) === '1',
    open: false, busy: false, listening: false, rec: null, hist: [],
  };

  const ICON = '<svg viewBox="0 0 48 48" width="30" height="30" aria-hidden="true"><circle cx="19" cy="18" r="8" fill="#fde68a"/>'
    + '<g stroke="#fbbf24" stroke-width="2.4" stroke-linecap="round"><path d="M19 4v3M7 18H4M34 18h-3M10.5 9.5l2 2M27.5 9.5l-2 2"/></g>'
    + '<path d="M16 36a7 7 0 0 1 1.2-13.9A9 9 0 0 1 34.6 24 6 6 0 0 1 34 36z" fill="#fff"/></svg>';
  const MIC = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
  const SEND = '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor"><path d="M3 20.5 21 12 3 3.5l.02 6.6L15 12 3.02 13.9z"/></svg>';
  const SPK = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 5 6 9H3v6h3l5 4zM15.5 8.5a5 5 0 0 1 0 7M18.5 6a9 9 0 0 1 0 12"/></svg>';

  const T = {
    en: { title: 'AirGuard Assistant', sub: 'AQI, weather and health help', ph: 'Ask about air, weather, health…', listen: 'Listening…',
      nomic: 'Voice input is not supported in this browser. Please use Chrome or Edge.', err: 'Sorry, something went wrong. Please try again.',
      novoice: 'Tamil voice is not installed on this device, so I cannot read it aloud. You can still read the text.', hello: 'Hi! Ask me about AQI, weather, or health advice. You can type or tap the mic.' },
    ta: { title: 'AirGuard உதவியாளர்', sub: 'AQI, வானிலை, உடல்நல உதவி', ph: 'காற்று, வானிலை, உடல்நலம் பற்றி கேளுங்கள்…', listen: 'கேட்கிறேன்…',
      nomic: 'இந்த உலாவியில் குரல் உள்ளீடு இல்லை. Chrome அல்லது Edge பயன்படுத்தவும்.', err: 'மன்னிக்கவும், ஏதோ தவறு. மீண்டும் முயற்சிக்கவும்.',
      novoice: 'இந்த சாதனத்தில் தமிழ் குரல் நிறுவப்படவில்லை, அதனால் சத்தமாகப் படிக்க முடியாது. எழுத்தில் படிக்கலாம்.', hello: 'வணக்கம்! AQI, வானிலை, உடல்நல ஆலோசனை பற்றி கேளுங்கள். தட்டச்சு செய்யலாம் அல்லது மைக்கை அழுத்தலாம்.' },
  };
  const tr = () => (state.lang === 'ta' ? T.ta : T.en);

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // ---- DOM
  const root = document.createElement('div');
  root.className = 'agc';
  root.innerHTML = `
    <button class="agc-fab" id="agcFab" type="button" aria-label="Open AirGuard assistant" title="AirGuard Assistant">${ICON}<span class="agc-dot"></span></button>
    <section class="agc-panel" id="agcPanel" role="dialog" aria-label="AirGuard assistant" hidden>
      <header class="agc-head">
        <div class="agc-logo">${ICON}</div>
        <div class="agc-ttl"><strong id="agcTitle"></strong><span id="agcSub"></span></div>
        <select id="agcLang" aria-label="Language">
          <option value="auto">Auto</option><option value="en">English</option><option value="ta">தமிழ்</option>
        </select>
        <button class="agc-ic" id="agcSpeakTog" type="button" title="Read replies aloud">${SPK}</button>
        <button class="agc-ic" id="agcClose" type="button" aria-label="Close">✕</button>
      </header>
      <div class="agc-msgs" id="agcMsgs" aria-live="polite"></div>
      <div class="agc-sugg" id="agcSugg"></div>
      <form class="agc-form" id="agcForm" autocomplete="off">
        <button class="agc-mic" id="agcMic" type="button" aria-label="Speak">${MIC}</button>
        <input id="agcInput" type="text" maxlength="500" />
        <button class="agc-send" id="agcSend" type="submit" aria-label="Send">${SEND}</button>
      </form>
      <div class="agc-foot">Screening guide only, not medical advice.</div>
    </section>`;
  document.body.appendChild(root);

  const $ = (id) => document.getElementById(id);
  const fab = $('agcFab'), panel = $('agcPanel'), msgs = $('agcMsgs'), sugg = $('agcSugg');
  const input = $('agcInput'), micBtn = $('agcMic'), langSel = $('agcLang'), speakTog = $('agcSpeakTog');

  function applyLang() {
    const t = tr();
    $('agcTitle').textContent = t.title; $('agcSub').textContent = t.sub; input.placeholder = t.ph;
    langSel.value = state.lang;
    speakTog.classList.toggle('on', state.speak);
    speakTog.title = state.speak ? 'Voice replies: on' : 'Voice replies: off';
  }

  // ---- speech output
  function cleanForSpeech(text) {
    return text.replace(/[•]/g, '. ').replace(/https?:\/\/\S+/g, '').replace(/\n+/g, '. ').replace(/\s+/g, ' ')
      .replace(/µg\/m³/g, 'micrograms per cubic metre').replace(/°C/g, state.curLang === 'ta' ? ' டிகிரி செல்சியஸ்' : ' degrees Celsius')
      .replace(/AQI/g, state.curLang === 'ta' ? 'ஏ கியூ ஐ' : 'A Q I').replace(/PM2\.5/g, 'PM two point five').trim();
  }
  function pickVoice(lang) {
    if (!synth) return null;
    const voices = synth.getVoices() || [];
    const base = lang.split('-')[0];
    return voices.find((v) => v.lang === lang) || voices.find((v) => v.lang.toLowerCase().startsWith(base)) || null;
  }
  function speak(text, lang) {
    if (!synth) return;
    synth.cancel();
    const code = lang === 'ta' ? 'ta-IN' : 'en-IN';
    state.curLang = lang;
    const u = new SpeechSynthesisUtterance(cleanForSpeech(text));
    u.lang = code; u.rate = 1;
    const v = pickVoice(code) || (lang === 'en' ? pickVoice('en-US') : null);
    if (v) u.voice = v;
    else if (lang === 'ta') { addBot(T.ta.novoice, 'ta', [], true); return; }
    synth.speak(u);
  }
  if (synth && synth.onvoiceschanged !== undefined) synth.onvoiceschanged = () => {};

  // ---- messages
  function persist() { try { sessionStorage.setItem(KEY_HIST, JSON.stringify(state.hist.slice(-30))); } catch (e) { /* ignore */ } }
  function bubble(role, text, lang) {
    const div = document.createElement('div');
    div.className = 'agc-m ' + role;
    div.innerHTML = `<div class="agc-b">${esc(text).replace(/\n/g, '<br>')}</div>`;
    if (role === 'bot') {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'agc-say'; b.title = 'Listen'; b.setAttribute('aria-label', 'Listen'); b.innerHTML = SPK;
      b.addEventListener('click', () => speak(text, lang || 'en'));
      div.appendChild(b);
    }
    msgs.appendChild(div);
    msgs.scrollTop = msgs.scrollHeight;
    return div;
  }
  function setSuggestions(list) {
    sugg.innerHTML = '';
    (list || []).forEach((s) => {
      const b = document.createElement('button');
      b.type = 'button'; b.textContent = s; b.addEventListener('click', () => send(s));
      sugg.appendChild(b);
    });
  }
  function addBot(text, lang, suggestions, noHist) {
    bubble('bot', text, lang);
    if (!noHist) { state.hist.push({ r: 'bot', t: text, l: lang }); persist(); }
    if (suggestions) setSuggestions(suggestions);
  }
  function typing(on) {
    let el = $('agcTyping');
    if (on && !el) {
      el = document.createElement('div'); el.id = 'agcTyping'; el.className = 'agc-m bot';
      el.innerHTML = '<div class="agc-b agc-typing"><i></i><i></i><i></i></div>';
      msgs.appendChild(el); msgs.scrollTop = msgs.scrollHeight;
    } else if (!on && el) el.remove();
  }

  function currentLocationId() {
    const sel = document.getElementById('locationSelect');
    return sel && sel.value ? sel.value : null;
  }

  async function send(text) {
    text = (text || '').trim();
    if (!text || state.busy) return;
    if (state.listening) stopListening();
    bubble('user', text); state.hist.push({ r: 'user', t: text }); persist();
    input.value = ''; setSuggestions([]); state.busy = true; typing(true);
    try {
      const res = await fetch('/api/chat', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF, Accept: 'application/json' },
        body: JSON.stringify({ message: text, lang: state.lang, location_id: currentLocationId() }),
      });
      const data = await res.json().catch(() => ({}));
      typing(false);
      if (!res.ok) { addBot(data.error || tr().err, state.lang === 'ta' ? 'ta' : 'en', null, true); return; }
      addBot(data.reply, data.lang, data.suggestions);
      if (state.speak) speak(data.reply, data.lang);
    } catch (e) {
      typing(false); addBot(tr().err, 'en', null, true);
    } finally { state.busy = false; }
  }

  // ---- speech input
  function stopListening() {
    state.listening = false; micBtn.classList.remove('rec');
    if (state.rec) { try { state.rec.stop(); } catch (e) { /* ignore */ } }
  }
  function startListening() {
    if (!SR) { addBot(tr().nomic, state.lang === 'ta' ? 'ta' : 'en', null, true); return; }
    if (synth) synth.cancel();
    const rec = new SR();
    rec.lang = state.lang === 'ta' ? 'ta-IN' : 'en-IN';
    rec.interimResults = true; rec.maxAlternatives = 1; rec.continuous = false;
    let finalText = '';
    rec.onstart = () => { state.listening = true; micBtn.classList.add('rec'); input.placeholder = tr().listen; };
    rec.onresult = (ev) => {
      let interim = '';
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const r = ev.results[i];
        if (r.isFinal) finalText += r[0].transcript; else interim += r[0].transcript;
      }
      input.value = (finalText + interim).trim();
    };
    rec.onerror = () => { stopListening(); applyLang(); };
    rec.onend = () => {
      state.listening = false; micBtn.classList.remove('rec'); applyLang();
      const t = (finalText || input.value).trim();
      if (t) { state.speak = true; localStorage.setItem(KEY_SPEAK, '1'); applyLang(); send(t); }
    };
    state.rec = rec;
    try { rec.start(); } catch (e) { stopListening(); }
  }

  // ---- wiring
  function toggle(open) {
    state.open = open === undefined ? !state.open : open;
    panel.hidden = !state.open;
    root.classList.toggle('open', state.open);
    if (state.open) {
      if (!msgs.children.length) {
        try { state.hist = JSON.parse(sessionStorage.getItem(KEY_HIST) || '[]'); } catch (e) { state.hist = []; }
        if (state.hist.length) state.hist.forEach((m) => bubble(m.r, m.t, m.l));
        else addBot(tr().hello, state.lang === 'ta' ? 'ta' : 'en', null, true);
        if (window.__agcDefaultSugg) setSuggestions(window.__agcDefaultSugg);
        if (!state.hist.length) fetchSuggestions();
      }
      setTimeout(() => input.focus(), 50);
    } else if (synth) synth.cancel();
  }
  async function fetchSuggestions() {
    try {
      const res = await fetch('/api/chat', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF }, body: JSON.stringify({ message: '', lang: state.lang, location_id: currentLocationId() }) });
      const d = await res.json(); if (d.suggestions) setSuggestions(d.suggestions);
    } catch (e) { /* ignore */ }
  }

  fab.addEventListener('click', () => toggle());
  $('agcClose').addEventListener('click', () => toggle(false));
  $('agcForm').addEventListener('submit', (e) => { e.preventDefault(); send(input.value); });
  micBtn.addEventListener('click', () => (state.listening ? stopListening() : startListening()));
  langSel.addEventListener('change', () => { state.lang = langSel.value; localStorage.setItem(KEY_LANG, state.lang); applyLang(); fetchSuggestions(); });
  speakTog.addEventListener('click', () => {
    state.speak = !state.speak; localStorage.setItem(KEY_SPEAK, state.speak ? '1' : '0'); applyLang();
    if (!state.speak && synth) synth.cancel();
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && state.open) toggle(false); });
  applyLang();
  window.AirGuardChat = { open: () => toggle(true), send };
})();
