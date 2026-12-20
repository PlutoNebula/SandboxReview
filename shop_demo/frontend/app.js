const api = 'http://127.0.0.1:8000/api';
const products = document.querySelector('#products');
const cartItems = document.querySelector('#cart-items');
const count = document.querySelector('#cart-count');
const total = document.querySelector('#cart-total');
const checkout = document.querySelector('#checkout');
const status = document.querySelector('#status');
let updates = Promise.resolve();

const money = cents => `¥${(cents / 100).toFixed(2)}`;

async function request(path, data) {
  const options = data === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  };
  const response = await fetch(api + path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function renderCart(cart) {
  const rows = cart.items.map(item => {
    const row = document.createElement('li');
    row.textContent = `${item.name} × ${item.quantity}`;
    return row;
  });
  cartItems.replaceChildren(...rows);
  if (!rows.length) {
    const empty = document.createElement('li');
    empty.textContent = '购物车为空';
    cartItems.append(empty);
  }
  count.textContent = cart.count;
  total.textContent = money(cart.total);
  checkout.disabled = cart.count === 0;
}

function update(action) {
  updates = updates.then(async () => {
    status.textContent = '';
    document.body.dataset.busy = 'true';
    try {
      await action();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      document.body.dataset.busy = 'false';
    }
  });
}

function renderProduct(product) {
  const card = document.createElement('li');
  card.innerHTML = '<h3></h3><p></p><button>加入</button><button>移除</button>';
  card.querySelector('h3').textContent = product.name;
  card.querySelector('p').textContent = money(product.price);
  const [add, remove] = card.querySelectorAll('button');
  add.setAttribute('aria-label', `加入购物车：${product.name}`);
  remove.setAttribute('aria-label', `移除商品：${product.name}`);
  add.addEventListener('click', () => update(async () => {
    renderCart(await request('/cart/add', { sku: product.sku }));
  }));
  remove.addEventListener('click', () => update(async () => {
    renderCart(await request('/cart/remove', { sku: product.sku }));
  }));
  return card;
}

checkout.addEventListener('click', () => update(async () => {
  const result = await request('/checkout', {});
  renderCart(result.cart);
  status.textContent = result.message;
}));

update(async () => {
  const [catalog, cart] = await Promise.all([request('/products'), request('/cart')]);
  products.replaceChildren(...catalog.products.map(renderProduct));
  renderCart(cart);
  document.body.dataset.ready = 'true';
});
