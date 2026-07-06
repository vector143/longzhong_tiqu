#!/usr/bin/env python
"""
统一监控入口脚本

集成三个监控系统：
1. 隆众资讯监控
2. 华尔街见闻监控
3. Investing.com 监控

使用 Rich 界面实时展示所有监控状态
"""

import argparse
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from monitor.manager import MonitorManager
from monitor.adapters import (
    WallStreetCNAdapter,
    InvestingAdapter,
    LongZhongAdapter,
    Jin10Adapter,
    PPI100Adapter,
    QHRBAdapter,
)
from monitor.unified_ui import UnifiedMonitorUI


def parse_args():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(
        description="统一监控系统 - 集成隆众/华尔街见闻/Investing.com/金十数据/生意社/期货日报",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 启动默认监控（默认不启用隆众和生意社）
  python unified_monitor.py

  # 启用隆众并自定义关键词
  python unified_monitor.py --enable-lz --lz-keywords "原油,甲醇,PTA"

  # 自定义华尔街见闻频道（默认6个：全球/大宗商品/原油/黄金）
  python unified_monitor.py --wsj-channels commodity-channel oil-channel

  # 自定义 Investing 代理
  python unified_monitor.py --inv-proxy http://127.0.0.1:7897

  # 自定义 Investing 抓取节流
  python unified_monitor.py --inv-delay 1.5 --inv-max-pages 5 --inv-workers 2

  # 开启 Investing 自适应轮询（空轮询自动降频）
  python unified_monitor.py --inv-adaptive --inv-max-interval 180

  # 自定义金十数据轮询间隔和频道
  python unified_monitor.py --jin10-interval 30 --jin10-channels 1 2 5

  # 启用生意社
  python unified_monitor.py --enable-ppi100

  # 只跑金十数据
  python unified_monitor.py --disable-wsj --disable-inv --disable-qhrb

  # 自定义轮询间隔
  python unified_monitor.py --enable-lz --lz-interval 1 --wsj-interval 30 --inv-interval 30 --jin10-interval 45
        """,
    )

    # 隆众资讯配置
    parser.add_argument(
        "--lz-keywords",
        type=str,
        default="原油,甲醇,PTA,乙二醇,PP,短纤,LLDPE,PE,对二甲苯,尿素,干胶",
        help="隆众资讯关键词（逗号分隔）",
    )
    parser.add_argument(
        "--lz-interval",
        type=int,
        default=1,
        help="隆众资讯轮询间隔（分钟）",
    )
    parser.add_argument(
        "--enable-lz",
        action="store_true",
        help="启用隆众资讯监控（默认禁用）",
    )
    parser.add_argument(
        "--disable-lz",
        action="store_true",
        help="禁用隆众资讯监控（兼容旧参数）",
    )

    # 华尔街见闻配置
    parser.add_argument(
        "--wsj-channels",
        nargs="+",
        default=[
            "global-channel",
            "commodity-channel",
            "oil-channel",
            "gold-channel",
            "gold-forex-channel",
            "goldc-channel",
        ],
        help="华尔街见闻频道列表（默认排除股市相关频道）",
    )
    parser.add_argument(
        "--wsj-interval",
        type=int,
        default=30,
        help="华尔街见闻轮询间隔（秒）",
    )
    parser.add_argument(
        "--wsj-important",
        action="store_true",
        help="华尔街见闻只监控重要快讯",
    )
    parser.add_argument(
        "--disable-wsj",
        action="store_true",
        help="禁用华尔街见闻监控",
    )

    # Investing.com 配置
    parser.add_argument(
        "--inv-channels",
        nargs="+",
        default=["commodities", "economic-indicators", "economy", "latest"],
        help="Investing.com 频道列表",
    )
    parser.add_argument(
        "--inv-interval",
        type=int,
        default=30,
        help="Investing.com 轮询间隔（秒）",
    )
    parser.add_argument(
        "--inv-proxy",
        type=str,
        default="http://127.0.0.1:7897",
        help="Investing.com 代理地址",
    )
    parser.add_argument(
        "--inv-delay",
        type=float,
        default=3.0,
        help="Investing.com 单请求延迟（秒）",
    )
    parser.add_argument(
        "--inv-max-pages",
        type=int,
        default=3,
        help="Investing.com 单轮最大翻页数",
    )
    parser.add_argument(
        "--inv-workers",
        type=int,
        default=3,
        help="Investing.com 单轮最大并发数",
    )
    parser.add_argument(
        "--inv-adaptive",
        action="store_true",
        help="开启 Investing 自适应轮询（空轮询自动拉长间隔）",
    )
    parser.add_argument(
        "--inv-max-interval",
        type=int,
        default=180,
        help="Investing 自适应轮询最大间隔（秒）",
    )
    parser.add_argument(
        "--disable-inv",
        action="store_true",
        help="禁用 Investing.com 监控",
    )

    # 金十数据配置
    parser.add_argument(
        "--jin10-interval",
        type=int,
        default=300,
        help="金十数据轮询间隔（秒），默认 300",
    )
    parser.add_argument(
        "--jin10-channels",
        nargs="+",
        type=int,
        default=[1, 2, 3, 5],
        help="金十数据频道（1=市场 2=期货 3=美港 4=A股 5=商品外汇），默认排除A股",
    )
    parser.add_argument(
        "--disable-jin10",
        action="store_true",
        help="禁用金十数据监控",
    )

    # 生意社配置
    parser.add_argument(
        "--ppi100-interval",
        type=int,
        default=300,
        help="生意社轮询间隔（秒），默认 300",
    )
    parser.add_argument(
        "--ppi100-cats",
        nargs="+",
        type=int,
        default=[11, 12, 13, 14, 15, 16, 18],
        help="生意社主分类（11=能源 12=有色 13=钢铁 14=化工 15=橡塑 16=纺织 18=农副）",
    )
    parser.add_argument(
        "--enable-ppi100",
        action="store_true",
        help="启用生意社监控（默认禁用）",
    )
    parser.add_argument(
        "--disable-ppi100",
        action="store_true",
        help="禁用生意社监控（兼容旧参数）",
    )

    # 期货日报配置
    parser.add_argument(
        "--qhrb-interval",
        type=int,
        default=120,
        help="期货日报轮询间隔（秒），默认 120",
    )
    parser.add_argument(
        "--qhrb-channels",
        nargs="+",
        type=int,
        default=[36, 27, 28, 29, 32, 30, 31, 33, 37],
        help="期货日报频道（36=品种 27=快讯 28=业界 29=期权 32=数据 30=场外 31=境外 33=专题 37=理论）",
    )
    parser.add_argument(
        "--qhrb-proxy",
        type=str,
        default=None,
        help="期货日报代理地址，如 http://127.0.0.1:7897",
    )
    parser.add_argument(
        "--disable-qhrb",
        action="store_true",
        help="禁用期货日报监控",
    )

    # UI 配置
    parser.add_argument(
        "--refresh-rate",
        type=float,
        default=0.5,
        help="UI 刷新间隔（秒），默认 0.5 秒（2 FPS）",
    )

    return parser.parse_args()


def main():
    """主函数"""
    args = parse_args()

    print("=" * 60)
    print("🎯 统一监控系统")
    print("=" * 60)

    # 创建监控管理器
    manager = MonitorManager()

    # 注册监控适配器
    enabled_count = 0

    if args.enable_lz and not args.disable_lz:
        print(f"✅ 隆众资讯: {args.lz_keywords}")
        keywords = [k.strip() for k in args.lz_keywords.split(",")]
        lz_adapter = LongZhongAdapter(
            keywords=keywords,
            interval=args.lz_interval,
            no_history=True,
        )
        manager.register(lz_adapter)
        enabled_count += 1

    if not args.disable_wsj:
        print(f"✅ 华尔街见闻: {len(args.wsj_channels)} 个频道")
        wsj_adapter = WallStreetCNAdapter(
            channels=args.wsj_channels,
            interval=args.wsj_interval,
            important_only=args.wsj_important,
        )
        manager.register(wsj_adapter)
        enabled_count += 1

    if not args.disable_inv:
        print(f"✅ Investing.com: {len(args.inv_channels)} 个频道")
        inv_adapter = InvestingAdapter(
            channels=args.inv_channels,
            interval=args.inv_interval,
            proxy=args.inv_proxy,
            delay=args.inv_delay,
            max_pages=args.inv_max_pages,
            workers=args.inv_workers,
            adaptive_interval=args.inv_adaptive,
            max_interval=args.inv_max_interval,
        )
        manager.register(inv_adapter)
        enabled_count += 1

    if not args.disable_jin10:
        print(f"✅ 金十数据: {len(args.jin10_channels)} 个频道")
        jin10_adapter = Jin10Adapter(
            interval=args.jin10_interval,
            include_channels=tuple(args.jin10_channels),
        )
        manager.register(jin10_adapter)
        enabled_count += 1

    if args.enable_ppi100 and not args.disable_ppi100:
        print(f"✅ 生意社: {len(args.ppi100_cats)} 个分类")
        ppi100_adapter = PPI100Adapter(
            interval=args.ppi100_interval,
            include_cats=tuple(args.ppi100_cats),
        )
        manager.register(ppi100_adapter)
        enabled_count += 1

    if not args.disable_qhrb:
        print(f"✅ 期货日报: {len(args.qhrb_channels)} 个频道")
        qhrb_adapter = QHRBAdapter(
            interval=args.qhrb_interval,
            channels=tuple(args.qhrb_channels),
            proxy=args.qhrb_proxy,
        )
        manager.register(qhrb_adapter)
        enabled_count += 1

    if enabled_count == 0:
        print("❌ 错误: 至少需要启用一个监控源")
        return 1

    print(f"\n📊 已启用 {enabled_count} 个监控源")
    print("=" * 60)
    print()

    # 信号处理
    def signal_handler(signum, frame):
        print("\n\n⚠️ 收到停止信号，正在停止所有监控...")
        manager.stop_all(timeout=10.0)
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # 启动所有监控
    manager.start_all()

    # 启动 UI
    ui = UnifiedMonitorUI(manager, refresh_rate=args.refresh_rate)
    ui.run()

    return 0


if __name__ == "__main__":
    sys.exit(main())
