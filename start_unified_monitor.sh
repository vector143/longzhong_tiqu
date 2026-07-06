#!/bin/bash
# 统一监控系统快捷启动脚本
# 默认启动华尔街见闻、Investing.com、金十数据、期货日报

cd "$(dirname "$0")"

echo "=========================================="
echo "🚀 启动统一监控系统"
echo "=========================================="
echo ""
echo "默认启用："
echo "1. 华尔街见闻: interval=30s"
echo "2. Investing.com: interval=30s proxy=http://127.0.0.1:7897"
echo "3. 金十数据"
echo "4. 期货日报"
echo ""
echo "默认不启用：隆众资讯、生意社"
echo "如需启用：python unified_monitor.py --enable-lz --enable-ppi100"
echo ""
echo "=========================================="
echo ""

# 运行统一监控
python unified_monitor.py
