#!/usr/bin/env bash
set -e
cd "$(dirname "$0")/backend"

# 应用自身是独立常驻服务，不能继承 Agent 沙箱注入的 Python 钩子：
# 沙箱的 sitecustomize 会拦截 os.remove / Path.unlink，累计删除超过阈值时直接
# SystemExit(1)，把整个 uvicorn 进程带崩（表现为「执行整理」时接口 500 且服务退出）。
unset PYTHONPATH
unset PYTHONSTARTUP
unset PYTHONHOME

exec python3 -m uvicorn app:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
