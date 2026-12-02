#!/usr/bin/env bash
# 一键打 macOS 包：web 构建 → sidecar（PyInstaller）→ electron-builder。
# 镜像变量在脚本内固化，不再需要手工 export（.npmrc 里另有一份给 npm install 用）。
set -e

cd "$(dirname "$0")/.."

export ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}"
export ELECTRON_BUILDER_BINARIES_MIRROR="${ELECTRON_BUILDER_BINARIES_MIRROR:-https://npmmirror.com/mirrors/electron-builder-binaries/}"

echo "ELECTRON_MIRROR=$ELECTRON_MIRROR"
echo "ELECTRON_BUILDER_BINARIES_MIRROR=$ELECTRON_BUILDER_BINARIES_MIRROR"

npm run build:web
npm run build:sidecar
# 用本地依赖里的 electron-builder：全局未安装时 PATH 里没有该命令
./node_modules/.bin/electron-builder --mac --arm64
