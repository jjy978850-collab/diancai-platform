/* Customer-facing logic. Vanilla JS, no dependencies.

v5 additions:
- Business-hours check (loads /api/shop-status on startup; shows 打烊 banner
  and disables basket/checkout when closed).
- Dish categories: filter buttons in free mode; groups dishes by category.
- Free-mode text updated to say 食材 (ingredients) throughout.
*/
const state = {
  catalog: { dishes: [], cookings: [], condiments: [], recipes: [], combos: [], tables: [], coupons: [], categories: [] },
  basket: [],
  tableNo: '',
  coupon: null,
  mode: 'free',
  comboSelection: new Set(),
  modal: null,
  shopOpen: true,       // v5: false when closed
  activeCategoryId: null, // v5: null = all categories
};

/* ---- v5: business hours ------------------------------------------------ */
async function checkShopStatus() {
  try {
    const s = await api('/api/shop-status');
    state.shopOpen = s.accepting !== false;
    const banner = document.getElementById('shop-closed-banner');
    if (!state.shopOpen) {
      banner.textContent = s.closed_message || '本店当前暂停营业';
      banner.classList.remove('hidden');
    } else {
      banner.classList.add('hidden');
    }
    // Disable checkout / basket buttons when closed
    _syncShopState();
  } catch (e) {
    state.shopOpen = true; // fail open
  }
}

function _syncShopState() {
  const closed = !state.shopOpen;
  // Cart bar checkout button
  const btn = document.getElementById('cart-checkout-btn');
  if (btn) btn.disabled = closed || state.basket.length === 0;
  // All "选入组合" and "选调料并加入" buttons in the menus
  if (closed) {
    document.querySelectorAll('.add-to-basket-btn').forEach(b => { b.disabled = true; });
  }
}

/* ---- allergens / special price helpers -------------------------------- */
function freeAllergens() {
  return selectedDishes().reduce((acc, d) => acc.concat(d.allergens || []), [])
    .filter((v, i, a) => a.indexOf(v) === i);
}
function allergenTagsHtml(tags, extraClass) {
  if (!tags || !tags.length) return '';
  return '<div class="allergen-tags"' + (extraClass ? ' style="' + extraClass + '"' : '') + '>' +
    tags.map(a => '<span class="allergen-tag">含' + esc(a) + '</span>').join('') + '</div>';
}
function specialPriceHtml(regular, special, hasSpecial) {
  return hasSpecial
    ? '<span class="price-strike">' + money(regular) + '</span> <span class="price-special">' + money(special) + '</span>'
    : money(regular);
}

/* ---- table detection --------------------------------------------------- */
function detectTable() {
  const q = new URLSearchParams(location.search);
  state.tableNo = (q.get('table') || '').trim();
  if (!state.tableNo) return;
  const known = (state.catalog.tables || []).some(t => t.no === state.tableNo);
  const banner = document.getElementById('table-banner');
  banner.textContent = known
    ? ('您正在为 ' + state.tableNo + ' 号桌点餐，同一桌可多次加单')
    : ('检测到桌号 ' + state.tableNo + '（后台尚未登记该桌号，仍可点餐）');
  banner.classList.remove('hidden');
  const f = document.getElementById('f-table');
  if (f) { f.value = state.tableNo; f.readOnly = true; }
}

/* ---- coupon helpers ---------------------------------------------------- */
function renderCouponSection() {
  const wrap = document.getElementById('coupon-section');
  if (!wrap) return;
  const hasBasket = state.basket.length > 0;
  wrap.classList.toggle('hidden', !hasBasket);
  if (!hasBasket) return;
  const avail = document.getElementById('coupon-available');
  const codes = state.catalog.coupons || [];
  if (avail) avail.innerHTML = codes.length
    ? '<div class="coupon-hint">可用券（点选填入）：</div>' + codes.map(c =>
        '<button class="pill coupon-pill" onclick="fillCoupon(\'' + esc(c.code) + '\')">' +
        esc(c.code) + '（' + esc(c.desc) + '）</button>').join(' ')
    : '';
}
function fillCoupon(code) {
  const inp = document.getElementById('f-coupon');
  inp.value = code;
  applyCoupon();
}
function applyCoupon() {
  const code = document.getElementById('f-coupon').value.trim().toUpperCase();
  const el = document.getElementById('coupon-result');
  const clearBtn = document.getElementById('coupon-clear-btn');
  if (!code) { el.innerHTML = '<span class="coupon-err">请输入券码</span>'; return; }
  const c = (state.catalog.coupons || []).find(x => x.code === code);
  if (!c) {
    el.innerHTML = '<span class="coupon-err">优惠券不存在、已使用或已过期</span>';
    state.coupon = null;
    clearBtn.classList.add('hidden');
    renderBasket();
    return;
  }
  const total = state.basket.reduce((s, b) => s + b.unit_price * b.qty, 0);
  const discount = c.type === 'fixed'
    ? Math.min(c.value, total)
    : Math.round(total * c.value) / 100;
  state.coupon = { code: c.code, type: c.type, value: c.value, desc: c.desc,
                   discount: Math.round(discount * 100) / 100 };
  el.innerHTML = '<span class="coupon-ok">已使用：' + esc(c.desc) +
    '，本单立减 ' + money(state.coupon.discount) + '</span>';
  clearBtn.classList.remove('hidden');
  renderBasket();
}
function clearCoupon() {
  state.coupon = null;
  document.getElementById('f-coupon').value = '';
  document.getElementById('coupon-result').innerHTML = '';
  document.getElementById('coupon-clear-btn').classList.add('hidden');
  renderBasket();
}
function basketDiscount() {
  if (!state.coupon) return 0;
  const total = state.basket.reduce((s, b) => s + b.unit_price * b.qty, 0);
  const d = state.coupon.type === 'fixed'
    ? Math.min(state.coupon.value, total)
    : Math.round(total * state.coupon.value) / 100;
  return Math.round(d * 100) / 100;
}

function esc(s) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => map[c]);
}
function money(n) { return '¥' + Number(n || 0).toFixed(2); }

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
    state.comboSelection.clear();
    renderCategoryFilter();
    renderMenu();
    renderRecipeMenu();
    renderComboMenu();
    renderComboBar();
  } catch (e) {
    document.getElementById('menu').innerHTML =
      '<div class="empty">菜单加载失败：' + esc(e.message) + '</div>';
  }
}

/* ---- mode switcher ---------------------------------------------------- */
function switchMode(mode) {
  state.mode = mode;
  document.getElementById('mode-free-btn').classList.toggle('active', mode === 'free');
  document.getElementById('mode-recipe-btn').classList.toggle('active', mode === 'recipe');
  document.getElementById('mode-combo-btn').classList.toggle('active', mode === 'combo');
  const hint = document.getElementById('mode-hint');
  document.getElementById('free-panel').classList.toggle('hidden', mode !== 'free');
  document.getElementById('recipe-panel').classList.toggle('hidden', mode !== 'recipe');
  document.getElementById('combo-panel').classList.toggle('hidden', mode !== 'combo');
  if (mode === 'free') {
    hint.textContent = '可勾选 1 个或多个食材组合成一道菜，自选做法和调料。';
  } else if (mode === 'recipe') {
    hint.textContent = '菜谱为固定搭配（含固定做法），只能再选调料。';
  } else {
    hint.textContent = '套餐为打包价（做法固定），可任意加选调料。';
  }
}

function dishImgHtml(d) {
  return d.image_path
    ? '<img class="dish-img" src="' + esc(d.image_path) + '" alt="' + esc(d.name) + '" loading="lazy">'
    : '<div class="dish-img-placeholder">暂无图片</div>';
}

/* ---- v5: category filter ----------------------------------------------- */
function renderCategoryFilter() {
  const bar = document.getElementById('category-filter-bar');
  const categories = state.catalog.categories || [];
  if (!bar) return;
  if (!categories.length) {
    bar.classList.add('hidden');
    return;
  }
  bar.classList.remove('hidden');
  bar.innerHTML = '<button class="cat-btn' + (state.activeCategoryId === null ? ' active' : '') +
    '" onclick="setCategoryFilter(null)">全部</button>' +
    categories.map(c =>
      '<button class="cat-btn' + (state.activeCategoryId === c.id ? ' active' : '') +
      '" onclick="setCategoryFilter(' + c.id + ')">' + esc(c.name) + '</button>'
    ).join('');
}

function setCategoryFilter(id) {
  state.activeCategoryId = id;
  renderCategoryFilter();
  renderMenu();
}

/* ---- free mode menu ---------------------------------------------------- */
function renderMenu() {
  const el = document.getElementById('menu');
  const all = state.catalog.dishes;
  if (!all.length) {
    el.innerHTML = '<div class="empty">暂无食材</div>';
    return;
  }

  // Filter by selected category
  const filtered = state.activeCategoryId === null
    ? all
    : all.filter(d => d.category_id === state.activeCategoryId);

  if (!filtered.length) {
    el.innerHTML = '<div class="empty">该分类暂无食材</div>';
    return;
  }

  // Group by category when showing "all"
  let groups;
  if (state.activeCategoryId !== null) {
    // Single category — no grouping headers
    groups = [{ label: null, dishes: filtered }];
  } else {
    const cats = state.catalog.categories || [];
    const catMap = {};
    cats.forEach(c => { catMap[c.id] = c.name; });
    const grouped = {};
    const order = [];
    filtered.forEach(d => {
      const key = d.category_id ? String(d.category_id) : '__none__';
      if (!grouped[key]) { grouped[key] = []; order.push(key); }
      grouped[key].push(d);
    });
    // De-duplicate order
    const seen = new Set();
    groups = order.filter(k => { if (seen.has(k)) return false; seen.add(k); return true; }).map(k => ({
      label: k === '__none__' ? null : (catMap[parseInt(k)] || null),
      dishes: grouped[k],
    }));
  }

  el.innerHTML = groups.map(g => {
    const header = g.label ? '<div class="category-header">' + esc(g.label) + '</div>' : '';
    const cards = g.dishes.map(d => {
      const soldOut = d.stock <= 0;
      const selected = state.comboSelection.has(d.id);
      const lowStock = !soldOut && d.stock <= 3;
      const disabled = soldOut || !state.shopOpen;
      return '<div class="dish ' + (soldOut ? 'soldout' : '') + (lowStock ? ' lowstock' : '') + (selected ? ' selected' : '') + '">' +
        dishImgHtml(d) +
        '<div class="dish-name">' + esc(d.name) + '</div>' +
        '<div class="dish-price">' + specialPriceHtml(d.price, d.special_price, d.has_special) + '</div>' +
        allergenTagsHtml(d.allergens) +
        '<div class="dish-stock">' + (soldOut ? '已售罄' : (lowStock ? '库存告急 · 仅剩 ' + d.stock + ' 份' : '库存 ' + d.stock)) + '</div>' +
        '<div class="dish-actions">' +
          '<button class="small add-to-basket-btn" ' + (disabled ? 'disabled' : '') +
          ' onclick="toggleDish(' + d.id + ')">' + (selected ? '已选' : '选入组合') + '</button>' +
        '</div>' +
        '</div>';
    }).join('');
    return header + '<div class="dish-list">' + cards + '</div>';
  }).join('');
}

function toggleDish(id) {
  if (!state.shopOpen) return;
  const d = state.catalog.dishes.find(x => x.id === id);
  if (!d || d.stock <= 0) return;
  if (state.comboSelection.has(id)) state.comboSelection.delete(id);
  else state.comboSelection.add(id);
  renderMenu();
  renderComboBar();
}

function clearComboSelection() {
  state.comboSelection.clear();
  renderMenu();
  renderComboBar();
}

function selectedDishes() {
  return state.catalog.dishes.filter(d => state.comboSelection.has(d.id));
}

function comboBasePrice() {
  return selectedDishes().reduce((s, d) => s + (d.has_special ? d.special_price : d.price), 0);
}
function comboRegularPrice() {
  return selectedDishes().reduce((s, d) => s + d.price, 0);
}

function renderComboBar() {
  const bar = document.getElementById('combo-bar');
  const sel = selectedDishes();
  if (!sel.length) { bar.classList.add('hidden'); return; }
  bar.classList.remove('hidden');
  document.getElementById('combo-summary').innerHTML =
    '已选 ' + sel.length + ' 个食材：' + sel.map(d => esc(d.name)).join('、') +
    '　小计 <b>' + money(comboBasePrice()) + '</b>';
}

/* ---- recipe mode menu -------------------------------------------------- */
function renderRecipeMenu() {
  const el = document.getElementById('recipe-menu');
  const recipes = (state.catalog.recipes || []).filter(r => r.is_active);
  if (!recipes.length) {
    el.innerHTML = '<div class="empty">暂无菜谱</div>';
    return;
  }
  el.innerHTML = recipes.map(r => {
    const soldOut = (r.max_qty || 0) <= 0;
    const disabled = soldOut || !state.shopOpen;
    const img = r.image_path
      ? '<img class="dish-img" src="' + esc(r.image_path) + '" alt="' + esc(r.name) + '" loading="lazy">'
      : '<div class="dish-img-placeholder">暂无图片</div>';
    const contains = (r.items || []).map(it => it.dish_name + '×' + it.qty).join('、');
    return '<div class="dish dish-row ' + (soldOut ? 'soldout' : '') + '">' +
      img +
      '<div class="dish-info">' +
      '<div class="dish-name"><span class="mode-badge recipe">菜谱</span>' + esc(r.name) + '</div>' +
      '<div class="dish-meta">含：' + esc(contains) + '；固定做法：' + esc(r.cooking_name || '无') + '</div>' +
      '<div class="dish-price">' + specialPriceHtml(r.price, r.special_price, r.has_special) + '</div>' +
      allergenTagsHtml(r.allergens) +
      '<div class="dish-stock">' + (soldOut ? '库存不足' : '可做 ' + r.max_qty + ' 份') + '</div>' +
      '<div class="dish-actions">' +
        '<button class="small add-to-basket-btn" ' + (disabled ? 'disabled' : '') +
        ' onclick="openRecipeModal(' + r.id + ')">选调料并加入</button>' +
      '</div>' +
      '</div>';
  }).join('');
}

/* ---- combo mode menu -------------------------------------------------- */
function renderComboMenu() {
  const el = document.getElementById('combo-menu');
  const combos = (state.catalog.combos || []).filter(c => c.is_active);
  if (!combos.length) {
    el.innerHTML = '<div class="empty">暂无套餐</div>';
    return;
  }
  el.innerHTML = combos.map(c => {
    const soldOut = (c.max_qty || 0) <= 0;
    const disabled = soldOut || !state.shopOpen;
    const img = c.image_path
      ? '<img class="dish-img" src="' + esc(c.image_path) + '" alt="' + esc(c.name) + '" loading="lazy">'
      : '<div class="dish-img-placeholder">暂无图片</div>';
    const contains = (c.items || []).map(it => it.dish_name + '×' + it.qty).join('、');
    return '<div class="dish dish-row ' + (soldOut ? 'soldout' : '') + '">' +
      img +
      '<div class="dish-info">' +
      '<div class="dish-name"><span class="mode-badge combo">套餐</span>' + esc(c.name) + '</div>' +
      '<div class="dish-meta">含：' + esc(contains) + '；固定做法：' + esc(c.cooking_name || '无') + '</div>' +
      '<div class="dish-price">' + specialPriceHtml(c.price, c.special_price, c.has_special) + '</div>' +
      allergenTagsHtml(c.allergens) +
      '<div class="dish-stock">' + (soldOut ? '库存不足' : '可做 ' + c.max_qty + ' 份') + '</div>' +
      '<div class="dish-actions">' +
        '<button class="small add-to-basket-btn" ' + (disabled ? 'disabled' : '') +
        ' onclick="openComboModal(' + c.id + ')">选调料并加入</button>' +
      '</div>' +
      '</div>';
  }).join('');
}

/* ---- customization modal ----------------------------------------------- */
function openFreeComboModal() {
  if (!state.shopOpen) { toast('本店当前暂停营业'); return; }
  if (!selectedDishes().length) return;
  state.modal = { type: 'free', cookingId: null, condIds: [], qty: 1 };
  document.getElementById('modal-title').textContent = '自由组合（食材）';
  document.getElementById('modal-sub').innerHTML =
    '<div class="fixed-box">已选食材：' + selectedDishes().map(d => esc(d.name)).join(' + ') +
    '　小计 ' + money(comboBasePrice()) + '</div>' + allergenTagsHtml(freeAllergens(), 'margin-top:6px');
  const group = document.getElementById('modal-cooking-group');
  group.classList.remove('hidden');
  document.getElementById('modal-cooking-title').textContent = '做法（单选，可不加）';
  renderChips();
  document.getElementById('modal-qty').value = '1';
  document.getElementById('modal').classList.add('show');
}

function openRecipeModal(recipeId) {
  if (!state.shopOpen) { toast('本店当前暂停营业'); return; }
  const r = (state.catalog.recipes || []).find(x => x.id === recipeId);
  if (!r || (r.max_qty || 0) <= 0) return;
  state.modal = { type: 'recipe', recipeId: recipeId, condIds: [], qty: 1 };
  document.getElementById('modal-title').textContent = r.name;
  document.getElementById('modal-sub').innerHTML =
    '<div class="fixed-box">固定做法：' + esc(r.cooking_name || '无') + '　' +
    (r.has_special ? '<span class="price-strike">' + money(r.price) + '</span> ' : '') +
    money(r.has_special ? r.special_price : r.price) + '（调料另计）</div>' +
    '<div class="order-item-sub" style="margin-top:6px">含：' +
    esc((r.items || []).map(it => it.dish_name + '×' + it.qty).join('、')) + '</div>' +
    allergenTagsHtml(r.allergens, 'margin-top:6px');
  document.getElementById('modal-cooking-group').classList.add('hidden');
  renderChips();
  document.getElementById('modal-qty').value = '1';
  document.getElementById('modal').classList.add('show');
}

function openComboModal(comboId) {
  if (!state.shopOpen) { toast('本店当前暂停营业'); return; }
  const c = (state.catalog.combos || []).find(x => x.id === comboId);
  if (!c || (c.max_qty || 0) <= 0) return;
  state.modal = { type: 'combo', comboId: comboId, condIds: [], qty: 1 };
  document.getElementById('modal-title').textContent = c.name;
  document.getElementById('modal-sub').innerHTML =
    '<div class="fixed-box">固定做法：' + esc(c.cooking_name || '无') + '　' +
    (c.has_special ? '<span class="price-strike">' + money(c.price) + '</span> ' : '') +
    money(c.has_special ? c.special_price : c.price) + '（调料另计）</div>' +
    '<div class="order-item-sub" style="margin-top:6px">含：' +
    esc((c.items || []).map(it => it.dish_name + '×' + it.qty).join('、')) + '</div>' +
    allergenTagsHtml(c.allergens, 'margin-top:6px');
  document.getElementById('modal-cooking-group').classList.add('hidden');
  renderChips();
  document.getElementById('modal-qty').value = '1';
  document.getElementById('modal').classList.add('show');
}

function closeModal() {
  document.getElementById('modal').classList.remove('show');
  state.modal = null;
}

function renderChips() {
  const m = state.modal;
  if (!m) return;
  const cookingHtml = state.catalog.cookings.map(x =>
    '<div class="chip ' + (m.cookingId === x.id ? 'active' : '') +
    '" onclick="toggleCooking(' + x.id + ')">' + esc(x.name) +
    ' +' + money(x.extra_price) + '</div>').join('');
  document.getElementById('cooking-chips').innerHTML =
    '<div class="chip ' + (m.cookingId === null ? 'active' : '') +
    '" onclick="toggleCooking(null)">不加做法</div>' + cookingHtml;
  document.getElementById('condiment-chips').innerHTML =
    state.catalog.condiments.map(x =>
    '<div class="chip ' + (m.condIds.includes(x.id) ? 'active' : '') +
    '" onclick="toggleCondiment(' + x.id + ')">' + esc(x.name) +
    ' +' + money(x.extra_price) + '</div>').join('');
  renderModalPrice();
}

function renderModalPrice() {
  const m = state.modal;
  if (!m) return;
  let base, regularBase, label;
  if (m.type === 'recipe') {
    const r = state.catalog.recipes.find(x => x.id === m.recipeId);
    base = r ? (r.has_special ? r.special_price : r.price) : 0;
    regularBase = r ? r.price : 0;
    label = '菜谱价';
  } else if (m.type === 'combo') {
    const c = state.catalog.combos.find(x => x.id === m.comboId);
    base = c ? (c.has_special ? c.special_price : c.price) : 0;
    regularBase = c ? c.price : 0;
    label = '套餐价';
  } else {
    base = comboBasePrice();
    regularBase = comboRegularPrice();
    label = '食材小计';
  }
  let extra = 0;
  const ck = state.catalog.cookings.find(c => c.id === m.cookingId);
  if (m.type === 'free' && ck) extra += ck.extra_price;
  m.condIds.forEach(id => {
    const c = state.catalog.condiments.find(x => x.id === id);
    if (c) extra += c.extra_price;
  });
  const strikeLine = (regularBase + extra) !== (base + extra)
    ? '<div class="order-item-sub">原价 ' + money(regularBase + extra) + '</div>'
    : '';
  document.getElementById('modal-price').innerHTML =
    strikeLine +
    label + ' ' + money(base) + (extra ? ' + 加价 ' + money(extra) : '') +
    ' ＝ 每份 <b>' + money(base + extra) + '</b>';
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
  renderModalPrice();
}

function lineUnitPrice(m) {
  let base;
  if (m.type === 'recipe') {
    const r = state.catalog.recipes.find(x => x.id === m.recipeId);
    base = r ? (r.has_special ? r.special_price : r.price) : 0;
  } else if (m.type === 'combo') {
    const c = state.catalog.combos.find(x => x.id === m.comboId);
    base = c ? (c.has_special ? c.special_price : c.price) : 0;
  } else {
    base = comboBasePrice();
    const ck = state.catalog.cookings.find(c => c.id === m.cookingId);
    if (ck) base += ck.extra_price;
  }
  let extra = 0;
  m.condIds.forEach(id => {
    const c = state.catalog.condiments.find(x => x.id === id);
    if (c) extra += c.extra_price;
  });
  return Math.round((base + extra) * 100) / 100;
}

function lineRegularUnitPrice(m) {
  let base;
  if (m.type === 'recipe') {
    const r = state.catalog.recipes.find(x => x.id === m.recipeId);
    base = r ? r.price : 0;
  } else if (m.type === 'combo') {
    const c = state.catalog.combos.find(x => x.id === m.comboId);
    base = c ? c.price : 0;
  } else {
    base = comboRegularPrice();
    const ck = state.catalog.cookings.find(c => c.id === m.cookingId);
    if (ck) base += ck.extra_price;
  }
  let extra = 0;
  m.condIds.forEach(id => {
    const c = state.catalog.condiments.find(x => x.id === id);
    if (c) extra += c.extra_price;
  });
  return Math.round((base + extra) * 100) / 100;
}

function basketDemandFor(dishId) {
  let need = 0;
  state.basket.forEach(b => {
    if (b.mode === 'free') {
      if ((b.dish_ids || []).includes(dishId)) need += b.qty;
    } else if (b.mode === 'recipe') {
      const r = (state.catalog.recipes || []).find(x => x.id === b.recipe_id);
      const c = (r && r.items || []).find(it => it.dish_id === dishId);
      if (c) need += c.qty * b.qty;
    } else if (b.mode === 'combo') {
      const cb = (state.catalog.combos || []).find(x => x.id === b.combo_id);
      const c = (cb && cb.items || []).find(it => it.dish_id === dishId);
      if (c) need += c.qty * b.qty;
    }
  });
  return need;
}

function checkStockBeforeAdd(m, qty, excludeKey) {
  if (m.type === 'recipe') {
    const r = state.catalog.recipes.find(x => x.id === m.recipeId);
    if (!r) return false;
    for (const c of r.items) {
      const dish = state.catalog.dishes.find(d => d.id === c.dish_id);
      if (!dish) continue;
      const need = basketDemandFor(c.dish_id) + c.qty * qty;
      if (need > dish.stock) {
        toast('库存不足：' + dish.name + ' 仅剩 ' + dish.stock + ' 份');
        return false;
      }
    }
    return true;
  }
  if (m.type === 'combo') {
    const c = state.catalog.combos.find(x => x.id === m.comboId);
    if (!c) return false;
    for (const ci of c.items) {
      const dish = state.catalog.dishes.find(d => d.id === ci.dish_id);
      if (!dish) continue;
      const need = basketDemandFor(ci.dish_id) + ci.qty * qty;
      if (need > dish.stock) {
        toast('库存不足：' + dish.name + ' 仅剩 ' + dish.stock + ' 份');
        return false;
      }
    }
    return true;
  }
  for (const d of selectedDishes()) {
    const needFromBasket = basketDemandFor(d.id);
    if (needFromBasket + qty > d.stock) {
      toast('库存不足：' + d.name + ' 仅剩 ' + d.stock + ' 份');
      return false;
    }
  }
  return true;
}

function lineKey(m, condIds) {
  const c = condIds.slice().sort((a, b) => a - b).join(',');
  if (m.type === 'recipe') return 'R|' + m.recipe_id + '|' + c;
  if (m.type === 'combo') return 'C|' + m.comboId + '|' + c;
  const ids = selectedDishes().map(d => d.id).sort((a, b) => a - b).join(',');
  return 'F|' + ids + '|' + (m.cookingId || 0) + '|' + c;
}

function confirmAdd() {
  const m = state.modal;
  if (!m) return;
  if (!state.shopOpen) { toast('本店当前暂停营业'); return; }
  const condIds = m.condIds.slice().sort((a, b) => a - b);
  if (!checkStockBeforeAdd(m, m.qty, null)) return;
  const key = lineKey(m, condIds);
  const existing = state.basket.find(b => b.key === key);
  if (existing) {
    existing.qty += m.qty;
  } else {
    const base = m.type === 'recipe'
      ? (state.catalog.recipes.find(r => r.id === m.recipeId) || {}).name
      : m.type === 'combo'
        ? (state.catalog.combos.find(c => c.id === m.comboId) || {}).name
        : selectedDishes().map(d => d.name).join(' + ');
    const lineAllergens = m.type === 'recipe'
      ? ((state.catalog.recipes.find(r => r.id === m.recipeId) || {}).allergens || [])
      : m.type === 'combo'
        ? ((state.catalog.combos.find(c => c.id === m.comboId) || {}).allergens || [])
        : freeAllergens();
    const regUnit = Math.round(lineRegularUnitPrice(m) * 100) / 100;
    state.basket.push({
      mode: m.type,
      title: base,
      allergens: lineAllergens,
      unit_price_regular: regUnit !== lineUnitPrice(m) ? regUnit : undefined,
      recipe_id: m.type === 'recipe' ? m.recipeId : undefined,
      combo_id: m.type === 'combo' ? m.comboId : undefined,
      dish_ids: m.type === 'free' ? selectedDishes().map(d => d.id) : undefined,
      cooking_id: m.type === 'free' ? (m.cookingId || null) : undefined,
      condiment_ids: condIds,
      condiment_names: condIds.map(id => {
        const c = state.catalog.condiments.find(x => x.id === id);
        return c ? c.name : '';
      }).filter(Boolean),
      qty: m.qty,
      key: key,
      unit_price: lineUnitPrice(m),
    });
  }
  if (m.type === 'free') clearComboSelection();
  renderBasket();
  closeModal();
  toast('已加入购物篮');
}

/* ---- basket ----------------------------------------------------------- */
function renderBasket() {
  renderCouponSection();
  const el = document.getElementById('basket');
  const countEl = document.getElementById('basket-count');
  countEl.textContent = String(state.basket.reduce((s, b) => s + b.qty, 0));
  syncCartBar();
  if (!state.basket.length) {
    el.innerHTML = '<div class="empty">还没选菜</div>';
    return;
  }
  el.innerHTML = state.basket.map(b => {
    let badge;
    if (b.mode === 'recipe') {
      badge = '<span class="mode-badge recipe">菜谱</span>';
    } else if (b.mode === 'combo') {
      badge = '<span class="mode-badge combo">套餐</span>';
    } else {
      badge = '<span class="mode-badge free">自由组合</span>';
    }
    const desc = (b.condiment_names && b.condiment_names.length ? '调料：' + b.condiment_names.join('、') : '无调料');
    return '<div class="basket-item">' +
      '<div class="info"><div>' + badge + esc(b.title) + '</div>' +
        '<div class="desc">' + esc(desc) +
        (b.allergens && b.allergens.length
          ? ' <span class="allergen-tags">' + b.allergens.map(a => '<span class="allergen-tag">含' + esc(a) + '</span>').join('') + '</span>'
          : '') +
        ' · ' + (b.unit_price_regular
          ? '<span class="price-strike">' + money(b.unit_price_regular) + '</span> '
          : '') + money(b.unit_price) + '/份</div></div>' +
      '<div class="qty">' +
        '<button class="ghost small" onclick="changeQty(\'' + b.key + '\',-1)">−</button>' +
        '<input value="' + b.qty + '" readonly>' +
        '<button class="ghost small" onclick="changeQty(\'' + b.key + '\',1)">+</button>' +
      '</div>' +
      '<div class="unit">' + money(b.unit_price * b.qty) + '</div>' +
      '<button class="ghost small" onclick="removeItem(\'' + b.key + '\')">删</button>' +
      '</div>';
  }).join('');
}

function syncCartBar() {
  const total = state.basket.reduce((s, b) => s + b.unit_price * b.qty, 0);
  const discount = basketDiscount();
  const payable = Math.max(0, total - discount);
  const count = state.basket.reduce((s, b) => s + b.qty, 0);
  const badge = document.getElementById('cart-count-badge');
  const btn = document.getElementById('cart-checkout-btn');
  const label = document.getElementById('cart-btn-label');
  document.getElementById('cart-total').innerHTML =
    (discount ? '<span class="price-strike">' + money(total) + '</span> ' : '') + money(payable);
  if (count > 0 && state.shopOpen) {
    badge.textContent = String(count);
    badge.classList.remove('hidden');
    btn.disabled = false;
    label.textContent = '去结算 ' + money(payable);
  } else {
    badge.classList.toggle('hidden', count === 0);
    if (count > 0) badge.textContent = String(count);
    btn.disabled = true;
    label.textContent = state.shopOpen ? '去结算' : '暂停营业';
  }
}

function showCheckout() {
  if (!state.shopOpen) { toast('本店当前暂停营业，无法下单'); return; }
  if (!state.basket.length) { toast('购物篮还是空的'); return; }
  const ckTotal = state.basket.reduce((s, b) => s + b.unit_price * b.qty, 0);
  const ckDiscount = basketDiscount();
  document.getElementById('checkout-totals').innerHTML =
    '<div class="order-line">小计：' + money(ckTotal) + '</div>' +
    (ckDiscount ? '<div class="order-line">优惠券立减：<b class="price-special">' + money(ckDiscount) + '</b></div>' : '') +
    '<div class="order-line">应付：<b class="price-special">' + money(Math.max(0, ckTotal - ckDiscount)) + '</b></div>';
  document.getElementById('checkout-section').classList.remove('hidden');
  document.getElementById('checkout-section').scrollIntoView({ behavior: 'smooth' });
}

function changeQty(key, delta) {
  const b = state.basket.find(x => x.key === key);
  if (!b) return;
  const next = b.qty + delta;
  if (next < 1) { removeItem(key); return; }
  if (b.mode === 'free') {
    for (const did of b.dish_ids || []) {
      const dish = state.catalog.dishes.find(d => d.id === did);
      if (!dish) continue;
      const others = basketDemandFor(did) - b.qty;
      if (others + next > dish.stock) {
        toast('库存不足：' + dish.name + ' 仅剩 ' + dish.stock + ' 份');
        return;
      }
    }
  } else {
    const list = b.mode === 'combo' ? state.catalog.combos : state.catalog.recipes;
    const idField = b.mode === 'combo' ? 'combo_id' : 'recipe_id';
    const r = (list || []).find(x => x.id === b[idField]);
    for (const c of (r && r.items) || []) {
      const dish = state.catalog.dishes.find(d => d.id === c.dish_id);
      if (!dish) continue;
      const others = basketDemandFor(c.dish_id) - c.qty * b.qty;
      if (others + c.qty * next > dish.stock) {
        toast('库存不足：' + dish.name + ' 仅剩 ' + dish.stock + ' 份');
        return;
      }
    }
  }
  b.qty = next;
  renderBasket();
}
function removeItem(key) {
  state.basket = state.basket.filter(x => x.key !== key);
  renderBasket();
}

function hideCheckout() { document.getElementById('checkout-section').classList.add('hidden'); }

async function submitOrder() {
  if (!state.shopOpen) { toast('本店当前暂停营业，无法下单'); return; }
  const name = document.getElementById('f-name').value.trim();
  const phone = document.getElementById('f-phone').value.trim();
  if (!name) { toast('请填写姓名'); return; }
  if (!phone) { toast('请填写电话'); return; }
  const items = state.basket.map(b => {
    if (b.mode === 'recipe') {
      return { mode: 'recipe', recipe_id: b.recipe_id, condiment_ids: b.condiment_ids, qty: b.qty };
    }
    if (b.mode === 'combo') {
      return { mode: 'combo', combo_id: b.combo_id, condiment_ids: b.condiment_ids, qty: b.qty };
    }
    return { mode: 'free', dish_ids: b.dish_ids, cooking_id: b.cooking_id || null,
             condiment_ids: b.condiment_ids, qty: b.qty };
  });
  const payload = {
    customer_name: name, customer_phone: phone,
    table_no: state.tableNo || document.getElementById('f-table').value.trim(),
    pickup_time: document.getElementById('f-time').value.trim(),
    note: document.getElementById('f-note').value.trim(),
    items: items,
  };
  if (state.coupon) payload.coupon_code = state.coupon.code;
  try {
    const res = await api('/api/order', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    document.getElementById('r-orderno').textContent = res.order_no;
    const rPaid = res.discount ? res.total - res.discount : res.total;
    document.getElementById('r-total').innerHTML =
      (res.discount ? '<span class="price-strike">' + money(res.total) + '</span> ' : '') +
      money(rPaid) +
      (res.discount ? ' <small>（优惠券立减 ' + money(res.discount) + '）</small>' : '');
    document.getElementById('checkout-section').classList.add('hidden');
    document.getElementById('result-section').classList.remove('hidden');
    document.getElementById('result-section').scrollIntoView({ behavior: 'smooth' });
    state.basket = [];
    renderBasket();
    clearCoupon();
    loadCatalog();
  } catch (e) {
    toast('下单失败：' + e.message);
  }
}
function resetAll() { location.reload(); }

/* ---- order detail rendering ------------------------------------------- */
function statusBadge(s) {
  return '<span class="status-badge ' + esc(s) + '">' + esc(s) + '</span>';
}
function renderOrderItems(items) {
  return (items || []).map(it => {
    let badge;
    if (it.mode === 'recipe') {
      badge = '<span class="mode-badge recipe">菜谱</span>';
    } else if (it.mode === 'combo') {
      badge = '<span class="mode-badge combo">套餐</span>';
    } else {
      badge = '<span class="mode-badge free">自由组合</span>';
    }
    const title = it.title || it.recipe_name || it.combo_name || it.dish_name || '食材';
    let dishesText = '';
    if (it.dishes && it.dishes.length) {
      dishesText = it.dishes.map(d => d.name + '×' + (d.qty || 1)).join('、');
    }
    const cookingText = it.cooking_name
      ? it.cooking_name
      : (it.mode === 'recipe' || it.mode === 'combo' ? '无固定做法' : '不加做法');
    const condNames = (it.condiments && it.condiments.length)
      ? it.condiments.map(c => c.name).join('、')
      : (it.condiment_names || []).join('、') || '无';
    return '<div class="order-item-block">' +
      '<div>' + badge + '<b>' + esc(title) + '</b> ×' + (it.qty || 1) +
      ' · ' + money(it.unit_price) + '/份 = <b>' + money((it.unit_price || 0) * (it.qty || 1)) + '</b></div>' +
      '<div class="order-item-sub">包含：' + esc(dishesText || '-') + '</div>' +
      '<div class="order-item-sub">做法：' + esc(cookingText) + ' ｜ 调料：' + esc(condNames) + '</div>' +
      '</div>';
  }).join('');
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
    box.innerHTML =
      '<div class="order-card">' +
      '<h3>订单 ' + esc(r.order_no) + ' ' + statusBadge(r.status) + '</h3>' +
      '<div class="order-line">姓名：' + esc(r.customer_name) + '　电话：' + esc(r.customer_phone) + '</div>' +
      '<div class="order-line">下单时间：' + esc(r.created_iso) +
      (r.table_no ? '　桌号：' + esc(r.table_no) : '') +
      (r.coupon_code ? '　券码：' + esc(r.coupon_code) : '') + '</div>' +
      renderOrderItems(r.items) +
      '<div class="order-line"><b>实付：' + money(r.total - (r.discount || 0)) +
      ((r.discount || 0) ? ' <span class="price-strike">' + money(r.total) + '</span>（优惠券立减 ' + money(r.discount) + '）' : '') + '</b></div>' +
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

/* ---- boot -------------------------------------------------------------- */
checkShopStatus().then(() => {
  loadCatalog().then(detectTable);
});
switchMode('free');
