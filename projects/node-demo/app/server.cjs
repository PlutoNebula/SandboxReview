const { createServer } = require('node:http');

const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Node 状态页</title>
<h1>Node 状态页</h1><button>检查状态</button><output aria-live="polite">等待检查</output>
<script>
document.querySelector('button').addEventListener('click', async () => {
  const response = await fetch('/api/status');
  const {status} = await response.json();
  document.querySelector('output').textContent = status;
});
</script></html>`;

createServer((request, response) => {
  if (request.url === '/health' || request.url === '/api/status') {
    const body = JSON.stringify({ status: 'ready' });
    response.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) });
    response.end(body);
  } else if (request.url === '/') {
    response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    response.end(html);
  } else {
    response.writeHead(404).end();
  }
}).listen(3000, '127.0.0.1');
