#!/bin/bash
# macOS / Linux 通用启动脚本
cd "$(dirname "$0")" || exit 1
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3.9 python3 python \
         /opt/homebrew/bin/python3 /usr/local/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  p=$(command -v "$c" 2>/dev/null) || continue
  if "$p" -c 'import sys,venv,ensurepip; sys.exit(0 if sys.version_info>=(3,9) else 1)' 2>/dev/null; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  # 没有带 venv 的 Python：退而求其次，让 bootstrap 通过 uv 创建环境
  for c in python3 python; do
    p=$(command -v "$c" 2>/dev/null) || continue
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)' 2>/dev/null && command -v uv >/dev/null 2>&1; then PY="$p"; break; fi
  done
fi
if [ -z "$PY" ]; then
  echo "没有找到 Python 3.9 或更新版本。"
  if [ "$(uname)" = "Darwin" ]; then
    echo "请安装：https://www.python.org/downloads/macos/  （或 brew install python）"
  else
    echo "请安装：sudo apt install python3 python3-venv python3-pip （Fedora：sudo dnf install python3）"
  fi
  read -r -p "按回车键退出…" _
  exit 1
fi
"$PY" bootstrap.py "$@"
code=$?
if [ $code -ne 0 ]; then read -r -p "出错了，按回车键退出…" _; fi
exit $code
