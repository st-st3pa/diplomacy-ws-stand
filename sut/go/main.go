// SUT-go: сервер комнаты на Go + gorilla/websocket. Протокол: docs/protocol.md
package main

import (
	"encoding/json"
	"log"
	"net/http"
	"os"
	"runtime"
	"sync"
	"sync/atomic"

	"github.com/gorilla/websocket"
)

const sendBuffer = 8192 // буфер исходящих сообщений на клиента

type outMsg struct {
	typ  int
	data []byte
}

type client struct {
	conn *websocket.Conn
	send chan outMsg
}

type room struct {
	mu      sync.RWMutex
	members map[*client]struct{}
}

var (
	roomsMu sync.Mutex
	rooms   = map[string]*room{}
	nClient atomic.Int64
	dropped atomic.Int64
)

// Сжатие выключено (EnableCompression=false по умолчанию), лимит сообщения 4 КБ.
var upgrader = websocket.Upgrader{
	ReadBufferSize:  4096,
	WriteBufferSize: 4096,
	CheckOrigin:     func(r *http.Request) bool { return true },
}

func getRoom(name string) *room {
	roomsMu.Lock()
	defer roomsMu.Unlock()
	r, ok := rooms[name]
	if !ok {
		r = &room{members: map[*client]struct{}{}}
		rooms[name] = r
	}
	return r
}

func writer(c *client) {
	for m := range c.send {
		if err := c.conn.WriteMessage(m.typ, m.data); err != nil {
			c.conn.Close()
			// вычитываем остаток, чтобы не блокировать рассылку
			for range c.send {
			}
			return
		}
	}
}

func serveWS(w http.ResponseWriter, req *http.Request) {
	conn, err := upgrader.Upgrade(w, req, nil)
	if err != nil {
		return
	}
	conn.SetReadLimit(4096)
	name := req.URL.Query().Get("room")
	if name == "" {
		name = "main"
	}
	echo := req.URL.Query().Get("mode") == "echo"
	r := getRoom(name)
	c := &client{conn: conn, send: make(chan outMsg, sendBuffer)}
	r.mu.Lock()
	r.members[c] = struct{}{}
	r.mu.Unlock()
	nClient.Add(1)
	go writer(c)

	defer func() {
		r.mu.Lock()
		delete(r.members, c)
		r.mu.Unlock()
		nClient.Add(-1)
		close(c.send)
		conn.Close()
	}()

	for {
		typ, data, err := conn.ReadMessage()
		if err != nil {
			return
		}
		m := outMsg{typ: typ, data: data}
		if echo {
			select {
			case c.send <- m:
			default:
				dropped.Add(1)
			}
			continue
		}
		r.mu.RLock()
		for peer := range r.members {
			if peer == c {
				continue
			}
			select {
			case peer.send <- m:
			default:
				dropped.Add(1) // медленный получатель: сообщение отбрасывается и учитывается
			}
		}
		r.mu.RUnlock()
	}
}

func health(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"impl": "go", "go": runtime.Version(), "gomaxprocs": runtime.GOMAXPROCS(0),
		"clients": nClient.Load(), "dropped": dropped.Load(),
	})
}

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8000"
	}
	http.HandleFunc("/healthz", health)
	http.HandleFunc("/", serveWS)
	log.Printf("go server on :%s", port)
	log.Fatal(http.ListenAndServe(":"+port, nil))
}
