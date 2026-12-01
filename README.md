# 做市场 · 多人 Market Making 游戏

一群人在同一个订单簿上自由报 bid / ask 和数量，按价格优先、时间优先撮合，最后按真实值结算盈亏。

- **标的**：扑克牌之和、骰子之和（每人私下看到其中一个，每阶段公开翻开一部分），或者估算题（内置 28 道题，也可以由房主自己出题，房主出题时不参与交易）。
- **容量**：单个房间默认 50 人，最多 200 人。150 人同房间的压测 p95 延迟约 30ms。

## 本地运行

需要 Python 3.10+。

```bash
pip install -r requirements.txt
python -m server              # 打开 http://localhost:8000
```

同一个 Wi-Fi 下的朋友可以访问 `http://<你电脑的局域网IP>:8000`（macOS 用 `ipconfig getifaddr en0` 查 IP）。

## 机器人 / 压测

```bash
python -m tools.bots --code ABCD --n 6                 # 6 个机器人加入房间 ABCD，陪你练习
python -m tools.bots --n 100 --create --start --seconds 30   # 100 个机器人压测
```

## 测试

```bash
python -m pytest -q
```

## 项目结构

```
server/
  engine.py     订单簿与撮合（价格整数 tick，价格-时间优先，自成交保护）
  markets.py    标的：随机和（牌/骰子）、估算题
  questions.py  估算题题库（可自行添加）
  room.py       房间、规则、阶段、持仓上限、结算
  app.py        HTTP + WebSocket，广播循环
static/         前端（原生 JS，无需构建）
tools/bots.py   机器人 / 压测
tests/          单元测试
```

### 实时同步方式

- 服务器是唯一的权威：撮合、计时、发牌都在服务器上完成。客户端只发送“意图”（下单、报价、撤单）。
- 每个房间的状态有变化时，最多每 100ms 推一次快照。快照里有公开部分（订单簿、阶段等）和每人的私有部分（持仓、挂单、私有牌）。成交记录按增量发送，玩家列表只在变化时发送。
- 每个连接有自己的发送任务。慢的客户端只会收到最新状态，不会积压。
- 断线重连靠浏览器里保存的 token，刷新页面会回到原来的身份。

## 部署

状态都在内存里，所以**只能跑一个进程 / 一个实例**，不要开多副本或自动扩容。服务重启会清空所有房间。

| 方式 | 适合 | 做法 |
|---|---|---|
| 临时公网隧道 | 今晚就想和外地朋友玩 | 本地运行后执行 `cloudflared tunnel --url http://localhost:8000`，把它给出的 https 链接发给朋友 |
| PaaS（Render / Railway / Fly.io） | 长期挂着、免运维 | 推到 GitHub，在平台上选“从 Dockerfile 部署”，端口 8000，实例数设为 1。免费档闲置时可能休眠，重启后房间会清空 |
| 云服务器（VPS） | 人多、要稳定 | `docker build -t mm . && docker run -d -p 8000:8000 --restart always mm`，前面放 Caddy 自动配 HTTPS（见下） |

Caddy 配置示例（`/etc/caddy/Caddyfile`）。WebSocket 会自动转发：

```
game.example.com {
    reverse_proxy localhost:8000
}
```

健康检查地址：`/healthz`。
