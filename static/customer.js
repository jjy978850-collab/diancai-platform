/* Customer-facing logic. Vanilla JS, no dependencies. */
const state = {
  catalog: { dishes: [], cookings: [], condiments: [] },
  basket: [], // {dish_id, cooking_id, condiment_ids, qty, dish_name, unit_price, key}
  modal: { dishId: null, cookingId: null, condIds: [], qty: 1 },
};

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

async function loadCatalog() {
  try {
    state.catalog = await api('/api/catalog');
    renderMenu();
  } catch (e) {
    document.getElementById('menu').innerHTML =
      '<div class="empty">菜单加载失败：' + esc(e.message) + '</div>';
  }
}

function renderMenu() {
  const el = document.getElementById('menu');
  if (!state.catalog.dishes.length) {
    el.innerHTML = '<div class="empty">暂无菜品</div>';
    return;
  }
  el.innerHTML = state.catalog.dishes.map(d => {
    const soldOut = d.stock <= 0;
    return '<div class="dish ' + (soldOut ? 'soldout' : '') + '">' +
      '<div>' +
        '<div class="dish-name">' + esc(d.name) + '</div>' +
        '<div class="dish-price">' + money(d.price) + '</div>' +
        '<div class="dish-stock">' + (soldOut ? '售罄' : '库存 ' + d.stock) + '</div>' +
      '</div>' +
      '<button class="small" ' + (soldOut ? 'disabled' : '') +
        ' onclick="openCustom(' + d.id + ')">选做法/调料</button>' +
      '</div>';
  }).join('');
}

/* ---- customization modal --------------------------------------------- */
function openCustom(dishId) {
  const dish = state.catalog.dishes.find(d => d.id === dishId);
  if (!dish || dish.stock <= 0) return;
  state.modal = { dishId: dishId, cookingId: null, condIds: [], qty: 1 };
  document.getElementById('modal-title').textContent = dish.name;
  renderChips();
  document.getElementById('modal-qty').value = '1';
  document.getElementById('modal').classList.add('show');
}
function closeModal() { document.getElementById('modal').classList.remove('show'); }
function renderChips() {
  const c = state.catalog.cookings.map(x =>
    '<div class="chip ' + (state.modal.cookingId === x.id ? 'active' : '') +
      '" onclick="toggleCooking(' + x.id + ')">' + esc(x.name) +
      ' +' + money(x.extra_price) + '</div>').join('');
  document.getElementById('cooking-chips').innerHTML =
    '<div class="chip ' + (state.modal.cookingId === null ? 'active' : '') +
    '" onclick="toggleCooking(null)">不加做法</div>' + c;
  document.getElementById('condiment-chips').innerHTML = state.catalog.condiments.map(x =>
    '<div class="chip ' + (state.modal.condIds.includes(x.id) ? 'active' : '') +
      '" onclick="toggleCondiment(' + x.id + ')">' + esc(x.name) +
      ' +' + money(x.extra_price) + '</div>').join('');
}
function toggleCooking(id) { state.modal.cookingId = id; renderChips(); }
function toggleCondiment(id) {
  const i = state.modal.condIds.indexOf(id);
  if (i >= 0) state.modal.condIds.splice(i, 1);
  else state.modal.condIds.push(id);
  renderChips();
}
function modalQty(delta) {
  state.modal.qty = Math.max(1, Math.min(99, state.modal.qty + delta));
  document.getElementById('modal-qty').value = String(state.modal.qty);
}

function unitPrice(dishId, cookingId, condIds) {
  const dish = state.catalog.dishes.find(d => d.id === dishId);
  let price = dish ? dish.price : 0;
  const ck = state.catalog.cookings.find(c => c.id === cookingId);
  if (ck) price += ck.extra_price;
  condIds.forEach(id => {
    const c = state.catalog.condiments.find(x => x.id === id);
    if (c) price += c.extra_price;
  });
  return Math.round(price * 100) / 100;
}
function itemKey(it) {
  return [it.dish_id, it.cooking_id || 0, (it.condiment_ids || []).slice().sort((a, b) => a - b).join(',')].join('|');
}

function confirmAdd() {
  const m = state.modal;
  const dish = state.catalog.dishes.find(d => d.id === m.dishId);
  if (!dish) return;
  const condIds = m.condIds.slice().sort((a, b) => a - b);
  const item = {
    dish_id: m.dishId,
    cooking_id: m.cookingId,
    condiment_ids: condIds,
    qty: m.qty,
    dish_name: dish.name,
    unit_price: unitPrice(m.dishId, m.cookingId, condIds),
    key: '',
  };
  item.key = itemKey(item);
  const existing = state.basket.find(b => b.key === item.key);
  let need = item.qty;
  if (existing) need += existing.qty;
  if (need > dish.stock) {
    toast('库存不足：' + dish.name + ' 仅剩 ' + dish.stock + ' 份');
    return;
  }
  if (existing) existing.qty = need;
  else state.basket.push(item);
  renderBasket();
  closeModal();
  toast('已加入购物篮');
}

/* ---- basket ----------------------------------------------------------- */
function renderBasket() {
  const el = document.getElementById('basket');
  const countEl = document.getElementById('basket-count');
  const totalEl = document.getElementById('basket-total');
  const valueEl = document.getElementById('total-value');
  const checkoutBtn = document.getElementById('checkout-btn');
  const total = state.basket.reduce((s, b) => s + b.unit_price * b.qty, 0);

  countEl.textContent = String(state.basket.reduce((s, b) => s + b.qty, 0));
  if (!state.basket.length) {
    el.innerHTML = '<div class="empty">还没选菜</div>';
    totalEl.classList.add('hidden');
    checkoutBtn.classList.add('hidden');
    return;
  }
  el.innerHTML = state.basket.map(b => {
    const ck = state.catalog.cookings.find(c => c.id === b.cooking_id);
    const conds = b.condiment_ids.map(id => {
      const c = state.catalog.condiments.find(x => x.id === id);
      return c ? c.name : '';
    }).filter(Boolean);
    const desc = [ck ? ck.name : '', conds.join('、')].filter(Boolean).join(' / ') || '默认做法';
    return '<div class="basket-item">' +
      '<div class="info"><div>' + esc(b.dish_name) + '</div>' +
        '<div class="desc">' + esc(desc) + ' · ' + money(b.unit_price) + '/份</div></div>' +
      '<div class="qty">' +
        '<button class="ghost small" onclick="changeQty(\'' + b.key + '\',-1)">−</button>' +
        '<input value="' + b.qty + '" readonly>' +
        '<button class="ghost small" onclick="changeQty(\'' + b.key + '\',1)">+</button>' +
      '</div>' +
      '<div class="unit">' + money(b.unit_price * b.qty) + '</div>' +
      '<button class="ghost small" onclick="removeItem(\'' + b.key + '\')">删</button>' +
      '</div>';
  }).join('');
  valueEl.textContent = money(total);
  totalEl.classList.remove('hidden');
  checkoutBtn.classList.remove('hidden');
}
function changeQty(key, delta) {
  const b = state.basket.find(x => x.key === key);
  if (!b) return;
  const dish = state.catalog.dishes.find(d => d.id === b.dish_id);
  const next = b.qty + delta;
  if (next < 1) { removeItem(key); return; }
  const others = state.basket.filter(x => x.key !== key && x.dish_id === b.dish_id)
    .reduce((s, x) => s + x.qty, 0);
  if (dish && next + others > dish.stock) {
    toast('库存不足：' + dish.name + ' 仅剩 ' + dish.stock + ' 份');
    return;
  }
  b.qty = next;
  renderBasket();
}
function removeItem(key) {
  state.basket = state.basket.filter(x => x.key !== key);
  renderBasket();
}

/* ---- checkout --------------------------------------------------------- */
function showCheckout() {
  document.getElementById('checkout-section').classList.remove('hidden');
  document.getElementById('checkout-section').scrollIntoView({ behavior: 'smooth' });
}
function hideCheckout() { document.getElementById('checkout-section').classList.add('hidden'); }

async function submitOrder() {
  const name = document.getElementById('f-name').value.trim();
  const phone = document.getElementById('f-phone').value.trim();
  if (!name) { toast('请填写姓名'); return; }
  if (!phone) { toast('请填写电话'); return; }
  const payload = {
    customer_name: name,
    customer_phone: phone,
    table_no: document.getElementById('f-table').value.trim(),
    pickup_time: document.getElementById('f-time').value.trim(),
    note: document.getElementById('f-note').value.trim(),
    items: state.basket.map(b => ({
      dish_id: b.dish_id, cooking_id: b.cooking_id,
      condiment_ids: b.condiment_ids, qty: b.qty,
    })),
  };
  try {
    const res = await api('/api/order', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    document.getElementById('r-orderno').textContent = res.order_no;
    document.getElementById('r-total').textContent = money(res.total);
    document.getElementById('checkout-section').classList.add('hidden');
    document.getElementById('result-section').classList.remove('hidden');
    document.getElementById('result-section').scrollIntoView({ behavior: 'smooth' });
    state.basket = [];
    renderBasket();
    loadCatalog(); // refreshed stock
  } catch (e) {
    toast('下单失败：' + e.message);
  }
}
function resetAll() {
  location.reload();
}

/* ---- query / cancel --------------------------------------------------- */
function statusBadge(s) {
  return '<span class="status-badge ' + esc(s) + '">' + esc(s) + '</span>';
}
async function queryOrder() {
  const no = document.getElementById('q-orderno').value.trim();
  const phone = document.getElementById('q-phone').value.trim();
  const box = document.getElementById('q-result');
  if (!no || !phone) { box.innerHTML = '<div class="empty">请填写订单号和电话</div>'; return; }
  try {
    const r = await api('/api/order?order_no=' + encodeURIComponent(no) + '&phone=' + encodeURIComponent(phone));
    const elapsed = Date.now() / 1000 - r.created_at;
    const canCancel = r.status === '待付款' && elapsed <= 300;
    const lines = (r.items || []).map(it =>
      '<div class="order-line">' + esc(it.dish_name || '菜品') + ' ×' + it.qty +
      ' · ' + money(it.unit_price) + '/份</div>').join('');
    box.innerHTML =
      '<div class="order-card">' +
      '<h3>订单 ' + esc(r.order_no) + ' ' + statusBadge(r.status) + '</h3>' +
      '<div class="order-line">姓名：' + esc(r.customer_name) + '　电话：' + esc(r.customer_phone) + '</div>' +
      '<div class="order-line">下单时间：' + esc(r.created_iso) + '</div>' +
      lines +
      '<div class="order-line"><b>总价：' + money(r.total) + '</b></div>' +
      (canCancel ? '<div class="status-actions"><button class="ghost small" onclick="cancelOrder()">取消订单（退库存）</button></div>' : '') +
      '</div>';
  } catch (e) {
    box.innerHTML = '<div class="empty">查询失败：' + esc(e.message) + '</div>';
  }
}
async function cancelOrder() {
  const no = document.getElementById('q-orderno').value.trim();
  const phone = document.getElementById('q-phone').value.trim();
  try {
    await api('/api/order/cancel', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order_no: no, phone: phone }),
    });
    toast('订单已取消，库存已退回');
    queryOrder();
    loadCatalog();
  } catch (e) {
    toast('取消失败：' + e.message);
  }
}

loadCatalog();
