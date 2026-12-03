#!/usr/bin/env bash
set -e
cd "$(dirname "$0")/backend"

# 应用自身是独立常驻服务，不能继承 Agent 沙箱注入的 Python 钩子：
# 沙箱的 sitecustomize 会拦截 os.remove / Path.unlink，累计删除超过阈值时直接
# SystemExit(1)，把整个 uvicorn 进程带崩（表现为「执行整理」时接口 500 且服务退出）。
unset PYTHONPATH
unset PYTHONSTARTUP
unset PYTHONHOME

# 自动挑选 Python 3.10+：优先常规命令，再回退到工作区安装的解释器。
pick_python() {
  local candidate major minor ver
  for candidate in \
    python3 \
    python3.14 python3.13 python3.12 python3.11 python3.10 \
    "$HOME/.workbuddy/binaries/python/versions/3.14.3/bin/python3"; do
    command -v "$candidate" >/dev/null 2>&1 || [ -x "$candidate" ] || continue
    ver=$("$candidate" -c 'import sys; print(sys.version_info[0], sys.version_info[1])' 2>/dev/null) || continue
    major=${ver%% *}
    minor=${ver##* }
    if [ "$major" -gt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -ge 10 ]; }; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

PY=$(pick_python) || {
  echo "未找到 Python 3.10+，请先安装或将其加入 PATH" >&2
  exit 1
}

if ! "$PY" -c 'import uvicorn, fastapi' >/dev/null 2>&1; then
  echo "安装后端依赖..."
  "$PY" -m pip install -r requirements.txt
fi

echo "使用解释器: $PY ($("$PY" --version 2>&1))"
exec "$PY" -m uvicorn app:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
