#!/bin/sh
# 用法：./start.sh          只在本机打开
#       ./start.sh --share  让同一网络里的人也能打开
cd "$(dirname "$0")" || exit 1
exec python3 app.py serve "$@"
