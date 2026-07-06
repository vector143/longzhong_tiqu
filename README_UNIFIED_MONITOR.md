# 统一监控系统 - 快速开始

## 一键启动

现在运行 `python unified_monitor.py` 默认启动华尔街见闻、Investing.com、金十数据、期货日报。

默认参数等价于你现在使用的核心配置：

```bash
python unified_monitor.py --wsj-interval 30 --inv-interval 30 --inv-proxy http://127.0.0.1:7897 --lz-interval 1
```

隆众资讯和生意社默认不爬取，需要显式加 `--enable-lz` 或 `--enable-ppi100`。

## 启动方式

### 方式 1: Python 脚本（推荐）
```bash
python unified_monitor.py
```

### 方式 2: Shell 脚本
```bash
./start_unified_monitor.sh
```

## 默认配置

| 监控源 | 配置项 | 默认值 |
|--------|--------|--------|
| **隆众资讯** | 启用状态 | 默认禁用，使用 `--enable-lz` 启用 |
| | 关键词 | 原油,甲醇,PTA,乙二醇,铜,白银,橡胶,天然橡胶 |
| | 轮询间隔 | 1 分钟 |
| | 历史爬取 | 跳过（--no-history） |
| **华尔街见闻** | 频道 | global-channel, commodity-channel, oil-channel, gold-channel, gold-forex-channel, goldc-channel |
| | 轮询间隔 | 30 秒 |
| **Investing.com** | 频道 | commodities, economic-indicators, economy, latest |
| | 轮询间隔 | 30 秒 |
| | 代理 | http://127.0.0.1:7897 |
| **生意社** | 启用状态 | 默认禁用，使用 `--enable-ppi100` 启用 |

## Rich 界面

启动后会看到美观的终端界面：

```
┌────────────────────────────────────────────────────────────┐
│ 🎯 统一监控系统 | 运行时间 | 监控源: 4 | 运行中: 4      │
├────────────────────────────────────────────────────────────┤
│ ┌────────────┐ ┌────────────┐ ┌────────────┐ ┌────────┐ │
│ │ 华尔街见闻 │ │ Investing  │ │ 金十数据   │ │ 期货日报│ │
│ │ 🟢 running │ │ 🟢 running │ │ 🟢 running │ │ 🟢 run │ │
│ └────────────┘ └────────────┘ └────────────┘ └────────┘ │
├────────────────────────────────────────────────────────────┤
│ 💡 按 Ctrl+C 停止所有监控                                  │
└────────────────────────────────────────────────────────────┘
```

## 自定义配置

```bash
# 启用隆众并修改关键词
python unified_monitor.py --enable-lz --lz-keywords "原油,甲醇"

# 启用生意社
python unified_monitor.py --enable-ppi100

# 修改代理
python unified_monitor.py --inv-proxy http://127.0.0.1:8888
```

## 详细文档

- **使用指南**: `UNIFIED_MONITOR_GUIDE.md`
- **配置对比**: `UNIFIED_MONITOR_CONFIG.md`

## 停止监控

按 `Ctrl+C` 即可优雅停止所有监控。
