/* GrocerClaw Mini App — JS vanilla (sin frameworks ni build step) */
(() => {
  'use strict';

  const params = new URLSearchParams(window.location.search);
  const WEB_TOKEN = params.get('token') || '';

  const AGENT_ACTION_LABEL = 'Pedir al agente';

  const state = {
    view: 'summary',
    inventory: [],
    inventoryQuery: '',
    cart: { items: [], count: 0, total: 0 },
    summary: null,
    flyers: null,
    plan: null
  };

  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value == null ? '' : value)
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;');
  const num = (value) => {
    const n = Number(value || 0);
    return Number.isFinite(n) ? (Math.round(n * 1000) / 1000).toString().replace('.', ',') : '0';
  };
  const eur = (value) => `${Number(value || 0).toFixed(2).replace('.', ',')} €`;
  const dayEs = (iso) => {
    if (!iso) return '';
    const parts = String(iso).split('-');
    return parts.length === 3 ? `${parts[2]}/${parts[1]}/${parts[0]}` : String(iso);
  };

  async function api(path, options = {}) {
    const opts = Object.assign({ method: 'GET', headers: {} }, options);
    opts.headers = Object.assign({}, opts.headers);
    if (WEB_TOKEN) opts.headers['X-Web-Token'] = WEB_TOKEN;
    const sep = path.includes('?') ? '&' : '?';
    const url = WEB_TOKEN ? `${path}${sep}token=${encodeURIComponent(WEB_TOKEN)}` : path;
    const resp = await fetch(url, opts);
    let data = null;
    try { data = await resp.json(); } catch (_) { data = null; }
    if (!resp.ok) {
      const msg = (data && (data.error || data.message)) || `HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return data;
  }

  function setStatus(text, cls) {
    const el = $('conn-status');
    if (!el) return;
    el.textContent = text;
    el.className = 'pill' + (cls ? ` ${cls}` : '');
  }

  function switchView(view) {
    state.view = view;
    document.querySelectorAll('.tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.view === view);
    });
    document.querySelectorAll('.view').forEach((sec) => {
      sec.classList.toggle('active', sec.id === `view-${view}`);
    });
    if (view === 'summary') loadSummary();
    if (view === 'inventory') loadInventory();
    if (view === 'cart') loadCart();
    if (view === 'flyers') loadFlyers();
  }

  function renderSummary() {
    const root = $('summary-root');
    const d = state.summary;
    if (!d) { root.innerHTML = '<p class="empty">Sin datos.</p>'; return; }
    const exp = d.expiring || { count: 0, items: [] };
    const low = d.low_stock || { count: 0, items: [] };
    const week = d.week || {};
    const goal = d.goal;
    const parts = [];

    parts.push(`<div class="card">
      <div class="card-head"><span class="card-title">Gasto de la semana</span><span class="muted small">${esc(week.since || '')} → ${esc(week.until || '')}</span></div>
      <div class="big">${eur(week.total)}</div>
      <div class="muted small">${esc(week.count || 0)} gasto(s) · Δ ${week.delta == null ? '—' : eur(week.delta)}${week.delta_pct == null ? '' : ` (${num(week.delta_pct)} %)`}</div>
    </div>`);

    if (goal) {
      const fc = goal.forecast || {};
      const status = goal.status || '';
      const pct = goal.pct == null ? 0 : goal.pct;
      const barCls = (String(status) === 'exceeded' || Number(pct) > 100) ? 'badge critical' : 'badge';
      parts.push(`<div class="card">
        <div class="card-head"><span class="card-title">Objetivo · ${esc(goal.name || '')}</span><span class="${barCls}">${esc(status || '')}</span></div>
        <div class="big">${eur(goal.spent)} <span class="muted small">/ ${eur(goal.target_amount)}</span></div>
        <div class="muted small">${num(pct)} % · queda ${eur(goal.left_to_spend)} · ${esc(goal.days_left || 0)} días</div>
        ${fc.projected_month_total != null ? `<div class="muted small">Proyección: ~${eur(fc.projected_month_total)} (${esc(fc.forecast_status || '')})</div>` : ''}
      </div>`);
    } else {
      parts.push('<div class="card"><div class="card-title">Objetivo</div><p class="empty">Sin objetivo mensual global definido.</p></div>');
    }

    const expRows = (exp.items || []).map((it) => {
      const sev = it.severity === 'critical' ? 'critical' : 'warning';
      const days = Number(it.days_left);
      const when = days < 0 ? `caducó hace ${-days} día(s)` : (days === 0 ? 'caduca hoy' : `caduca en ${days} día(s)`);
      return `<div class="row"><div class="row-main"><div class="row-product">${esc(it.product)}</div>
        <div class="row-meta">${num(it.quantity)} ${esc(it.unit)} · ${esc(when)} · ${dayEs(it.expires_on)}</div></div>
        <span class="badge ${sev}">${esc(sev)}</span></div>`;
    }).join('');
    parts.push(`<div class="card"><div class="card-head"><span class="card-title">Caducan pronto</span><span class="badge ${exp.count ? 'warning' : ''}">${esc(exp.count)}</span></div>
      ${expRows || '<p class="empty">Nada caduca pronto.</p>'}</div>`);

    const lowRows = (low.items || []).slice(0, 8).map((it) => `<div class="row"><div class="row-main">
        <div class="row-product">${esc(it.product)}</div>
        <div class="row-meta">${num(it.quantity)} ${esc(it.unit)}</div></div>
        <span class="badge ${it.severity === 'critical' ? 'critical' : (it.severity === 'warning' ? 'warning' : '')}">${esc(it.severity || '')}</span></div>`).join('');
    parts.push(`<div class="card"><div class="card-head"><span class="card-title">Stock bajo</span><span class="badge ${low.count ? 'warning' : ''}">${esc(low.count)}</span></div>
      ${lowRows || '<p class="empty">Stock suficiente.</p>'}</div>`);

    root.innerHTML = parts.join('');
  }

  async function loadSummary() {
    try {
      setStatus('Conectado', 'ok');
      state.summary = await api('/api/summary');
      renderSummary();
    } catch (err) {
      setStatus('Error', 'error');
      $('summary-root').innerHTML = `<div class="card"><p class="empty">No se pudo cargar el resumen: ${esc(err.message)}</p></div>`;
    }
  }

  function renderInventory() {
    const root = $('inventory-root');
    const q = state.inventoryQuery.trim().toLowerCase();
    const rows = (state.inventory || []).filter((it) => !q || String(it.product || '').toLowerCase().includes(q));
    if (!rows.length) {
      root.innerHTML = `<div class="card"><p class="empty">${q ? 'Sin resultados para la búsqueda.' : 'Inventario vacío.'}</p></div>`;
      return;
    }
    const html = rows.map((it) => {
      const expired = it.expires_on && it.expires_on < new Date().toISOString().slice(0, 10);
      const thr = it.threshold == null ? '' : ` · umbral ${num(it.threshold)}`;
      const expTxt = it.expires_on ? ` · caduca ${dayEs(it.expires_on)}` : ' · sin caducidad';
      return `<div class="card">
        <div class="row-main">
          <div class="row-product">${esc(it.product)} ${expired ? '<span class="badge expired">caducado</span>' : ''}</div>
          <div class="row-meta">${num(it.quantity)} ${esc(it.unit)}${thr}${expTxt}</div>
        </div>
        <div class="actions"><button class="btn small" type="button" data-add-inventory="${esc(it.product)}" data-unit="${esc(it.unit || 'ud')}">Añadir 1 a la cesta</button></div>
      </div>`;
    }).join('');
    root.innerHTML = html;
  }

  async function loadInventory() {
    try {
      const data = await api('/api/inventory');
      state.inventory = data.items || [];
      renderInventory();
    } catch (err) {
      $('inventory-root').innerHTML = `<div class="card"><p class="empty">No se pudo cargar el inventario: ${esc(err.message)}</p></div>`;
    }
  }

  function renderCart() {
    const root = $('cart-root');
    const items = state.cart.items || [];
    const rows = items.map((it) => `<div class="row">
      <div class="row-main"><div class="row-product">${esc(it.product)}</div>
      <div class="row-meta">${num(it.quantity)} ${esc(it.unit)} · ${eur(it.price)} / ud · ${eur(it.line_total)}</div></div>
      <span class="badge">${it.store ? esc(it.store) : 'sin tienda'}</span>
    </div>`).join('');
    root.innerHTML = `<div class="card">
      <div class="card-head"><span class="card-title">Cesta (${esc(state.cart.count)} item(s))</span><span class="badge">${eur(state.cart.total)}</span></div>
      ${rows || '<p class="empty">La cesta está vacía.</p>'}
      <div class="actions">
        <button id="cart-clear-btn" class="btn small danger" type="button" ${items.length ? '' : 'disabled'}>Vaciar cesta</button>
        <button id="cart-refresh-btn" class="btn small" type="button">Actualizar</button>
      </div>
      <p id="cart-msg" class="muted small" aria-live="polite"></p>
    </div>`;
  }

  async function loadCart() {
    try {
      state.cart = await api('/api/cart');
      renderCart();
      // el plan se carga en segundo plano para el botón del agente
      api('/api/plan').then((p) => { state.plan = p; }).catch(() => {});
    } catch (err) {
      $('cart-root').innerHTML = `<div class="card"><p class="empty">No se pudo cargar la cesta: ${esc(err.message)}</p></div>`;
    }
  }

  async function addToCart(product, quantity, unit) {
    const body = JSON.stringify({ product, qty: Number(quantity), unit: unit || 'ud' });
    const data = await api('/api/cart/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body
    });
    state.cart = { items: data.items || [], count: data.count || 0, total: data.total || 0 };
    return data;
  }

  async function clearCart() {
    const data = await api('/api/cart/clear', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}'
    });
    state.cart = { items: data.items || [], count: data.count || 0, total: data.total || 0 };
    return data;
  }

  function cartToAgentText() {
    const items = state.cart.items || [];
    if (!items.length) return 'Mi cesta está vacía.';
    const lines = items.map((it) => `- ${it.product} ${num(it.quantity)} ${it.unit}${it.store ? ` (${it.store})` : ''}`);
    let text = `Lista de la compra (${items.length} items, ${eur(state.cart.total)}):\n${lines.join('\n')}`;
    const plan = state.plan;
    if (plan && plan.by_store && plan.by_store.length) {
      text += '\n\nPlan por tienda:';
      plan.by_store.forEach((g) => {
        text += `\n- ${g.store}: ${g.items.join(', ')} — ${eur(g.subtotal)}`;
      });
      text += `\nTotal estimado: ${eur(plan.total)}`;
    }
    text += '\n\n¿Me preparas la compra y me confirmas antes de aplicar nada?';
    return text;
  }

  function renderFlyers() {
    const root = $('flyers-root');
    const d = state.flyers || {};
    const deals = d.deals || d.items || [];
    const note = d.note || d.availability_note || 'promo de folleto — disponibilidad no verificada en tienda';
    if (!deals.length) {
      root.innerHTML = `<div class="card"><p class="empty">No hay promos activas de folletos.</p></div>`;
      return;
    }
    const rows = deals.map((p) => `<div class="row">
      <div class="row-main"><div class="row-product">${esc(p.product)}</div>
      <div class="row-meta">${esc(p.store || 'sin tienda')} · ${esc(p.flyer_title || 'folleto')}${p.unit ? ` · ${esc(p.unit)}` : ''}</div></div>
      <span class="badge flyer">${eur(p.promo_price)}</span>
    </div>`).join('');
    root.innerHTML = `<div class="card">
      <div class="card-head"><span class="card-title">Promos activas</span><span class="badge">${esc(d.count || deals.length)}</span></div>
      <div class="notice">${esc(note)}</div>
      ${rows}
    </div>`;
  }

  async function loadFlyers() {
    try {
      state.flyers = await api('/api/flyers');
      renderFlyers();
    } catch (err) {
      $('flyers-root').innerHTML = `<div class="card"><p class="empty">No se pudieron cargar los folletos: ${esc(err.message)}</p></div>`;
    }
  }

  // Eventos UI
  document.querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => switchView(btn.dataset.view));
  });

  $('inventory-search').addEventListener('input', (ev) => {
    state.inventoryQuery = ev.target.value || '';
    renderInventory();
  });

  $('inventory-root').addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-add-inventory]');
    if (!btn) return;
    btn.disabled = true;
    try {
      await addToCart(btn.dataset.addInventory, 1, btn.dataset.unit || 'ud');
      btn.textContent = 'Añadido ✓';
      setTimeout(() => { btn.textContent = 'Añadir 1 a la cesta'; btn.disabled = false; }, 900);
    } catch (err) {
      btn.disabled = false;
      alert(`No se pudo añadir: ${err.message}`);
    }
  });

  $('cart-root').addEventListener('click', async (ev) => {
    if (ev.target.id === 'cart-clear-btn') {
      if (!window.confirm('¿Vaciar la cesta?')) return;
      try {
        await clearCart();
        renderCart();
      } catch (err) {
        const msg = $('cart-msg');
        if (msg) msg.textContent = `No se pudo vaciar: ${err.message}`;
      }
    }
    if (ev.target.id === 'cart-refresh-btn') loadCart();
  });

  $('cart-add-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const product = $('cart-product').value.trim();
    const qty = Number($('cart-qty').value || 0);
    const unit = $('cart-unit').value || 'ud';
    const msg = $('cart-form-msg');
    if (!product || !(qty > 0)) {
      msg.textContent = 'Indica producto y cantidad > 0.';
      return;
    }
    try {
      await addToCart(product, qty, unit);
      $('cart-product').value = '';
      msg.textContent = 'Añadido a la cesta.';
      renderCart();
      setTimeout(() => { msg.textContent = ''; }, 1500);
    } catch (err) {
      msg.textContent = `Error: ${err.message}`;
    }
  });

  $('agent-text-btn').addEventListener('click', async () => {
    try {
      state.plan = await api('/api/plan');
    } catch (_) { /* el texto se genera igual con la cesta */ }
    $('agent-text').value = cartToAgentText();
    $('agent-msg').textContent = `${AGENT_ACTION_LABEL}: texto generado, cópialo y envíalo al agente por Telegram.`;
  });

  $('copy-agent-btn').addEventListener('click', async () => {
    const el = $('agent-text');
    if (!el.value) el.value = cartToAgentText();
    try {
      await navigator.clipboard.writeText(el.value);
      $('agent-msg').textContent = 'Copiado al portapapeles.';
    } catch (_) {
      el.select();
      $('agent-msg').textContent = 'Selecciona y copia el texto manualmente.';
    }
  });

  // PWA service worker
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    });
  }

  // Arranque (soporta ?view=cart|inventory|flyers|summary)
  const initialView = params.get('view');
  const allowedViews = ['summary', 'inventory', 'cart', 'flyers'];
  switchView(allowedViews.includes(initialView) ? initialView : 'summary');
})();
