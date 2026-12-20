/* Admin-facing logic. Vanilla JS, no dependencies. */
const TABLE_LABELS = { dishes: '菜品', cookings: '做法', condiments: '调料' };
const TRANSITIONS = {
  '待付款': ['已付款', '已取消'],
  '已付款': ['制作中', '已取消'],
  '制作中': ['已完成'],
  '已完成': [],
  '已取消': [],
};

let catalogTable = 'dishes';
let editingId = null;
let lastMaxId = null;
let pollTimer = null;
let audioCtx = null;

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}
function money(n) { return '¥' + Number(n).toFixed(2); }

let toastTimer;
function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2500);
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  let data;
  try { data = await res.json(); } catch (e) { data = { error: '返回格式错误' }; }
  if (!res.ok) throw new Error(data.error || ('请求失败 ' + res.status));
  return data;
}
function adminFetch(path, opts = {}) {
  const pwd = sessionStorage.getItem('dc_pwd') || '';
  if ((opts.method || 'GET') === 'POST') {
    const body = opts.body || {};
    body.password = pwd;
    opts.body = JSON.stringify(body);
  } else {
    path += (path.includes('?') ? '&' : '?') + 'password=' + encodeURIComponent(pwd);
  }
  return api(path, opts);
}

/* ---- auth ------------------------------------------------------------- */
async function adminLogin() {
  const pwd = document.getElementById('admin-pwd').value;
  try {
    await api('/api/admin/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: pwd }),
    });
    sessionStorage.setItem('dc_pwd', pwd);
    enterApp();
  } catch (e) {
    toast('登录失败：' + e.message);
  }
}
function logout() {
  sessionStorage.removeItem('dc_pwd');
  clearInterval(pollTimer);
  pollTimer = null;
  document.getElementById('app').classList.add('hidden');
  document.getElementById('login-section').classList.remove('hidden');
}
function enterApp() {
  document.getElementById('login-section').classList.add('hidden');
  document.getElementById('app').classList.remove('hidden');
  document.getElementById('admin-sub').textContent = '已登录（密码保存在本浏览器会话）';
  switchTab('dishes');
  lastMaxId = null;
  refreshOrders(false).then(() => {
    if (!pollTimer) pollTimer = setInterval(() => refreshOrders(true), 4000);
  });
}

/* ---- tabs ------------------------------------------------------------- */
function switchTab(tab) {
  document.querySelectorAll('.admin-tabs button[data-tab]').forEach(b => {
    b.classList.toggle('active', b.getAttribute('data-tab') === tab);
  });
  document.getElementById('tab-catalog').classList.toggle('hidden', !['dishes', 'cookings', 'condiments'].includes(tab));
  document.getElementById('tab-orders').classList.toggle('hidden', tab !== 'orders');
  document.getElementById('tab-manual').classList.toggle('hidden', tab !== 'manual');
  if (['dishes', 'cookings', 'condiments'].includes(tab)) {
    catalogTable = tab;
    document.getElementById('catalog-title').textContent = TABLE_LABELS[tab] + '管理';
    resetCatalogForm();
    loadCatalogAdmin();
  } else if (tab === 'orders') {
    refreshOrders(false);
  } else if (tab === 'manual') {
    loadManualSelects();
  }
}

/* ---- catalog CRUD ----------------------------------------------------- */
function renderCatalogForm() {
  const isDish = catalogTable === 'dishes';
  const fields = isDish
    ? '<label class="field">名称<input id="cf-name"></label>' +
      '<label class="field">价格<input id="cf-price" type="number" step="0.01" min="0"></label>' +
      '<label class="field">库存<input id="cf-stock" type="number" min="0"></label>'
    : '<label class="field">名称<input id="cf-name"></label>' +
      '<label class="field">加价<input id="cf-extra" type="number" step="0.01" min="0"></label>';
  document.getElementById('catalog-form').innerHTML = fields;
}
function resetCatalogForm() {
  editingId = null;
  renderCatalogForm();
  document.getElementById('catalog-form-title').textContent = '新增 ' + TABLE_LABELS[catalogTable];
}
async function loadCatalogAdmin() {
  try {
    const data = await adminFetch('/api/admin/catalog');
    renderCatalogList(data[catalogTable]);
    if (catalogTable === 'dishes') fillManualDishSelect(data.dishes);
    if (catalogTable === 'cookings') fillManualCookingSelect(data.cookings);
    if (catalogTable === 'condiments') fillManualCondimentSelect(data.condiments);
  } catch (e) {
    document.getElementById('catalog-list').innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
  }
}
function renderCatalogList(rows) {
  const el = document.getElementById('catalog-list');
  if (!rows || !rows.length) { el.innerHTML = '<div class="empty">暂无数据</div>'; return; }
  el.innerHTML = rows.map(r => {
    const extra = catalogTable === 'dishes'
      ? money(r.price) + ' · 库存 ' + r.stock
      : '加价 ' + money(r.extra_price);
    return '<div class="row"><div class="grow"><b>' + esc(r.name) + '</b> <span class="pill">' + extra + '</span></div>' +
      '<div class="actions">' +
      '<button class="ghost small" onclick="editCatalogItem(' + r.id + ')">改</button>' +
      '<button class="ghost small" onclick="deleteCatalogItem(' + r.id + ')">删</button>' +
      '</div></div>';
  }).join('');
}
function editCatalogItem(id) {
  adminFetch('/api/admin/catalog').then(data => {
    const row = data[catalogTable].find(x => x.id === id);
    if (!row) return;
    renderCatalogForm();
    document.getElementById('cf-name').value = row.name;
    if (catalogTable === 'dishes') {
      document.getElementById('cf-price').value = row.price;
      document.getElementById('cf-stock').value = row.stock;
    } else {
      document.getElementById('cf-extra').value = row.extra_price;
    }
    editingId = id;
    document.getElementById('catalog-form-title').textContent = '修改 ' + row.name + '（保存即更新）';
  });
}
async function saveCatalogItem() {
  const name = document.getElementById('cf-name').value.trim();
  if (!name) { toast('请填写名称'); return; }
  const body = { table: catalogTable, name: name };
  if (catalogTable === 'dishes') {
    body.price = parseFloat(document.getElementById('cf-price').value);
    body.stock = parseInt(document.getElementById('cf-stock').value, 10);
    if (isNaN(body.price) || isNaN(body.stock)) { toast('价格和库存必须是数字'); return; }
  } else {
    body.extra_price = parseFloat(document.getElementById('cf-extra').value);
    if (isNaN(body.extra_price)) { toast('加价必须是数字'); return; }
  }
  if (editingId !== null) body.id = editingId;
  try {
    await adminFetch('/api/admin/save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body });
    toast('已保存');
    resetCatalogForm();
    loadCatalogAdmin();
  } catch (e) { toast('保存失败：' + e.message); }
}
async function deleteCatalogItem(id) {
  if (!confirm('确定删除这一项？')) return;
  try {
    await adminFetch('/api/admin/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { table: catalogTable, id: id },
    });
    toast('已删除');
    loadCatalogAdmin();
  } catch (e) { toast('删除失败：' + e.message); }
}

/* ---- orders ----------------------------------------------------------- */
function beep() {
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === 'suspended') audioCtx.resume();
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.connect(g); g.connect(audioCtx.destination);
    o.type = 'sine';
    o.frequency.setValueAtTime(880, audioCtx.currentTime);
    g.gain.setValueAtTime(0.25, audioCtx.currentTime);
    g.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.5);
    o.start();
    o.stop(audioCtx.currentTime + 0.5);
  } catch (e) { /* audio may be blocked before user gesture */ }
}
function statusBadge(s) { return '<span class="status-badge ' + esc(s) + '">' + esc(s) + '</span>'; }

async function refreshOrders(allowSound) {
  try {
    const data = await adminFetch('/api/admin/orders');
    const orders = data.orders || [];
    const prev = lastMaxId;
    const maxId = orders.reduce((m, o) => Math.max(m, o.id), 0);
    const newIds = prev === null ? [] : orders.filter(o => o.id > prev).map(o => o.id);
    if (allowSound && newIds.length) beep();
    lastMaxId = maxId;
    renderOrders(orders, newIds);
  } catch (e) {
    if (lastMaxId === null) {
      document.getElementById('orders-list').innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
    }
  }
}
function renderOrders(orders, newIds) {
  const el = document.getElementById('orders-list');
  if (!orders.length) { el.innerHTML = '<div class="empty">暂无订单</div>'; return; }
  el.innerHTML = orders.map(o => {
    const lines = (o.items || []).map(it =>
      '<div class="order-line">' + esc(it.dish_name || '菜品') + ' ×' + it.qty +
      ' · ' + money(it.unit_price) + '/份</div>').join('');
    const next = TRANSITIONS[o.status] || [];
    const actions = next.map(s =>
      '<button class="small ' + (s === '已取消' ? 'ghost' : '') +
      '" onclick="setStatus(\'' + esc(o.order_no) + '\',\'' + s + '\')">' + s + '</button>').join('');
    return '<div class="order-card ' + (newIds.includes(o.id) ? 'new-order' : '') + '">' +
      '<h3>' + esc(o.order_no) + ' ' + statusBadge(o.status) +
      ' <span class="pill">' + esc(o.source) + '</span></h3>' +
      '<div class="order-line">' + esc(o.customer_name || '-') + ' ' + esc(o.customer_phone || '') +
      (o.table_no ? ' · ' + esc(o.table_no) : '') + '</div>' +
      '<div class="order-line">' + esc(o.created_iso) + '</div>' +
      lines +
      '<div class="order-line"><b>总价：' + money(o.total) + '</b></div>' +
      (o.note ? '<div class="order-line">备注：' + esc(o.note) + '</div>' : '') +
      (actions ? '<div class="status-actions">' + actions + '</div>' : '') +
      '</div>';
  }).join('');
}
async function setStatus(orderNo, status) {
  try {
    await adminFetch('/api/admin/status', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { order_no: orderNo, status: status },
    });
    toast('状态已更新为 ' + status);
    refreshOrders(false);
    loadCatalogAdmin();
  } catch (e) { toast('操作失败：' + e.message); }
}

/* ---- manual order ----------------------------------------------------- */
function fillManualDishSelect(dishes) {
  document.getElementById('m-dish').innerHTML = (dishes || []).map(d =>
    '<option value="' + d.id + '">' + esc(d.name) + ' ' + money(d.price) + (d.stock <= 0 ? '（售罄）' : '') + '</option>').join('');
}
function fillManualCookingSelect(cookings) {
  document.getElementById('m-cooking').innerHTML =
    '<option value="">不选择</option>' + (cookings || []).map(c =>
      '<option value="' + c.id + '">' + esc(c.name) + ' +' + money(c.extra_price) + '</option>').join('');
}
function fillManualCondimentSelect(condiments) {
  document.getElementById('m-condiments').innerHTML = (condiments || []).map(c =>
    '<option value="' + c.id + '">' + esc(c.name) + ' +' + money(c.extra_price) + '</option>').join('');
}
async function loadManualSelects() {
  try {
    const data = await adminFetch('/api/admin/catalog');
    fillManualDishSelect(data.dishes);
    fillManualCookingSelect(data.cookings);
    fillManualCondimentSelect(data.condiments);
  } catch (e) { toast('加载选项失败：' + e.message); }
}
async function submitManual() {
  const dishSel = document.getElementById('m-dish');
  if (!dishSel.value) { toast('请选择菜品'); return; }
  const condSel = document.getElementById('m-condiments');
  const condIds = Array.from(condSel.selectedOptions).map(o => parseInt(o.value, 10));
  const qty = parseInt(document.getElementById('m-qty').value, 10) || 1;
  const cookingVal = document.getElementById('m-cooking').value;
  const paid = document.getElementById('m-paid').checked;
  const body = {
    customer_name: document.getElementById('m-name').value.trim() || '线下顾客',
    customer_phone: document.getElementById('m-phone').value.trim(),
    table_no: document.getElementById('m-table').value.trim(),
    note: document.getElementById('m-note').value.trim(),
    status: paid ? '已付款' : '待付款',
    items: [{
      dish_id: parseInt(dishSel.value, 10),
      cooking_id: cookingVal ? parseInt(cookingVal, 10) : null,
      condiment_ids: condIds,
      qty: qty,
    }],
  };
  try {
    const res = await adminFetch('/api/admin/add-order', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body,
    });
    toast('订单已添加：' + res.order_no + ' 合计 ' + money(res.total));
    document.getElementById('m-note').value = '';
    loadManualSelects();
    loadCatalogAdmin();
  } catch (e) { toast('添加失败：' + e.message); }
}

/* ---- boot ------------------------------------------------------------- */
if (sessionStorage.getItem('dc_pwd')) {
  enterApp();
}
