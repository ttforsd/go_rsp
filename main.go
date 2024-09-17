package main

import (
	"log"
	"net/http"
	"os"
	"sync"

	"github.com/gorilla/websocket"
	"github.com/joho/godotenv"
)

var (
	mu           sync.Mutex // make sure users is safe to read and write
	upgrader     = websocket.Upgrader{}
	msg          [2]interface{}
	group_member = make(map[string][]*websocket.Conn)
	member_group = make(map[*websocket.Conn]string)
	group_time   = make(map[string]float64)
)

func auth(user, pass string) bool {
	println("user:", user, "pass:", pass)
	cor_user := os.Getenv("USER")
	cor_pass := os.Getenv("PASS")
	return user == cor_user && pass == cor_pass
}

func server(w http.ResponseWriter, r *http.Request) {
	// check user and pass
	user, pass, ok := r.BasicAuth()
	if !ok || !auth(user, pass) {
		http.Error(w, "authorization failed", http.StatusUnauthorized)
		return
	}

	// upgrade to websocket
	c, err := upgrader.Upgrade(w, r, nil)
	if err != nil {
		log.Print("upgrade:", err)
		c.Close()
		return
	}

	// send array ("cred_ok", True) to client
	err = c.WriteJSON([2]interface{}{"cred_ok", true})
	if err != nil {
		log.Println("write:", err)
		return
	}

	// read message in json format
	err = c.ReadJSON(&msg)
	if err != nil {
		log.Println("read:", err)
		return
	}
	if msg[0] == "group_name" {
		group_name := msg[1].(string)
		// broadcast pause message
		msg = [2]interface{}{"pause", true}
		broadcast_msg(group_name, nil, msg)
		time_pos := group_time[group_name]
		println("time_pos:", time_pos)
		add_to_group(group_name, c)
		msg = [2]interface{}{"time_pos", time_pos}
		// broadcast to all members in group
		broadcast_msg(group_name, nil, msg)

	}

	defer func() {
		c.Close()
		remove_from_group(c)

	}()
	for {
		// read message in json format
		var message [2]interface{}
		err = c.ReadJSON(&message)

		if err != nil {
			log.Println("read:", err)
			break
		}
		log.Printf("recv: %s", message)
		// broadcast message
		if message[0] == "ping" {
			group_name := member_group[c]
			group_time[group_name] = message[1].(float64)
			println("group_time:", group_time[group_name])
		} else if message[0] == "time_pos" {
			group_name := member_group[c]
			time_pos := message[1].(float64)
			group_time[group_name] = time_pos
			println("group_time:", group_time[group_name])
			broadcast_msg(group_name, c, message)
		} else {
			broadcast_msg(member_group[c], c, message)
		}
	}

}

func add_to_group(group_name string, c *websocket.Conn) {
	mu.Lock()
	group_member[group_name] = append(group_member[group_name], c)
	member_group[c] = group_name
	mu.Unlock()
	println("added to group:", group_name)
	println("members in group:", len(group_member[group_name]))
}

func remove_from_group(c *websocket.Conn) {
	mu.Lock()
	defer mu.Unlock()
	group_name, ok := member_group[c]
	if !ok {
		return
	}
	delete(member_group, c)

	members := group_member[group_name]
	for i, member := range members {
		if member == c {
			group_member[group_name] = append(members[:i], members[i+1:]...)
			break
		}
	}
	// if group is empty delete group
	if len(group_member[group_name]) == 0 {
		delete(group_member, group_name)
		// delete group time
		delete(group_time, group_name)
	}

	println("removed from group:", group_name)
	println("members in group:", len(group_member[group_name]))
}

func broadcast_msg(group_name string, c *websocket.Conn, message [2]interface{}) {
	mu.Lock()
	members := group_member[group_name]
	mu.Unlock()
	for _, member := range members {
		if c != member {
			err := member.WriteJSON(message)
			println("broadcasting to:", member.LocalAddr())
			if err != nil {
				log.Println("write:", err)
				break
			}
		}
	}

}

func main() {
	// load dot env file if exists, otherwise, means it's in production, so not needed
	if _, err := os.Stat(".env"); os.IsNotExist(err) {
		log.Println("no .env file found, assuming production")
	} else {
		godotenv.Load()
	}

	// load addr
	addr := os.Getenv("ADDR")
	http.HandleFunc("/server", server)
	log.Fatal(http.ListenAndServe(addr, nil))
}
