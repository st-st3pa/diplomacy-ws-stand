'use strict';
// SUT-ws: сервер комнаты на Node.js + ws. Протокол: docs/protocol.md
// Клиент подключается к /?room=<имя>[&mode=echo]; любое сообщение клиента
// рассылается всем остальным участникам комнаты (в режиме echo -- только отправителю).
const http = require('http');
const { WebSocketServer } = require('ws');

const PORT = Number(process.env.PORT || 8000);
const rooms = new Map(); // имя комнаты -> Set<WebSocket>
let clients = 0;

const server = http.createServer((req, res) => {
  if (req.url === '/healthz') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ impl: 'ws', node: process.version, clients, rooms: rooms.size }));
  } else {
    res.writeHead(404).end();
  }
});

// Одинаковые настройки во всех реализациях: сжатие выключено, лимит сообщения 4 КБ.
const wss = new WebSocketServer({ server, perMessageDeflate: false, maxPayload: 4096 });

wss.on('connection', (ws, req) => {
  const params = new URL(req.url, 'http://localhost').searchParams;
  const room = params.get('room') || 'main';
  const echo = params.get('mode') === 'echo';
  let members = rooms.get(room);
  if (!members) { members = new Set(); rooms.set(room, members); }
  members.add(ws);
  clients += 1;

  ws.on('message', (data, isBinary) => {
    if (echo) {
      ws.send(data, { binary: isBinary });
      return;
    }
    for (const peer of members) {
      if (peer !== ws && peer.readyState === 1) peer.send(data, { binary: isBinary });
    }
  });
  ws.on('close', () => {
    members.delete(ws);
    clients -= 1;
    if (members.size === 0) rooms.delete(room);
  });
  ws.on('error', () => ws.terminate());
});

server.listen(PORT, '0.0.0.0', () => console.log(`ws server on :${PORT}`));
