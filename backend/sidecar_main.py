#!/usr/bin/env python3
"""PyInstaller 打包入口：把 FastAPI 后端打成独立 sidecar 二进制。

打包后由 electron/main.cjs 以环境变量 EMBY_PORT / EMBY_FRONTEND_DIST 启动。
注意：必须直接 import app 对象——uvicorn.run("app:app") 的字符串导入
发生在运行时，PyInstaller 静态分析不到，会报 Could not import module "app"。
"""
import os

import uvicorn

from app import app as asgi_app  # noqa: E402


def main():
    port = int(os.environ.get("EMBY_PORT", "8000"))
    uvicorn.run(
        asgi_app,
        host="127.0.0.1",
        port=port,
        timeout_keep_alive=75,
        # 打包环境不需要 access log 噪音
        access_log=False,
    )


if __name__ == "__main__":
    main()
