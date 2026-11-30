# -*- coding: utf-8 -*-
"""
五人行 · 狼人杀（云端版服务端）
- 纯 Python 标准库，无第三方依赖
- 端口从环境变量 PORT 读取（云平台会自动注入）
- 本地也可运行：python server.py [端口]
"""
import json
import os
import random
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

ROLES = {
    "wolf":    {"name": "狼人",   "camp": "wolf", "desc": "每晚与同伴一起刀一人。白天隐藏身份。"},
    "seer":    {"name": "预言家", "camp": "good", "desc": "每晚查验一人，得知其是好人还是狼人。"},
    "witch":   {"name": "女巫",   "camp": "good", "desc": "解药与毒药各一瓶，各用一次，可救人或毒人。"},
    "hunter":  {"name": "猎人",   "camp": "good", "desc": "出局时可开枪带走一人（被女巫毒死除外）。"},
    "villager":{"name": "平民",   "camp": "good", "desc": "没有技能，靠发言和投票找出狼人。"},
}

PRESETS = {
    "classic": {"label": "经典 5 人（2 狼 / 预言家 / 女巫 / 平民）",
                "roles": ["wolf", "wolf", "seer", "witch", "villager"]},
    "simple":  {"label": "新手 5 人（1 狼 / 预言家 / 女巫 / 平民 ×2）",
                "roles": ["wolf", "seer", "witch", "villager", "villager"]},
    "hunter":  {"label": "带猎人（2 狼 / 预言家 / 女巫 / 猎人）",
                "roles": ["wolf", "wolf", "seer", "witch", "hunter"]},
}

LOCK = threading.Lock()
ROOMS = {}


def new_room(code):
    return {
        "code": code, "phase": "lobby", "players": [], "host": None, "round": 0,
        "log": [], "night": {}, "votes": {}, "winner": None,
        "death_last_night": [], "last_lynch": None,
        "witch_heal": True, "witch_poison": True, "pending_roles": None,
    }


def find_room(code):
    return ROOMS.get(code or "")


def alive_players(room):
    return [p for p in room["players"] if p["alive"]]


def wolves(room):
    return [p for p in room["players"] if p["role"] == "wolf" and p["alive"]]


def by_pid(room, pid):
    for p in room["players"]:
        if p["pid"] == pid:
            return p
    return None


def check_winner(room):
    w = len(wolves(room))
    others = len(alive_players(room)) - w
    if w == 0:
        return "good"
    if w >= others:
        return "wolf"
    return None


def push_log(room, text):
    room["log"].append({"t": int(time.time()), "text": text})
    if len(room["log"]) > 60:
        room["log"] = room["log"][-60:]


def begin_night(room):
    room["round"] += 1
    room["night"] = {"wolf_votes": {}, "killed": None, "seer": None,
                     "seer_result": None, "witch_saved": False, "witch_poisoned": None}
    room["votes"] = {}
    room["death_last_night"] = []
    room["last_lynch"] = None
    for p in room["players"]:
        p["ready"] = False
    room["phase"] = "night_wolf" if wolves(room) else "night_seer"
    push_log(room, "第 %d 夜开始，天黑请闭眼。" % room["round"])


def goto_next_night_role(room):
    alive = alive_players(room)
    if any(p["role"] == "seer" for p in alive):
        room["phase"] = "night_seer"
    elif any(p["role"] == "witch" for p in alive):
        room["phase"] = "night_witch"
    else:
        resolve_night(room)


def resolve_night(room):
    n = room["night"]
    dead = []
    killed = n.get("killed")
    if killed and not n.get("witch_saved"):
        dead.append(killed)
    poisoned = n.get("witch_poisoned")
    if poisoned and poisoned not in dead:
        dead.append(poisoned)
    for pid in dead:
        p = by_pid(room, pid)
        if p and p["alive"]:
            p["alive"] = False
    room["death_last_night"] = dead
    room["phase"] = "day_announce"
    if dead:
        names = "、".join(by_pid(room, d)["name"] for d in dead if by_pid(room, d))
        push_log(room, "天亮了。昨夜死亡：" + names)
    else:
        push_log(room, "天亮了。昨夜是平安夜，没有人死亡。")
    w = check_winner(room)
    if w:
        finish(room, w)


def finish(room, winner):
    room["phase"] = "gameover"
    room["winner"] = winner
    push_log(room, "狼人胜利！" if winner == "wolf" else "好人阵营胜利！")


def start_game(room, roles):
    random.shuffle(roles)
    for p, r in zip(room["players"], roles):
        p["role"] = r
        p["alive"] = True
        p["ready"] = False
    room["phase"] = "reveal"
    room["round"] = 0
    room["log"] = []
    room["winner"] = None
    room["witch_heal"] = True
    room["witch_poison"] = True
    push_log(room, "身份已发放，各自查看后点「我记住了」。")


def resolve_vote(room):
    votes = room["votes"]
    tally = {}
    for t in votes.values():
        if t:
            tally[t] = tally.get(t, 0) + 1
    if not tally:
        room["phase"] = "day_announce"
        push_log(room, "全部弃票，本轮无人出局。")
        return
    top = max(tally.values())
    tops = [k for k, v in tally.items() if v == top]
    if len(tops) > 1:
        room["phase"] = "day_announce"
        room["last_lynch"] = None
        push_log(room, "平票，本轮无人出局。")
        return
    out = tops[0]
    p = by_pid(room, out)
    if p:
        p["alive"] = False
        room["last_lynch"] = out
        push_log(room, "%s 被投出局，身份是「%s」。" % (p["name"], ROLES[p["role"]]["name"]))
    room["phase"] = "day_announce"
    w = check_winner(room)
    if w:
        finish(room, w)


def public_players(room):
    return [{"pid": p["pid"], "name": p["name"], "alive": p["alive"],
             "ready": p.get("ready", False)} for p in room["players"]]


def view_for(room, pid):
    me = by_pid(room, pid)
    v = {"code": room["code"], "phase": room["phase"], "round": room["round"],
         "host": room["host"], "players": public_players(room),
         "log": room["log"][-12:], "winner": room["winner"],
         "role_catalog": ROLES, "presets": PRESETS,
         "death_last_night": room["death_last_night"],
         "last_lynch": room["last_lynch"], "you": None}
    if not me:
        return v
    v["you"] = {"pid": me["pid"], "name": me["name"], "role": me["role"],
                "role_name": ROLES[me["role"]]["name"] if me["role"] else None,
                "camp": ROLES[me["role"]]["camp"] if me["role"] else None,
                "alive": me["alive"], "is_host": me["pid"] == room["host"]}
    if me["role"] == "wolf":
        v["teammates"] = [{"name": p["name"], "alive": p["alive"]}
                          for p in room["players"] if p["role"] == "wolf" and p["pid"] != pid]
        if room["phase"] == "night_wolf":
            v["wolf_votes"] = {by_pid(room, k)["name"]: by_pid(room, t)["name"]
                               for k, t in room["night"].get("wolf_votes", {}).items()
                               if by_pid(room, k) and by_pid(room, t)}
    if me["role"] == "witch" and room["phase"] == "night_witch":
        k = room["night"].get("killed")
        v["witch_info"] = {"killed": by_pid(room, k)["name"] if k and by_pid(room, k) else None,
                           "heal_left": room["witch_heal"],
                           "poison_left": room["witch_poison"]}
    if me["role"] == "seer":
        v["seer_result"] = room["night"].get("seer_result")
    return v


def handle_action(room, pid, action, payload):
    me = by_pid(room, pid)
    if not me:
        return "玩家不存在"
    phase = room["phase"]

    if action == "config":
        if pid != room["host"] or phase not in ("lobby", "gameover"):
            return "只有房主能配置"
        roles = payload.get("roles") or []
        if len(roles) != len(room["players"]):
            return "需要正好 %d 个身份" % len(room["players"])
        if any(r not in ROLES for r in roles):
            return "有未知身份"
        room["pending_roles"] = roles
        return None

    if action == "start":
        if pid != room["host"]:
            return "只有房主能开始"
        if len(room["players"]) != 5:
            return "需要 5 个人到齐"
        roles = room.get("pending_roles") or PRESETS["classic"]["roles"]
        if len(roles) != 5:
            return "身份数量不对"
        start_game(room, list(roles))
        return None

    if action == "ack":
        me["ready"] = True
        if all(p.get("ready") for p in room["players"]):
            begin_night(room)
        return None

    if action == "reset":
        if pid != room["host"]:
            return "只有房主能重开"
        players = room["players"]
        for p in players:
            p["role"] = None
            p["alive"] = True
            p["ready"] = False
        fresh = new_room(room["code"])
        fresh["players"] = players
        fresh["host"] = room["host"]
        room.clear()
        room.update(fresh)
        return None

    if action == "wolf_kill" and phase == "night_wolf":
        if me["role"] != "wolf" or not me["alive"]:
            return "你不能行动"
        target = payload.get("target")
        tp = by_pid(room, target)
        if not tp or not tp["alive"]:
            return "目标无效"
        room["night"]["wolf_votes"][pid] = target
        ws = wolves(room)
        if all(w["pid"] in room["night"]["wolf_votes"] for w in ws):
            tally = {}
            for t in room["night"]["wolf_votes"].values():
                tally[t] = tally.get(t, 0) + 1
            top = max(tally.values())
            tops = [k for k, v in tally.items() if v == top]
            room["night"]["killed"] = random.choice(tops)
            goto_next_night_role(room)
        return None

    if action == "seer_check" and phase == "night_seer":
        if me["role"] != "seer" or not me["alive"]:
            return "你不能行动"
        target = payload.get("target")
        tp = by_pid(room, target)
        if not tp or not tp["alive"] or tp["pid"] == pid:
            return "目标无效"
        room["night"]["seer"] = target
        room["night"]["seer_result"] = {"name": tp["name"], "is_wolf": tp["role"] == "wolf"}
        if any(p["role"] == "witch" and p["alive"] for p in room["players"]):
            room["phase"] = "night_witch"
        else:
            resolve_night(room)
        return None

    if action in ("witch_heal", "witch_poison", "witch_skip") and phase == "night_witch":
        if me["role"] != "witch" or not me["alive"]:
            return "你不能行动"
        if action == "witch_heal":
            if not room["witch_heal"]:
                return "解药已用完"
            room["night"]["witch_saved"] = True
            room["witch_heal"] = False
        elif action == "witch_poison":
            if not room["witch_poison"]:
                return "毒药已用完"
            target = payload.get("target")
            tp = by_pid(room, target)
            if not tp or not tp["alive"] or tp["pid"] == pid:
                return "目标无效"
            room["night"]["witch_poisoned"] = target
            room["witch_poison"] = False
        resolve_night(room)
        return None

    if action == "speech_done" and phase == "day_discuss":
        me["ready"] = True
        if all(p.get("ready") for p in alive_players(room)):
            room["phase"] = "day_vote"
            room["votes"] = {}
            for p in room["players"]:
                p["ready"] = False
        return None

    if action == "to_vote" and phase == "day_discuss":
        if pid != room["host"]:
            return "只有房主能推进"
        room["phase"] = "day_vote"
        room["votes"] = {}
        return None

    if action == "vote" and phase == "day_vote":
        if not me["alive"]:
            return "出局者不能投票"
        target = payload.get("target")
        if target == "skip":
            room["votes"][pid] = None
        else:
            tp = by_pid(room, target)
            if not tp or not tp["alive"]:
                return "目标无效"
            room["votes"][pid] = target
        alive = alive_players(room)
        if all(p["pid"] in room["votes"] for p in alive):
            resolve_vote(room)
        return None

    if action == "next_round" and phase == "day_announce":
        room["phase"] = "day_discuss"
        for p in room["players"]:
            p["ready"] = False
        return None

    return "当前阶段不能执行 " + action


HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT_FILE = os.path.join(HERE, "client.html")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            try:
                with open(CLIENT_FILE, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            except Exception:
                return self._send(500, "client.html 缺失", "text/plain; charset=utf-8")
        if u.path in ("/api/health", "/healthz"):
            return self._send(200, json.dumps({"ok": True, "rooms": len(ROOMS)}))
        if u.path == "/api/state":
            q = parse_qs(u.query)
            room = find_room((q.get("room") or [""])[0].upper())
            pid = (q.get("pid") or [""])[0]
            if not room:
                return self._send(404, json.dumps({"error": "房间不存在"}, ensure_ascii=False))
            with LOCK:
                return self._send(200, json.dumps({"ok": True, "state": view_for(room, pid)},
                                                  ensure_ascii=False))
        self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        u = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._send(400, json.dumps({"error": "bad json"}))

        if u.path == "/api/join":
            code = str(data.get("room") or "").strip().upper()
            name = str(data.get("name") or "").strip()[:8] or "玩家"
            if len(code) < 3:
                return self._send(400, json.dumps({"error": "房间码太短"}, ensure_ascii=False))
            with LOCK:
                room = find_room(code)
                if not room:
                    room = new_room(code)
                    ROOMS[code] = room
                if len(room["players"]) >= 5:
                    return self._send(400, json.dumps({"error": "房间已满（5 人）"},
                                                      ensure_ascii=False))
                pid = "p%d%d" % (int(time.time() * 1000) % 100000, random.randint(10, 99))
                room["players"].append({"pid": pid, "name": name, "role": None,
                                        "alive": True, "ready": False})
                if not room["host"]:
                    room["host"] = pid
                push_log(room, name + " 加入房间")
                return self._send(200, json.dumps(
                    {"ok": True, "pid": pid, "room": code, "is_host": room["host"] == pid},
                    ensure_ascii=False))

        if u.path == "/api/action":
            code = str(data.get("room") or "").strip().upper()
            pid = str(data.get("pid") or "")
            action = str(data.get("action") or "")
            payload = data.get("payload") or {}
            with LOCK:
                room = find_room(code)
                if not room:
                    return self._send(404, json.dumps({"error": "房间不存在"}, ensure_ascii=False))
                err = handle_action(room, pid, action, payload)
                if err:
                    return self._send(400, json.dumps({"error": err}, ensure_ascii=False))
                return self._send(200, json.dumps({"ok": True, "state": view_for(room, pid)},
                                                  ensure_ascii=False))

        self._send(404, json.dumps({"error": "not found"}))


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    port = int(os.environ.get("PORT") or (sys.argv[1] if len(sys.argv) > 1 else 8008))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("=" * 50, flush=True)
    print("  五人行 · 狼人杀 服务已启动  端口 %d" % port, flush=True)
    print("  手机访问： http://%s:%d" % (lan_ip(), port), flush=True)
    print("=" * 50, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("已停止。")


if __name__ == "__main__":
    main()
