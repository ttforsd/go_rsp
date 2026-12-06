package main

import (
	"crypto/subtle"
	"log"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
	"github.com/joho/godotenv"
)

const (
	writeWait       = 5 * time.Second
	readLimitBytes  = 64 << 10
	maxGroupNameLen = 128
)

// client serializes writes to a single websocket, since gorilla/websocket does
// not allow concurrent writers on one connection.
type client struct {
	ws *websocket.Conn
	mu sync.Mutex
}

func (c *client) writeJSON(v interface{}) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	_ = c.ws.SetWriteDeadline(time.Now().Add(writeWait))
	return c.ws.WriteJSON(v)
}

var (
	mu          sync.Mutex
	groups      = make(map[string][]*client)
	memberGroup = make(map[*client]string)
	groupTime   = make(map[string]float64)
	groupTimeAt = make(map[string]time.Time) // when groupTime was last authoritative
	groupPaused = make(map[string]bool)
	upgrader    = websocket.Upgrader{}
)

func auth(user, pass string) bool {
	expectedUser := os.Getenv("USER")
	expectedPass := os.Getenv("PASS")
	if expectedUser == "" || expectedPass == "" {
		return false
	}
	userOK := subtle.ConstantTimeCompare([]byte(user), []byte(expectedUser)) == 1
	passOK := subtle.ConstantTimeCompare([]byte(pass), []byte(expectedPass)) == 1
	return userOK && passOK
}

func server(w http.ResponseWriter, r *http.Request) {
	user, pass, ok := r.BasicAuth()
	if !ok || !auth(user, pass) {
		http.Error(w, "authorization failed", http.StatusUnauthorized)
		return
	}

	ws, err := upgrader.Upgrade(w, r, nil)
	if err != nil {
		log.Print("upgrade:", err)
		return
	}
	ws.SetReadLimit(readLimitBytes)
	c := &client{ws: ws}
	defer func() {
		removeFromGroup(c)
		ws.Close()
	}()

	if err := c.writeJSON([2]interface{}{"cred_ok", true}); err != nil {
		log.Println("write cred_ok:", err)
		return
	}

	// First frame must be ["group_name", "<name>"].
	var join [2]interface{}
	if err := ws.ReadJSON(&join); err != nil {
		log.Println("read join:", err)
		return
	}
	joinType, _ := asString(join[0])
	group, _ := asString(join[1])
	if joinType != "group_name" || strings.TrimSpace(group) == "" || len(group) > maxGroupNameLen {
		log.Printf("invalid join frame: %v", join)
		return
	}

	// Register first, then send the snapshot to this connection only. Existing
	// members are deliberately not disturbed by a join.
	t, paused := joinGroup(group, c)
	if err := c.writeJSON([2]interface{}{"time_pos", t}); err != nil {
		log.Println("write snapshot time:", err)
		return
	}
	if err := c.writeJSON([2]interface{}{"pause", paused}); err != nil {
		log.Println("write snapshot pause:", err)
		return
	}

	for {
		var message [2]interface{}
		if err := ws.ReadJSON(&message); err != nil {
			log.Println("read:", err)
			break
		}
		messageType, ok := asString(message[0])
		if !ok {
			continue
		}

		switch messageType {
		case "time_pos", "ping":
			// "ping" is the legacy keepalive name; both are position updates
			// and are pushed to every other member.
			t, ok := asFloat(message[1])
			if !ok {
				continue
			}
			setGroupTime(group, t)
			broadcastMsg(group, c, [2]interface{}{"time_pos", t})
		case "pause":
			paused, ok := asBool(message[1])
			if !ok {
				continue
			}
			setGroupPaused(group, paused)
			broadcastMsg(group, c, [2]interface{}{"pause", paused})
		default:
			broadcastMsg(group, c, message)
		}
	}
}

// joinGroup atomically registers c and returns the group's current snapshot.
// A brand-new group starts at time 0, paused. While the group is playing the
// stored time is extrapolated to now, so a newcomer does not start behind the
// last reported position.
func joinGroup(group string, c *client) (float64, bool) {
	mu.Lock()
	defer mu.Unlock()

	groups[group] = append(groups[group], c)
	memberGroup[c] = group
	if _, ok := groupTime[group]; !ok {
		groupTime[group] = 0
	}
	if _, ok := groupTimeAt[group]; !ok {
		groupTimeAt[group] = time.Now()
	}
	if _, ok := groupPaused[group]; !ok {
		groupPaused[group] = true
	}

	t := groupTime[group]
	if !groupPaused[group] {
		t += time.Since(groupTimeAt[group]).Seconds()
	}
	return t, groupPaused[group]
}

// removeFromGroup is idempotent and also called when a broadcast finds a dead
// connection.
func removeFromGroup(c *client) {
	mu.Lock()
	defer mu.Unlock()

	group, ok := memberGroup[c]
	if !ok {
		return
	}
	delete(memberGroup, c)

	members := groups[group]
	remaining := members[:0]
	for _, m := range members {
		if m != c {
			remaining = append(remaining, m)
		}
	}
	if len(remaining) == 0 {
		delete(groups, group)
		delete(groupTime, group)
		delete(groupTimeAt, group)
		delete(groupPaused, group)
	} else {
		groups[group] = remaining
	}
}

func setGroupTime(group string, t float64) {
	mu.Lock()
	defer mu.Unlock()
	if _, ok := groups[group]; ok {
		groupTime[group] = t
		groupTimeAt[group] = time.Now()
	}
}

func setGroupPaused(group string, paused bool) {
	mu.Lock()
	defer mu.Unlock()
	if _, ok := groups[group]; !ok {
		return
	}
	now := time.Now()
	// Pausing freezes the position: advance to "now" first if the group was
	// playing, then restart the extrapolation base at the new state.
	if paused && !groupPaused[group] {
		groupTime[group] += now.Sub(groupTimeAt[group]).Seconds()
	}
	groupTimeAt[group] = now
	groupPaused[group] = paused
}

func broadcastMsg(group string, sender *client, message [2]interface{}) {
	mu.Lock()
	members := append([]*client(nil), groups[group]...)
	mu.Unlock()

	var dead []*client
	for _, m := range members {
		if m == sender {
			continue
		}
		if err := m.writeJSON(message); err != nil {
			log.Println("write:", err)
			dead = append(dead, m)
		}
	}
	for _, m := range dead {
		removeFromGroup(m)
		m.ws.Close()
	}
}

func asString(v interface{}) (string, bool) {
	s, ok := v.(string)
	return s, ok
}

func asFloat(v interface{}) (float64, bool) {
	f, ok := v.(float64)
	return f, ok
}

func asBool(v interface{}) (bool, bool) {
	b, ok := v.(bool)
	return b, ok
}

func main() {
	// Load .env when developing locally; in production the real environment is
	// used instead.
	if _, err := os.Stat(".env"); os.IsNotExist(err) {
		log.Println("no .env file found, assuming production")
	} else if err := godotenv.Load(); err != nil {
		log.Println("load .env:", err)
	}

	if os.Getenv("USER") == "" || os.Getenv("PASS") == "" {
		log.Fatal("USER and PASS must be set")
	}
	addr := os.Getenv("ADDR")
	if addr == "" {
		addr = ":8080"
	}

	http.HandleFunc("/server", server)
	log.Printf("listening on %s", addr)
	log.Fatal(http.ListenAndServe(addr, nil))
}
