package main

import (
	"encoding/base64"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func newTestServer(t *testing.T) *httptest.Server {
	t.Helper()
	t.Setenv("USER", "testuser")
	t.Setenv("PASS", "testpass")
	srv := httptest.NewServer(http.HandlerFunc(server))
	t.Cleanup(srv.Close)
	return srv
}

func wsURL(srv *httptest.Server) string {
	return "ws" + strings.TrimPrefix(srv.URL, "http") + "/server"
}

func authHeader() http.Header {
	h := http.Header{}
	h.Set("Authorization", "Basic "+base64.StdEncoding.EncodeToString([]byte("testuser:testpass")))
	return h
}

func dial(t *testing.T, srv *httptest.Server) *websocket.Conn {
	t.Helper()
	c, _, err := websocket.DefaultDialer.Dial(wsURL(srv), authHeader())
	if err != nil {
		t.Fatalf("dial: %v", err)
	}
	t.Cleanup(func() { c.Close() })
	return c
}

func readMsg(t *testing.T, c *websocket.Conn) [2]interface{} {
	t.Helper()
	_ = c.SetReadDeadline(time.Now().Add(2 * time.Second))
	var m [2]interface{}
	if err := c.ReadJSON(&m); err != nil {
		t.Fatalf("read: %v", err)
	}
	return m
}

func join(t *testing.T, c *websocket.Conn, group string) {
	t.Helper()
	m := readMsg(t, c)
	if m[0] != "cred_ok" || m[1] != true {
		t.Fatalf("expected cred_ok, got %v", m)
	}
	if err := c.WriteJSON([2]interface{}{"group_name", group}); err != nil {
		t.Fatalf("write join: %v", err)
	}
}

func expectSnapshot(t *testing.T, c *websocket.Conn, wantTime float64, wantPaused bool) {
	t.Helper()
	m := readMsg(t, c)
	if m[0] != "time_pos" {
		t.Fatalf("expected time_pos snapshot, got %v", m)
	}
	if got, ok := m[1].(float64); !ok || got != wantTime {
		t.Fatalf("snapshot time = %v, want %v", m[1], wantTime)
	}
	m = readMsg(t, c)
	if m[0] != "pause" {
		t.Fatalf("expected pause snapshot, got %v", m)
	}
	if got, ok := m[1].(bool); !ok || got != wantPaused {
		t.Fatalf("snapshot paused = %v, want %v", m[1], wantPaused)
	}
}

func expectNoMessage(t *testing.T, c *websocket.Conn) {
	t.Helper()
	_ = c.SetReadDeadline(time.Now().Add(300 * time.Millisecond))
	var m interface{}
	err := c.ReadJSON(&m)
	if err == nil {
		t.Fatalf("unexpected message: %v", m)
	}
	if ne, ok := err.(net.Error); !ok || !ne.Timeout() {
		t.Fatalf("expected read timeout, got %v", err)
	}
}

func waitFor(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if cond() {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("condition not met within timeout")
}

func TestAuthRejectsBadCredentials(t *testing.T) {
	srv := newTestServer(t)
	h := http.Header{}
	h.Set("Authorization", "Basic "+base64.StdEncoding.EncodeToString([]byte("testuser:wrong")))
	_, resp, err := websocket.DefaultDialer.Dial(wsURL(srv), h)
	if err == nil {
		t.Fatal("expected dial to fail")
	}
	if resp == nil || resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("status = %v, want 401", resp)
	}
	resp.Body.Close()
}

func TestJoinSnapshot(t *testing.T) {
	srv := newTestServer(t)
	c := dial(t, srv)
	join(t, c, "g1")
	expectSnapshot(t, c, 0, true)
}

func TestJoinDoesNotDisturbExistingMembers(t *testing.T) {
	srv := newTestServer(t)
	a := dial(t, srv)
	join(t, a, "g")
	expectSnapshot(t, a, 0, true)

	b := dial(t, srv)
	join(t, b, "g")
	expectSnapshot(t, b, 0, true)

	expectNoMessage(t, a)
}

func TestPausedStatePersistsForLateJoiner(t *testing.T) {
	srv := newTestServer(t)
	a := dial(t, srv)
	join(t, a, "g")
	expectSnapshot(t, a, 0, true)

	if err := a.WriteJSON([2]interface{}{"pause", false}); err != nil {
		t.Fatalf("write pause: %v", err)
	}
	waitFor(t, func() bool {
		mu.Lock()
		defer mu.Unlock()
		return !groupPaused["g"]
	})

	b := dial(t, srv)
	join(t, b, "g")
	// The group is playing, so the stored time is extrapolated to now; only a
	// few milliseconds have passed since the last update.
	m := readMsg(t, b)
	if m[0] != "time_pos" {
		t.Fatalf("expected time_pos snapshot, got %v", m)
	}
	if got, ok := m[1].(float64); !ok || got < 0 || got > 0.5 {
		t.Fatalf("snapshot time = %v, want ~0", m[1])
	}
	m = readMsg(t, b)
	if m[0] != "pause" || m[1] != false {
		t.Fatalf("expected pause snapshot false, got %v", m)
	}
}

func TestJoinSnapshotExtrapolatesWhilePlaying(t *testing.T) {
	srv := newTestServer(t)
	a := dial(t, srv)
	join(t, a, "extrap")
	expectSnapshot(t, a, 0, true)

	if err := a.WriteJSON([2]interface{}{"pause", false}); err != nil {
		t.Fatalf("write pause: %v", err)
	}
	waitFor(t, func() bool {
		mu.Lock()
		defer mu.Unlock()
		return !groupPaused["extrap"]
	})

	if err := a.WriteJSON([2]interface{}{"ping", 100.0}); err != nil {
		t.Fatalf("write ping: %v", err)
	}
	time.Sleep(150 * time.Millisecond)

	b := dial(t, srv)
	join(t, b, "extrap")
	m := readMsg(t, b)
	if m[0] != "time_pos" {
		t.Fatalf("expected time_pos snapshot, got %v", m)
	}
	got, ok := m[1].(float64)
	if !ok || got <= 100.0 || got > 101.0 {
		t.Fatalf("extrapolated snapshot time = %v, want 100 < t <= 101", m[1])
	}
	m = readMsg(t, b)
	if m[0] != "pause" || m[1] != false {
		t.Fatalf("expected pause snapshot false, got %v", m)
	}
}

func TestPingIsRelayedToEveryOtherMember(t *testing.T) {
	srv := newTestServer(t)
	a := dial(t, srv)
	join(t, a, "g")
	expectSnapshot(t, a, 0, true)

	b := dial(t, srv)
	join(t, b, "g")
	expectSnapshot(t, b, 0, true)

	if err := a.WriteJSON([2]interface{}{"ping", 77.5}); err != nil {
		t.Fatalf("write ping: %v", err)
	}
	m := readMsg(t, b)
	if m[0] != "time_pos" {
		t.Fatalf("expected time_pos relay, got %v", m)
	}
	if got, ok := m[1].(float64); !ok || got != 77.5 {
		t.Fatalf("relayed time = %v, want 77.5", m[1])
	}
	expectNoMessage(t, a)

	c := dial(t, srv)
	join(t, c, "g")
	expectSnapshot(t, c, 77.5, true)
}

func TestTimePosRelayExcludesSender(t *testing.T) {
	srv := newTestServer(t)
	a := dial(t, srv)
	join(t, a, "g")
	expectSnapshot(t, a, 0, true)

	b := dial(t, srv)
	join(t, b, "g")
	expectSnapshot(t, b, 0, true)

	if err := a.WriteJSON([2]interface{}{"time_pos", 42.5}); err != nil {
		t.Fatalf("write time_pos: %v", err)
	}
	m := readMsg(t, b)
	if m[0] != "time_pos" {
		t.Fatalf("expected time_pos, got %v", m)
	}
	if got, ok := m[1].(float64); !ok || got != 42.5 {
		t.Fatalf("relayed time = %v, want 42.5", m[1])
	}
	expectNoMessage(t, a)
}

func TestMalformedMessagesDoNotPanic(t *testing.T) {
	srv := newTestServer(t)
	c := dial(t, srv)
	join(t, c, "g")
	expectSnapshot(t, c, 0, true)

	for _, m := range [][2]interface{}{
		{"time_pos", "not-a-number"},
		{"ping", nil},
		{"pause", "nope"},
		{123, "not-a-type"},
	} {
		if err := c.WriteJSON(m); err != nil {
			t.Fatalf("write %v: %v", m, err)
		}
	}

	// The connection must still work after malformed frames.
	if err := c.WriteJSON([2]interface{}{"ping", 5.0}); err != nil {
		t.Fatalf("write ping: %v", err)
	}
	waitFor(t, func() bool {
		mu.Lock()
		defer mu.Unlock()
		return groupTime["g"] == 5.0
	})
}

func TestConcurrentJoins(t *testing.T) {
	srv := newTestServer(t)
	const n = 16
	var wg sync.WaitGroup
	errCh := make(chan error, n)
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			c, _, err := websocket.DefaultDialer.Dial(wsURL(srv), authHeader())
			if err != nil {
				errCh <- err
				return
			}
			defer c.Close()
			_ = c.SetReadDeadline(time.Now().Add(3 * time.Second))
			var m [2]interface{}
			if err := c.ReadJSON(&m); err != nil {
				errCh <- err
				return
			}
			if err := c.WriteJSON([2]interface{}{"group_name", "race"}); err != nil {
				errCh <- err
				return
			}
			for j := 0; j < 2; j++ {
				if err := c.ReadJSON(&m); err != nil {
					errCh <- err
					return
				}
			}
			if err := c.WriteJSON([2]interface{}{"time_pos", 1.0}); err != nil {
				errCh <- err
			}
		}()
	}
	wg.Wait()
	close(errCh)
	for err := range errCh {
		t.Error(err)
	}
}

func TestParsers(t *testing.T) {
	if s, ok := asString("x"); !ok || s != "x" {
		t.Fatalf("asString failed: %q %v", s, ok)
	}
	if _, ok := asString(1); ok {
		t.Fatal("asString accepted a number")
	}
	if f, ok := asFloat(1.5); !ok || f != 1.5 {
		t.Fatalf("asFloat failed: %v %v", f, ok)
	}
	if _, ok := asFloat("1.5"); ok {
		t.Fatal("asFloat accepted a string")
	}
	if b, ok := asBool(true); !ok || !b {
		t.Fatalf("asBool failed: %v %v", b, ok)
	}
	if _, ok := asBool("true"); ok {
		t.Fatal("asBool accepted a string")
	}
}
