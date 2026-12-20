/* Admin-facing logic. Vanilla JS, no dependencies. */
const TABLE_LABELS = { dishes: '菜品', cookings: '做法', condiments: '调料' };
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
const ALLOWED_EXTS = ['.png', '.jpg', '.jpeg', '.webp'];
const TRANSITIONS = {
  '待付款': ['已付款', '已取消'],
  '已付款': ['待确认', '已取消'],
  '待确认': ['制作中', '已取消'],
  '制作中': ['已出餐', '已完成'],
  '已出餐': ['已完成'],
  '已完成': [],
  '已取消': [],
};

let catalogCache = { dishes: [], cookings: [], condiments: [], recipes: [], combos: [], tables: [], coupons: [] };
let cachedOrders = [];
let lastNewIds = [];
let catalogTable = 'dishes';
let editingId = null;
let editingDishImage = null; // path string or null
let editingRecipeId = null;
let editingRecipeImage = null; // path string or null
let editingComboId = null;
let editingComboImage = null; // path string or null
let lastMaxId = null;
let pollTimer = null;
let audioCtx = null;

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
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
function adminFetch(path, opts = {}) {
  const pwd = sessionStorage.getItem('dc_pwd') || '';
  const req = Object.assign({}, opts);
  if ((req.method || 'GET') === 'POST') {
    const body = Object.assign({}, req.body || {});
    body.password = pwd;
    req.body = JSON.stringify(body);
  } else {
    path += (path.includes('?') ? '&' : '?') + 'password=' + encodeURIComponent(pwd);
  }
  return api(path, req);
}

function renderThumb(path, alt) {
  if (path) {
    return '<img class="row-thumb" src="' + esc(path) + '" alt="' + esc(alt) + '">';
  }
  return '<div class="row-thumb-placeholder">无图</div>';
}

function renderUploadPreview(target, path) {
  const idMap = { recipe: 'rf-img-preview', combo: 'cf-combo-img-preview' };
  const el = document.getElementById(target === 'dish' ? 'cf-img-preview' : idMap[target]);
  if (!el) return;
  if (path) {
    el.outerHTML = '<img id="' + el.id + '" class="upload-preview" src="' + esc(path) + '" alt="预览">';
  } else {
    el.outerHTML = '<div id="' + el.id + '" class="upload-preview-placeholder">无图</div>';
  }
}

function clearFormImage(target) {
  if (target === 'recipe') {
    editingRecipeImage = null;
    const inp = document.getElementById('rf-img-file');
    if (inp) inp.value = '';
  } else if (target === 'combo') {
    editingComboImage = null;
    const inp = document.getElementById('cf-combo-img-file');
    if (inp) inp.value = '';
  } else {
    editingDishImage = null;
    const inp = document.getElementById('cf-img-file');
    if (inp) inp.value = '';
  }
  renderUploadPreview(target, null);
}

function uploadImageFromInput(input, target) {
  const file = input.files && input.files[0];
  if (!file) return;
  const dot = file.name.lastIndexOf('.');
  const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : '';
  if (!ALLOWED_EXTS.includes(ext)) {
    toast('仅支持 png / jpg / webp 图片格式');
    input.value = '';
    return;
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    toast('图片大小不能超过 5MB');
    input.value = '';
    return;
  }
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const res = await adminFetch('/api/admin/upload', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: {
          table: { dish: 'dishes', recipe: 'recipes', combo: 'combos' }[target] || 'dishes',
          filename: file.name,
          data: reader.result,
        },
      });
      if (target === 'recipe') editingRecipeImage = res.path;
      else if (target === 'combo') editingComboImage = res.path;
      else editingDishImage = res.path;
      renderUploadPreview(target, res.path);
      toast('图片上传成功，点击保存生效');
    } catch (e) {
      toast('上传失败：' + e.message);
      input.value = '';
    }
  };
  reader.onerror = () => toast('读取图片失败');
  reader.readAsDataURL(file);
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
  document.getElementById('tab-recipes').classList.toggle('hidden', tab !== 'recipes');
  document.getElementById('tab-combos').classList.toggle('hidden', tab !== 'combos');
  document.getElementById('tab-tables').classList.toggle('hidden', tab !== 'tables');
  document.getElementById('tab-coupons').classList.toggle('hidden', tab !== 'coupons');
  document.getElementById('tab-orders').classList.toggle('hidden', tab !== 'orders');
  document.getElementById('tab-manual').classList.toggle('hidden', tab !== 'manual');
  if (['dishes', 'cookings', 'condiments'].includes(tab)) {
    catalogTable = tab;
    document.getElementById('catalog-title').textContent = TABLE_LABELS[tab] + '管理';
    resetCatalogForm();
    loadCatalogAdmin();
  } else if (tab === 'recipes') {
    loadRecipesAdmin(true);
  } else if (tab === 'combos') {
    loadCombosAdmin(true);
  } else if (tab === 'tables') {
    loadTablesAdmin();
  } else if (tab === 'coupons') {
    loadCouponsAdmin();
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
      '<label class="field">库存<input id="cf-stock" type="number" min="0"></label>' +
      '<label class="field">特价（选填，0/留空 = 不启用）<input id="cf-special" type="number" step="0.01" min="0"></label>' +
      '<label class="field">过敏原/备注标签（逗号分隔，选填）<input id="cf-allergens" placeholder="如：花生,辣"></label>' +
      '<div class="field full"><div>参考图（可选，png/jpg/webp，≤5MB）</div>' +
        '<div class="upload-box">' +
          '<div id="cf-img-preview" class="upload-preview-placeholder">无图</div>' +
          '<div style="flex:1;min-width:180px">' +
            '<input id="cf-img-file" type="file" accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp" onchange="uploadImageFromInput(this, \'dish\')">' +
            '<button type="button" class="ghost small" onclick="clearFormImage(\'dish\')">清除图片</button>' +
          '</div>' +
        '</div>' +
      '</div>'
    : '<label class="field">名称<input id="cf-name"></label>' +
      '<label class="field">加价<input id="cf-extra" type="number" step="0.01" min="0"></label>';
  document.getElementById('catalog-form').innerHTML = fields;
}
function resetCatalogForm() {
  editingId = null;
  editingDishImage = null;
  renderCatalogForm();
  document.getElementById('catalog-form-title').textContent = '新增 ' + TABLE_LABELS[catalogTable];
}
async function loadCatalogAdmin() {
  try {
    const data = await adminFetch('/api/admin/catalog');
    catalogCache = data;
    renderCatalogList(data[catalogTable]);
    fillManualSelectsFromCache();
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
    const thumb = catalogTable === 'dishes' ? renderThumb(r.image_path, r.name) : '';
    return '<div class="row">' + thumb +
      '<div class="grow"><b>' + esc(r.name) + '</b> <span class="pill">' + extra + '</span></div>' +
      '<div class="actions">' +
      '<button class="ghost small" onclick="editCatalogItem(' + r.id + ')">改</button>' +
      '<button class="ghost small" onclick="deleteCatalogItem(' + r.id + ')">删</button>' +
      '</div></div>';
  }).join('');
}
function editCatalogItem(id) {
  adminFetch('/api/admin/catalog').then(data => {
    catalogCache = data;
    const row = data[catalogTable].find(x => x.id === id);
    if (!row) return;
    renderCatalogForm();
    document.getElementById('cf-name').value = row.name;
    if (catalogTable === 'dishes') {
      document.getElementById('cf-price').value = row.price;
      document.getElementById('cf-stock').value = row.stock;
      const spInp = document.getElementById('cf-special');
      if (spInp) spInp.value = row.special_price ? row.special_price : '';
      const alInp = document.getElementById('cf-allergens');
      if (alInp) alInp.value = (row.allergens || []).join(',');
      editingDishImage = row.image_path || null;
      renderUploadPreview('dish', editingDishImage);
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
    const spVal = document.getElementById('cf-special').value;
    if (spVal) body.special_price = parseFloat(spVal);
    const alVal = document.getElementById('cf-allergens').value.trim();
    if (alVal) body.allergens = alVal;
    body.image_path = editingDishImage || '';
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

/* ---- recipes CRUD ----------------------------------------------------- */
async function loadRecipesAdmin(resetForm) {
  try {
    const data = await adminFetch('/api/admin/catalog');
    catalogCache = data;
    fillRecipeCookingSelect();
    renderRecipesList(data.recipes || []);
    if (resetForm) resetRecipeForm();
  } catch (e) {
    document.getElementById('recipes-list').innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
  }
}

function fillRecipeCookingSelect(selectedId) {
  const sel = document.getElementById('rf-cooking');
  const current = selectedId !== undefined ? (selectedId || '') : sel.value;
  sel.innerHTML = '<option value="">无固定做法</option>' +
    (catalogCache.cookings || []).map(c =>
      '<option value="' + c.id + '">' + esc(c.name) + '（+' + money(c.extra_price) + '）</option>'
    ).join('');
  sel.value = current ? String(current) : '';
}

function dishOptionsHtml(selectedId) {
  return (catalogCache.dishes || []).map(d =>
    '<option value="' + d.id + '"' + (Number(selectedId) === d.id ? ' selected' : '') + '>' +
      esc(d.name) + '（' + money(d.price) + '，库存 ' + d.stock + '）' +
    '</option>'
  ).join('');
}

function addRecipeItemRow(dishId, qty) {
  if (!catalogCache.dishes || !catalogCache.dishes.length) {
    toast('请先添加菜品');
    return;
  }
  const container = document.getElementById('rf-items');
  const row = document.createElement('div');
  row.className = 'recipe-item-row';
  row.innerHTML =
    '<select class="ri-dish">' + dishOptionsHtml(dishId || catalogCache.dishes[0].id) + '</select>' +
    '<input class="ri-qty" type="number" min="1" value="' + (qty || 1) + '" placeholder="数量">' +
    '<button type="button" class="ghost small" onclick="this.parentElement.remove()">删</button>';
  container.appendChild(row);
}

function resetRecipeForm() {
  editingRecipeId = null;
  editingRecipeImage = null;
  document.getElementById('rf-name').value = '';
  document.getElementById('rf-price').value = '';
  document.getElementById('rf-active').checked = true;
  fillRecipeCookingSelect('');
  const itemsEl = document.getElementById('rf-items');
  itemsEl.innerHTML = '';
  if (catalogCache.dishes && catalogCache.dishes.length) {
    addRecipeItemRow(catalogCache.dishes[0].id, 1);
  }
  const fileEl = document.getElementById('rf-img-file');
  if (fileEl) fileEl.value = '';
  renderUploadPreview('recipe', null);
  document.getElementById('recipe-form-title').textContent = '新增菜谱';
}

function renderRecipesList(recipes) {
  const el = document.getElementById('recipes-list');
  if (!recipes || !recipes.length) {
    el.innerHTML = '<div class="empty">暂无菜谱</div>';
    return;
  }
  el.innerHTML = recipes.map(r => {
    const statusTag = r.is_active
      ? '<span class="mode-badge recipe">上架中</span>'
      : '<span class="mode-badge inactive">已下架</span>';
    const itemsText = (r.items || []).map(it => it.dish_name + '×' + it.qty).join('、') || '未配置菜品';
    const ckText = r.cooking_name ? r.cooking_name : '无固定做法';
    return '<div class="row">' +
      renderThumb(r.image_path, r.name) +
      '<div class="grow">' +
        '<div>' + statusTag + '<b>' + esc(r.name) + '</b> <span class="pill">' + money(r.price) + ' · 可做 ' + r.max_qty + ' 份</span></div>' +
        '<div class="order-item-sub">含：' + esc(itemsText) + ' ｜ 固定做法：' + esc(ckText) + '</div>' +
      '</div>' +
      '<div class="actions">' +
        '<button class="ghost small" onclick="toggleRecipeActive(' + r.id + ')">' + (r.is_active ? '下架' : '上架') + '</button>' +
        '<button class="ghost small" onclick="editRecipe(' + r.id + ')">改</button>' +
        '<button class="ghost small" onclick="deleteRecipe(' + r.id + ')">删</button>' +
      '</div>' +
      '</div>';
  }).join('');
}

async function editRecipe(id) {
  const data = await adminFetch('/api/admin/catalog');
  catalogCache = data;
  const r = (data.recipes || []).find(x => x.id === id);
  if (!r) return;
  editingRecipeId = r.id;
  editingRecipeImage = r.image_path || null;
  document.getElementById('rf-name').value = r.name;
  document.getElementById('rf-price').value = r.price;
  const rsp = document.getElementById('rf-special');
  if (rsp) rsp.value = r.special_price ? r.special_price : '';
  const ral = document.getElementById('rf-allergens');
  if (ral) ral.value = (r.allergens || []).join(',');
  document.getElementById('rf-active').checked = !!r.is_active;
  fillRecipeCookingSelect(r.cooking_id || '');
  const itemsEl = document.getElementById('rf-items');
  itemsEl.innerHTML = '';
  (r.items || []).forEach(it => addRecipeItemRow(it.dish_id, it.qty));
  if (!r.items || !r.items.length) addRecipeItemRow();
  renderUploadPreview('recipe', editingRecipeImage);
  document.getElementById('recipe-form-title').textContent = '修改菜谱：' + r.name;
}

async function saveRecipe() {
  const name = document.getElementById('rf-name').value.trim();
  const price = parseFloat(document.getElementById('rf-price').value);
  const cookingVal = document.getElementById('rf-cooking').value;
  const isActive = document.getElementById('rf-active').checked ? 1 : 0;
  if (!name) { toast('请填写菜谱名称'); return; }
  if (isNaN(price) || price < 0) { toast('菜谱定价必须是非负数字'); return; }

  const itemRows = Array.from(document.querySelectorAll('#rf-items .recipe-item-row'));
  const items = itemRows.map(row => ({
    dish_id: parseInt(row.querySelector('.ri-dish').value, 10),
    qty: parseInt(row.querySelector('.ri-qty').value, 10),
  })).filter(it => !isNaN(it.dish_id));
  if (!items.length) { toast('请至少添加一个包含的菜品'); return; }
  if (items.some(it => isNaN(it.qty) || it.qty < 1)) { toast('菜品数量必须大于 0'); return; }

  const rspVal = document.getElementById('rf-special').value;
  const ralVal = document.getElementById('rf-allergens').value.trim();
  const body = {
    name: name,
    price: price,
    cooking_id: cookingVal ? parseInt(cookingVal, 10) : null,
    is_active: isActive,
    image_path: editingRecipeImage || '',
    special_price: rspVal ? parseFloat(rspVal) : null,
    allergens: ralVal ? ralVal : null,
    items: items,
  };
  if (editingRecipeId !== null) body.id = editingRecipeId;

  try {
    await adminFetch('/api/admin/recipe/save', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body,
    });
    toast('菜谱已保存');
    await loadRecipesAdmin(true);
  } catch (e) {
    toast('保存失败：' + e.message);
  }
}

async function toggleRecipeActive(id) {
  const r = (catalogCache.recipes || []).find(x => x.id === id);
  if (!r) return;
  try {
    await adminFetch('/api/admin/recipe/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: {
        id: r.id,
        name: r.name,
        price: r.price,
        cooking_id: r.cooking_id || null,
        is_active: r.is_active ? 0 : 1,
        items: (r.items || []).map(it => ({ dish_id: it.dish_id, qty: it.qty })),
      },
    });
    toast(r.is_active ? '已下架' : '已上架');
    loadRecipesAdmin(false);
  } catch (e) {
    toast('操作失败：' + e.message);
  }
}

async function deleteRecipe(id) {
  if (!confirm('确定删除这个菜谱？')) return;
  try {
    await adminFetch('/api/admin/recipe/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: { id: id },
    });
    toast('已删除菜谱');
    loadRecipesAdmin(true);
  } catch (e) {
    toast('删除失败：' + e.message);
  }
}

/* ---- combos CRUD ------------------------------------------------------ */
async function loadCombosAdmin(resetForm) {
  try {
    const data = await adminFetch('/api/admin/catalog');
    catalogCache = data;
    fillComboCookingSelect();
    renderCombosList(data.combos || []);
    if (resetForm) resetComboForm();
  } catch (e) {
    document.getElementById('combos-list').innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
  }
}

function fillComboCookingSelect(selectedId) {
  const sel = document.getElementById('cf-combo-cooking');
  const current = selectedId !== undefined ? (selectedId || '') : sel.value;
  sel.innerHTML = '<option value="">无固定做法</option>' +
    (catalogCache.cookings || []).map(c =>
      '<option value="' + c.id + '">' + esc(c.name) + '</option>'
    ).join('');
  sel.value = current ? String(current) : '';
}

function addComboItemRow(dishId, qty) {
  if (!catalogCache.dishes || !catalogCache.dishes.length) {
    toast('请先添加菜品');
    return;
  }
  const container = document.getElementById('cf-combo-items');
  const row = document.createElement('div');
  row.className = 'recipe-item-row';
  row.innerHTML =
    '<select class="ci-dish">' + dishOptionsHtml(dishId || catalogCache.dishes[0].id) + '</select>' +
    '<input class="ci-qty" type="number" min="1" value="' + (qty || 1) + '" placeholder="数量">' +
    '<button type="button" class="ghost small" onclick="this.parentElement.remove()">删</button>';
  container.appendChild(row);
}

function resetComboForm() {
  editingComboId = null;
  editingComboImage = null;
  document.getElementById('cf-combo-name').value = '';
  document.getElementById('cf-combo-price').value = '';
  document.getElementById('cf-combo-active').checked = true;
  fillComboCookingSelect('');
  const itemsEl = document.getElementById('cf-combo-items');
  itemsEl.innerHTML = '';
  if (catalogCache.dishes && catalogCache.dishes.length) {
    addComboItemRow(catalogCache.dishes[0].id, 1);
  }
  const fileEl = document.getElementById('cf-combo-img-file');
  if (fileEl) fileEl.value = '';
  renderUploadPreview('combo', null);
  document.getElementById('combo-form-title').textContent = '新增套餐';
}

function renderCombosList(combos) {
  const el = document.getElementById('combos-list');
  if (!combos || !combos.length) {
    el.innerHTML = '<div class="empty">暂无套餐</div>';
    return;
  }
  el.innerHTML = combos.map(c => {
    const statusTag = c.is_active
      ? '<span class="mode-badge combo">上架中</span>'
      : '<span class="mode-badge inactive">已下架</span>';
    const itemsText = (c.items || []).map(it => it.dish_name + '×' + it.qty).join('、') || '未配置菜品';
    const ckText = c.cooking_name ? c.cooking_name : '无固定做法';
    return '<div class="row">' +
      renderThumb(c.image_path, c.name) +
      '<div class="grow">' +
        '<div>' + statusTag + '<b>' + esc(c.name) + '</b> <span class="pill">' + money(c.price) + ' · 可做 ' + c.max_qty + ' 份</span></div>' +
        '<div class="order-item-sub">含：' + esc(itemsText) + ' ｜ 默认做法：' + esc(ckText) + '</div>' +
      '</div>' +
      '<div class="actions">' +
        '<button class="ghost small" onclick="toggleComboActive(' + c.id + ')">' + (c.is_active ? '下架' : '上架') + '</button>' +
        '<button class="ghost small" onclick="editCombo(' + c.id + ')">改</button>' +
        '<button class="ghost small" onclick="deleteCombo(' + c.id + ')">删</button>' +
      '</div>' +
      '</div>';
  }).join('');
}

async function editCombo(id) {
  const data = await adminFetch('/api/admin/catalog');
  catalogCache = data;
  const c = (data.combos || []).find(x => x.id === id);
  if (!c) return;
  editingComboId = c.id;
  editingComboImage = c.image_path || null;
  document.getElementById('cf-combo-name').value = c.name;
  document.getElementById('cf-combo-price').value = c.price;
  const csp = document.getElementById('cf-combo-special');
  if (csp) csp.value = c.special_price ? c.special_price : '';
  const cal = document.getElementById('cf-combo-allergens');
  if (cal) cal.value = (c.allergens || []).join(',');
  document.getElementById('cf-combo-active').checked = !!c.is_active;
  fillComboCookingSelect(c.cooking_id || '');
  const itemsEl = document.getElementById('cf-combo-items');
  itemsEl.innerHTML = '';
  (c.items || []).forEach(it => addComboItemRow(it.dish_id, it.qty));
  if (!c.items || !c.items.length) addComboItemRow();
  renderUploadPreview('combo', editingComboImage);
  document.getElementById('combo-form-title').textContent = '修改套餐：' + c.name;
}

async function saveCombo() {
  const name = document.getElementById('cf-combo-name').value.trim();
  const price = parseFloat(document.getElementById('cf-combo-price').value);
  const cookingVal = document.getElementById('cf-combo-cooking').value;
  const isActive = document.getElementById('cf-combo-active').checked ? 1 : 0;
  if (!name) { toast('请填写套餐名称'); return; }
  if (isNaN(price) || price < 0) { toast('套餐定价必须是非负数字'); return; }

  const itemRows = Array.from(document.querySelectorAll('#cf-combo-items .recipe-item-row'));
  const items = itemRows.map(row => ({
    dish_id: parseInt(row.querySelector('.ci-dish').value, 10),
    qty: parseInt(row.querySelector('.ci-qty').value, 10),
  })).filter(it => !isNaN(it.dish_id));
  if (!items.length) { toast('请至少添加一个包含的菜品'); return; }
  if (items.some(it => isNaN(it.qty) || it.qty < 1)) { toast('菜品数量必须大于 0'); return; }

  const cspVal = document.getElementById('cf-combo-special').value;
  const calVal = document.getElementById('cf-combo-allergens').value.trim();
  const body = {
    name: name,
    price: price,
    cooking_id: cookingVal ? parseInt(cookingVal, 10) : null,
    is_active: isActive,
    image_path: editingComboImage || '',
    special_price: cspVal ? parseFloat(cspVal) : null,
    allergens: calVal ? calVal : null,
    items: items,
  };
  if (editingComboId !== null) body.id = editingComboId;

  try {
    await adminFetch('/api/admin/combo/save', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body,
    });
    toast('套餐已保存');
    await loadCombosAdmin(true);
  } catch (e) {
    toast('保存失败：' + e.message);
  }
}

async function toggleComboActive(id) {
  const c = (catalogCache.combos || []).find(x => x.id === id);
  if (!c) return;
  try {
    await adminFetch('/api/admin/combo/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: {
        id: c.id,
        name: c.name,
        price: c.price,
        cooking_id: c.cooking_id || null,
        is_active: c.is_active ? 0 : 1,
        items: (c.items || []).map(it => ({ dish_id: it.dish_id, qty: it.qty })),
      },
    });
    toast(c.is_active ? '已下架' : '已上架');
    loadCombosAdmin(false);
  } catch (e) {
    toast('操作失败：' + e.message);
  }
}

async function deleteCombo(id) {
  if (!confirm('确定删除这个套餐？')) return;
  try {
    await adminFetch('/api/admin/combo/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: { id: id },
    });
    toast('已删除套餐');
    loadCombosAdmin(true);
  } catch (e) {
    toast('删除失败：' + e.message);
  }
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

function renderOrderItemDetail(it) {
  let badge;
  if (it.mode === 'recipe') {
    badge = '<span class="mode-badge recipe">菜谱</span>';
  } else if (it.mode === 'combo') {
    badge = '<span class="mode-badge combo">套餐</span>';
  } else {
    badge = '<span class="mode-badge free">自由组合</span>';
  }
  const title = it.title || it.recipe_name || it.combo_name || it.dish_name || '菜品';
  let dishesText = '';
  if (it.dishes && it.dishes.length) {
    dishesText = it.dishes.map(d => d.name + '×' + (d.qty || 1)).join('、');
  } else if (it.dish_name) {
    dishesText = it.dish_name + '×1';
  }
  const cookingText = it.cooking_name
    ? it.cooking_name
    : (it.cooking_id
        ? ((catalogCache.cookings.find(c => c.id === it.cooking_id) || {}).name || ('#' + it.cooking_id))
        : (it.mode === 'recipe' || it.mode === 'combo' ? '无固定做法' : '不加做法'));
  let condNames = [];
  if (it.condiments && it.condiments.length) {
    condNames = it.condiments.map(c => c.name);
  } else if (it.condiment_ids && it.condiment_ids.length) {
    condNames = it.condiment_ids.map(id => {
      const c = catalogCache.condiments.find(x => x.id === id);
      return c ? c.name : ('#' + id);
    });
  }
  const lineTotal = money((it.unit_price || 0) * (it.qty || 1));
  return '<div class="order-item-block">' +
    '<div>' + badge + '<b>' + esc(title) + '</b> ×' + (it.qty || 1) + ' · ' + money(it.unit_price) + '/份 = <b>' + lineTotal + '</b></div>' +
    '<div class="order-item-sub">包含：' + esc(dishesText || '-') + '</div>' +
    '<div class="order-item-sub">做法：' + esc(cookingText) + ' ｜ 调料：' + esc(condNames.length ? condNames.join('、') : '无') + '</div>' +
    '</div>';
}

async function refreshOrders(allowSound) {
  try {
    const data = await adminFetch('/api/admin/orders');
    const orders = data.orders || [];
    const prev = lastMaxId;
    const maxId = orders.reduce((m, o) => Math.max(m, o.id), 0);
    const newIds = prev === null ? [] : orders.filter(o => o.id > prev).map(o => o.id);
    if (allowSound && newIds.length) beep();
    lastMaxId = maxId;
    cachedOrders = orders;
    lastNewIds = newIds;
    renderFilteredOrders();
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
    const lines = (o.items || []).map(renderOrderItemDetail).join('');
    const next = TRANSITIONS[o.status] || [];
    const advanceBtn = next.length
      ? '<button class="primary small" onclick="advanceStatus(\'' + esc(o.order_no) + '\')">推进</button>'
      : '';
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
      '<div class="order-line" style="margin-top:6px"><b>总价：' + money(o.total) + '</b>' +
      (o.discount ? '<span> 优惠券 -' + money(o.discount) + (o.coupon_code ? '（' + esc(o.coupon_code) + '）' : '') + '</span>' : '') + '</div>' +
      (o.note ? '<div class="order-line">备注：' + esc(o.note) + '</div>' : '') +
      '<div class="status-actions">' + advanceBtn + actions + '</div>' +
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
function toggleManualMode() {
  const mode = document.getElementById('m-mode').value;
  document.getElementById('m-free-fields').classList.toggle('hidden', mode !== 'free');
  document.getElementById('m-recipe-fields').classList.toggle('hidden', mode !== 'recipe');
  document.getElementById('m-combo-fields').classList.toggle('hidden', mode !== 'combo');
  if (mode === 'recipe') updateManualRecipeInfo();
  if (mode === 'combo') updateManualComboInfo();
}

function updateManualRecipeInfo() {
  const sel = document.getElementById('m-recipe');
  const info = document.getElementById('m-recipe-info');
  const r = (catalogCache.recipes || []).find(x => String(x.id) === sel.value);
  if (!r) { info.textContent = ''; return; }
  const itemsText = (r.items || []).map(it => it.dish_name + '×' + it.qty).join('、');
  info.textContent = '含：' + itemsText + ' ｜ 固定做法：' + (r.cooking_name || '无固定做法') + ' ｜ 可做 ' + r.max_qty + ' 份';
}

function updateManualComboInfo() {
  const sel = document.getElementById('m-combo');
  const info = document.getElementById('m-combo-info');
  const c = (catalogCache.combos || []).find(x => String(x.id) === sel.value);
  if (!c) { info.textContent = ''; return; }
  const itemsText = (c.items || []).map(it => it.dish_name + '×' + it.qty).join('、');
  info.textContent = '含：' + itemsText + ' ｜ 固定做法：' + (c.cooking_name || '无固定做法') + ' ｜ 可做 ' + c.max_qty + ' 份';
}

function fillManualSelectsFromCache() {
  document.getElementById('m-dishes').innerHTML = (catalogCache.dishes || []).map(d =>
    '<label class="manual-dish-opt"><input type="checkbox" value="' + d.id + '"' + (d.stock <= 0 ? ' disabled' : '') + '>' +
      '<span>' + esc(d.name) + ' ' + money(d.price) + (d.stock <= 0 ? '（售罄）' : '（' + d.stock + '）') + '</span></label>'
  ).join('');
  document.getElementById('m-cooking').innerHTML =
    '<option value="">不选择</option>' + (catalogCache.cookings || []).map(c =>
      '<option value="' + c.id + '">' + esc(c.name) + ' +' + money(c.extra_price) + '</option>').join('');
  document.getElementById('m-recipe').innerHTML = (catalogCache.recipes || []).filter(r => r.is_active).map(r =>
    '<option value="' + r.id + '">' + esc(r.name) + ' ' + money(r.price) + (r.max_qty <= 0 ? '（售罄）' : '') + '</option>').join('');
  document.getElementById('m-combo').innerHTML = (catalogCache.combos || []).filter(c => c.is_active).map(c =>
    '<option value="' + c.id + '">' + esc(c.name) + ' ' + money(c.price) + (c.max_qty <= 0 ? '（售罄）' : '') + '</option>').join('');
  document.getElementById('m-condiments').innerHTML = (catalogCache.condiments || []).map(c =>
    '<option value="' + c.id + '">' + esc(c.name) + ' +' + money(c.extra_price) + '</option>').join('');
  updateManualRecipeInfo();
}

async function loadManualSelects() {
  try {
    catalogCache = await adminFetch('/api/admin/catalog');
    fillManualSelectsFromCache();
    toggleManualMode();
  } catch (e) { toast('加载选项失败：' + e.message); }
}

async function submitManual() {
  const mode = document.getElementById('m-mode').value;
  const condSel = document.getElementById('m-condiments');
  const condIds = Array.from(condSel.selectedOptions).map(o => parseInt(o.value, 10));
  const qty = parseInt(document.getElementById('m-qty').value, 10) || 1;
  const paid = document.getElementById('m-paid').checked;

  let item;
  if (mode === 'recipe') {
    const rid = document.getElementById('m-recipe').value;
    if (!rid) { toast('请选择菜谱'); return; }
    item = { mode: 'recipe', recipe_id: parseInt(rid, 10), condiment_ids: condIds, qty: qty };
  } else if (mode === 'combo') {
    const cid = document.getElementById('m-combo').value;
    if (!cid) { toast('请选择套餐'); return; }
    item = { mode: 'combo', combo_id: parseInt(cid, 10), condiment_ids: condIds, qty: qty };
  } else {
    const dishIds = Array.from(document.querySelectorAll('#m-dishes input[type="checkbox"]:checked'))
      .map(el => parseInt(el.value, 10));
    if (!dishIds.length) { toast('请至少勾选一个菜品'); return; }
    const cookingVal = document.getElementById('m-cooking').value;
    item = {
      mode: 'free',
      dish_ids: dishIds,
      cooking_id: cookingVal ? parseInt(cookingVal, 10) : null,
      condiment_ids: condIds,
      qty: qty,
    };
  }

  const body = {
    customer_name: document.getElementById('m-name').value.trim() || '线下顾客',
    customer_phone: document.getElementById('m-phone').value.trim(),
    table_no: document.getElementById('m-table').value.trim(),
    note: document.getElementById('m-note').value.trim(),
    status: paid ? '已付款' : '待付款',
    items: [item],
  };
  try {
    const res = await adminFetch('/api/admin/add-order', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body,
    });
    toast('订单已添加：' + res.order_no + ' 合计 ' + money(res.total));
    document.getElementById('m-note').value = '';
    loadManualSelects();
  } catch (e) { toast('添加失败：' + e.message); }
}


/* ---- fourth version: table QR / coupons / kitchen advance / table filter ---- */

async function loadTablesAdmin() {
  try {
    const res = await adminFetch('/api/admin/tables');
    renderTablesList(res.tables || []);
  } catch (e) {
    document.getElementById('tables-list').innerHTML =
      '<div class="empty">加载失败：' + esc(e.message) + '</div>';
  }
}
function renderTablesList(tables) {
  const el = document.getElementById('tables-list');
  if (!tables.length) { el.innerHTML = '<div class="empty">暂无桌号</div>'; return; }
  el.innerHTML = tables.map(t =>
    '<div class="row qr-row">' +
      '<div class="qr-box">' + t.qr_svg + '</div>' +
      '<div class="grow">' +
        '<div><b>' + esc(t.no) + ' 号桌</b>' +
        (t.label ? ' <span class="pill">' + esc(t.label) + '</span>' : '') + '</div>' +
        '<div class="order-item-sub qr-url" title="' + esc(t.url) + '">' + esc(t.url) + '</div>' +
        '<div class="order-item-sub">顾客扫码自动带桌号，同一桌可多次加单</div>' +
        '<div class="actions" style="margin-top:8px">' +
          '<button class="ghost small" onclick="renameTable(' + t.id + ',\'' + esc(t.no) + '\')">改名</button>' +
          '<button class="ghost small" onclick="deleteTable(' + t.id + ')">删</button>' +
        '</div>' +
      '</div>' +
    '</div>'
  ).join('');
}
async function addTable() {
  const no = document.getElementById('t-new-no').value.trim();
  const label = document.getElementById('t-new-label').value.trim();
  if (!no) { toast('请填写桌号'); return; }
  try {
    await adminFetch('/api/admin/table/save', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { no: no, label: label },
    });
    document.getElementById('t-new-no').value = '';
    document.getElementById('t-new-label').value = '';
    toast('桌号已添加，二维码已生成');
    loadTablesAdmin();
  } catch (e) { toast('添加失败：' + e.message); }
}
function renameTable(id, currentNo) {
  const no = prompt('修改桌号（当前：' + currentNo + '）：', currentNo);
  if (!no || no === currentNo) return;
  adminFetch('/api/admin/table/save', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: { id: id, no: no.trim(), label: null },
  }).then(() => { toast('桌号已更新，链接变化，请重新打印二维码'); loadTablesAdmin(); })
   .catch(e => toast('修改失败：' + e.message));
}
async function deleteTable(id) {
  if (!confirm('确定删除该桌号？历史订单不受影响。')) return;
  try {
    await adminFetch('/api/admin/table/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { id: id },
    });
    toast('已删除');
    loadTablesAdmin();
  } catch (e) { toast('删除失败：' + e.message); }
}
async function renderTableSummary() {
  const no = document.getElementById('t-summary-no').value.trim();
  const box = document.getElementById('t-summary');
  if (!no) { box.innerHTML = ''; return; }
  try {
    const data = await adminFetch('/api/admin/table-orders?table=' + encodeURIComponent(no));
    const orders = data.orders || [];
    let html = '<div class="table-summary" style="margin-top:8px">' +
      '<div class="table-summary-title">' + esc(no) + ' 号桌未结订单：' + orders.length +
      ' 单，合计 ' + money(data.total) + '</div>';
    if (!orders.length) html += '<div class="empty">暂无未结订单</div>';
    orders.forEach(o => {
      html += '<div class="table-summary-row">订单 ' + esc(o.order_no) +
        ' <span class="status-badge ' + esc(o.status) + '">' + esc(o.status) + '</span> ' +
        '<b>' + money((o.total || 0) - (o.discount || 0)) + '</b></div>';
    });
    html += '</div>';
    box.innerHTML = html;
  } catch (e) { box.innerHTML = '<div class="empty">查询失败：' + esc(e.message) + '</div>'; }
}

async function loadCouponsAdmin() {
  try {
    const data = await adminFetch('/api/admin/catalog');
    renderCouponsList(data.coupons || []);
  } catch (e) {
    document.getElementById('coupons-list').innerHTML =
      '<div class="empty">加载失败：' + esc(e.message) + '</div>';
  }
}
function renderCouponsList(coupons) {
  const el = document.getElementById('coupons-list');
  if (!coupons.length) { el.innerHTML = '<div class="empty">暂无优惠券</div>'; return; }
  el.innerHTML = coupons.map(c => {
    const tag = c.used
      ? '<span class="pill" style="background:#f8d7da;color:#721c24">已使用（' + esc(c.used_by_order_no || '-') + '）</span>'
      : c.is_enabled
        ? '<span class="mode-badge recipe">可用</span>'
        : '<span class="mode-badge inactive">已停用</span>';
    const desc = c.type === 'fixed' ? '立减 ' + money(c.value) : '全场减 ' + c.value + '%';
    const until = c.valid_until ? new Date(c.valid_until * 1000).toLocaleString() : '长期有效';
    const btns = c.used ? '' :
      '<button class="ghost small" onclick="toggleCoupon(' + c.id + ',' + (c.is_enabled ? 0 : 1) + ')">' +
      (c.is_enabled ? '停用' : '启用') + '</button>' +
      '<button class="ghost small" onclick="deleteCoupon(' + c.id + ')">删</button>';
    return '<div class="row">' +
      '<div class="grow"><b>' + esc(c.code) + '</b> ' + tag +
      ' <span class="pill">' + desc + '</span> <span class="order-item-sub">有效期：' + until + '</span></div>' +
      '<div class="actions">' + btns + '</div>' +
    '</div>';
  }).join('');
}
async function createCoupon() {
  const code = document.getElementById('c-new-code').value.trim().toUpperCase();
  const type = document.getElementById('c-new-type').value;
  const value = parseFloat(document.getElementById('c-new-value').value);
  const untilStr = document.getElementById('c-new-until').value.trim();
  if (!code) { toast('请填写券码'); return; }
  if (isNaN(value) || value <= 0) { toast('优惠值必须是大于 0 的数字'); return; }
  let validUntil = null;
  if (untilStr) {
    if (/^\d+$/.test(untilStr)) {
      validUntil = Number(untilStr);
    } else {
      const parsed = Date.parse(untilStr);
      if (isNaN(parsed)) { toast('有效期格式无效（如 2026-01-31 23:59 或 Unix 秒）'); return; }
      validUntil = Math.floor(parsed / 1000);
    }
  }
  try {
    await adminFetch('/api/admin/coupon/save', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { code: code, type: type, value: value, valid_until: validUntil },
    });
    document.getElementById('c-new-code').value = '';
    document.getElementById('c-new-value').value = '';
    document.getElementById('c-new-until').value = '';
    toast('优惠券已创建');
    loadCouponsAdmin();
  } catch (e) { toast('创建失败：' + e.message); }
}
async function toggleCoupon(id, enabled) {
  try {
    await adminFetch('/api/admin/coupon/save', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { id: id, is_enabled: enabled },
    });
    toast(enabled ? '已启用' : '已停用');
    loadCouponsAdmin();
  } catch (e) { toast('操作失败：' + e.message); }
}
async function deleteCoupon(id) {
  if (!confirm('确定删除该优惠券？')) return;
  try {
    await adminFetch('/api/admin/coupon/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { id: id },
    });
    toast('已删除');
    loadCouponsAdmin();
  } catch (e) { toast('删除失败：' + e.message); }
}

async function advanceStatus(orderNo) {
  try {
    await adminFetch('/api/admin/advance', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: { order_no: orderNo },
    });
    toast('已推进到下一状态');
    refreshOrders(false);
  } catch (e) { toast('推进失败：' + e.message); }
}

function renderFilteredOrders() {
  const filterEl = document.getElementById('orders-table-filter');
  const q = (filterEl && filterEl.value || '').trim().toLowerCase();
  const rows = q
    ? cachedOrders.filter(o => String(o.table_no || '').toLowerCase().includes(q))
    : cachedOrders;
  renderOrders(rows, lastNewIds || []);
}

/* ---- boot ------------------------------------------------------------- */
if (sessionStorage.getItem('dc_pwd')) {
  enterApp();
}
