#!/bin/bash
# 后端服务在线检查（只读，不启动任何进程）。
# 用法： bash scripts/server-status.sh     → 在线打印 OK 并退出 0；不在线退出 1
PORT="${PORT:-8000}"
CODE=$(curl -s -m 4 -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/api/sources" 2>/dev/null)

if [ "$CODE" = "200" ]; then
  PID=$(pgrep -f "uvicorn app:app.*--port $PORT" | head -1)
  echo "OK uvicorn 在线 pid=$PID port=$PORT"
  exit 0
fi

echo "DOWN port=$PORT http=$CODE"
echo "启动：cd /Users/ricklee/Documents/Workspace && bash start.sh   （后台任务方式运行，日志 /tmp/mm-server.log）"
exit 1
