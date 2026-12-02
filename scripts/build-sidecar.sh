#!/usr/bin/env bash
# 打包 macOS sidecar：PyInstaller 打 FastAPI 后端 + 收集 ffprobe。
# 产物落在 backend/dist-sidecar/，由根 package.json 的 extraResources 带入 .app。
set -euo pipefail
cd "$(dirname "$0")/../backend"

PY=${PYTHON:-python3}

if ! "$PY" -c "import PyInstaller" 2>/dev/null; then
  echo "PyInstaller 未安装，安装中…"
  # 直连 PyPI 在部分网络下不可达，优先清华镜像
  "$PY" -m pip install --quiet -i https://pypi.tuna.tsinghua.edu.cn/simple pyinstaller \
    || "$PY" -m pip install --quiet pyinstaller
fi

rm -rf dist-sidecar build-sidecar
mkdir -p dist-sidecar

"$PY" -m PyInstaller \
  --name emby-backend \
  --onedir \
  --noconfirm \
  --clean \
  --collect-all mutagen \
  --collect-submodules zhconv \
  --osx-bundle-identifier com.ricklee.emby-media-manager \
  sidecar_main.py

# onedir 产物目录搬到统一位置，打包配置从这里取
rm -rf dist-sidecar/emby-backend
mv dist/emby-backend dist-sidecar/emby-backend
rm -rf dist build-sidecar emby-backend.spec

# ffprobe：优先系统 PATH，其次数据目录里已下载的那份（用户机器通常只有后者），
# 捆绑进 .app 后首次启动会复制到 ~/.emby-media-manager/bin。
FFPROBE_BIN="$(command -v ffprobe || true)"
if [ -z "$FFPROBE_BIN" ] && [ -x "$HOME/.emby-media-manager/bin/ffprobe" ]; then
  FFPROBE_BIN="$HOME/.emby-media-manager/bin/ffprobe"
fi
if [ -n "$FFPROBE_BIN" ]; then
  cp "$FFPROBE_BIN" dist-sidecar/ffprobe
  echo "bundled ffprobe: $FFPROBE_BIN"
else
  echo "警告：系统未找到 ffprobe，视频技术信息功能将回退为文件名推断"
fi

echo "sidecar 打包完成 → backend/dist-sidecar/"
