'use strict';
// SUT-socketio: сервер комнаты на Node.js + Socket.IO. Протокол: docs/protocol.md
// Отличие от [3]: разрешён только транспорт websocket (без long-polling).
const http = require('http');
const { Server } = require('socket.io');

const PORT = Number(process.env.PORT || 8000);
let clients = 0;

const httpServer = http.createServer((req, res) => {
  if (req.url === '/healthz') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ impl: 'socketio', node: process.version, clients }));
  } else {
    res.writeHead(404).end();
  }
});

const io = new Server(httpServer, {
  transports: ['websocket'],      // без long-polling
  perMessageDeflate: false,       // сжатие выключено, как в остальных реализациях
  serveClient: false,
  maxHttpBufferSize: 4096,
});

io.on('connection', (socket) => {
  const room = socket.handshake.query.room || 'main';
  const echo = socket.handshake.query.mode === 'echo';
  socket.join(room);
  clients += 1;
  socket.on('msg', (payload) => {
    if (echo) socket.emit('msg', payload);
    else socket.to(room).emit('msg', payload);   // всем в комнате, кроме отправителя
  });
  socket.on('disconnect', () => { clients -= 1; });
});

httpServer.listen(PORT, '0.0.0.0', () => console.log(`socket.io server on :${PORT}`));
