# 系统设计（Design）

## 1. 总体架构

```
┌────────────────────┐        HTTP POST /api/ingest        ┌──────────────────────────┐
│  设备端            │  device_id, source, samples[]       │  后端（Python 标准库）    │
│  ESP32+ADXL345     │ ──────────────────────────────────▶ │  ThreadingHTTPServer     │
│  MicroPython 固件  │   X-Device-Token（可选）             │   ├─ 校验 logic.py        │
│  50Hz 采样/1s 聚合 │                                      │   ├─ 去抖 AlertEngine     │
│  断网退避+有界缓存 │                                      │   ├─ 业务 Service         │
└────────────────────┘                                      │   └─ 数据 Database(SQLite)│
                                                            │           ▲              │
┌────────────────────┐        固定种子模拟器                 │           │              │
│  模拟演示          │ ── 同一 ingest 通路（source=sim）────▶ │           │              │
│  五阶段可复现      │                                      │           │              │
└────────────────────┘                                      └───────────┼──────────────┘
                                                                        │ REST/JSON + 静态
                                                            ┌───────────┴──────────────┐
                                                            │  Web 前端（中文/响应式）  │
                                                            │  轮询 /api/state          │
                                                            │  趋势图 Canvas / 处置/导出│
                                                            └──────────────────────────┘
```

设计原则：模拟器与真机走**完全相同的 ingest 与告警通路**，只是 `source` 不同，从而保证演示真实性；
前端不做静态假数据，所有状态来自后端。

## 2. 技术选型

| 层 | 选型 | 理由 |
|----|------|------|
| 后端 | Python 3.10+ 标准库 `http.server` | 零依赖、一条命令启动、便于本地/内网 |
| 存储 | SQLite（WAL） | 嵌入式、单文件、持久化、事务 |
| 前端 | 原生 HTML/CSS/JS + Canvas | 零构建、离线可用、响应式 |
| 固件 | MicroPython + `machine`/`urequests` | ESP32 生态、上手快 |

## 3. 数据模型（SQLite）

- **devices**：`device_id`(PK)、`source`(sim/real)、`name`、`last_report_at`(服务端接收时间)、`last_sample_ts`、`first_seen_at`、`meta`。
- **readings**：`id`(PK)、`device_id`、`source`、`seq`、`ts`、`received_at`、`ax/ay/az`、`tilt`、`vibration`；**UNIQUE(device_id, seq)** 去重。
- **events**：`id`(PK)、`device_id`、`event_id`、`type`(tilt/vibration/offline)、`severity`、`status`(pending/acknowledged/closed)、`started_at`、`last_seen_at`、`detected_at`、`acknowledged_at`、`closed_at`、`ack_by`、`close_by`、`detail`；**UNIQUE(device_id, event_id)** 幂等。
- **dispositions**：`id`(PK)、`event_pk`(→events.id)、`action`(acknowledge/close/note)、`operator`、`note`、`created_at`。
- **settings**：阈值键值对（JSON）。

## 4. 上报协议

```json
POST /api/ingest
Header: X-Device-Token: <可选令牌>

{
  "device_id": "campuslab-sim-01",
  "source": "sim",              // "sim" | "real"
  "samples": [
    {"seq": 12, "ts": 1700000000.0,
     "ax": 0.01, "ay": 0.0, "az": 0.99,
     "tilt": 2.1, "vibration": 0.02}
  ]
}
```

响应：`{"ok":true, "received":N, "stored":M, "duplicates":N-M, "new_events":[...]}`。

校验规则（`logic.validate_ingest`）：
- `device_id` 非空字符串、≤128；
- `source ∈ {sim, real}`；
- `samples` 非空、≤600 条、批内 `seq` 不重复；
- `ts` 为有限数字；`ax/ay/az ∈ [-16,16]`、`tilt ∈ [-180,180]`、`vibration ∈ [0,32]`，且均为有限数（拒绝 NaN/Inf）。

## 5. 告警去抖状态机（`logic.AlertEngine`）

对每台设备维护 `tilt` 与 `vibration` 两个候选状态 `{cand_start, fired}`：

1. 当指标 ≥ 进入阈值：记录候选起点；若持续时长 ≥ `window`，且当前**无同类活动事件**、且**不在冷却期**，则创建事件。
2. 当指标 < 退出阈值（迟滞）：清除候选与 `fired`，允许下次再触发。
3. 事件 `event_id` 取 `"{type}:{device_id}:{int(cand_start)}"`，配合唯一约束天然幂等。
4. 冷却：同类事件 `closed` 后 `cooldown_s` 内不重复创建。

**为什么用服务端判定**：服务端能看到完整时序、统一应用阈值与去抖，且阈值集中可配置；设备端只负责采集与聚合，降低固件复杂度。

**离线判定**：后台巡检线程（每 2s）与每次 `/api/state` 调用都会调用 `check_offline`：
若 `now - last_report_at > offline_timeout_s`，且无活动离线事件，则创建离线事件；设备恢复上报时 `handle_recovery` 自动关闭离线事件。
关键是 `last_report_at` 使用**服务端接收时间**，因此批量补传历史样本不会把设备误判为"在线"。

## 6. HTTP 接口一览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` `/static/*` | Web 前端 |
| GET | `/api/health` | 健康检查 |
| GET | `/api/state` | 聚合状态（设备/事件/配置/演示状态），前端轮询 |
| GET | `/api/devices` | 设备列表 |
| GET | `/api/devices/{id}` | 设备详情 |
| GET | `/api/devices/{id}/series?from=&to=&limit=` | 历史时序 |
| GET | `/api/events?device_id=&status=&type=` | 事件列表（含处置记录） |
| POST | `/api/events/{id}/ack` | 确认 |
| POST | `/api/events/{id}/close` | 关闭 |
| POST | `/api/events/{id}/note` | 添加备注 |
| POST | `/api/ingest` | 设备上报 |
| GET/POST | `/api/config` | 读取/更新阈值 |
| POST | `/api/demo/start` | 启动模拟演示 |
| POST | `/api/demo/reset` | 重置模拟数据（不影响真机） |
| GET | `/api/demo/status` | 演示进度 |
| GET | `/api/export/events.csv` | 导出事件 CSV |
| GET | `/api/export/readings.csv?device_id=` | 导出时序 CSV |

## 7. 事件状态机

```
pending ──ack──▶ acknowledged ──close──▶ closed
   │                                        ▲
   └──────────────── close ────────────────┘
```

- 只允许前进，不允许回退（`transition_event` 校验顺序）。
- 每次流转写入 `dispositions` 并记录 `acknowledged_at` / `closed_at`。
- 离线事件在设备恢复时由 `system` 自动 `close` 并写备注。

## 8. 前端

- 每 1.6s 轮询 `/api/state`；演示运行时 0.8s。
- 趋势图用 Canvas 自绘：按"指标分组"归一化（倾角 / 振动 / 三轴各自量程），避免不同量纲互相压扁；图例标注各组量程。
- 设备卡片用左边框颜色区分：绿=在线、紫=离线、红=有待处理事件；来源标签「模拟演示/真机」常驻。
- 视觉上"待处理"用红色事件边框与徽标，"离线"设备用紫色左边框与徽标，二者区分明确。

## 9. 线程与一致性

- `ThreadingHTTPServer` 多线程处理请求；`Database` 用单连接 + `RLock`；`AlertEngine` 用 `RLock`。
- 后台离线巡检线程 `daemon`，每 2s 扫描。
- SQLite 开启 WAL，提升读写并发。
