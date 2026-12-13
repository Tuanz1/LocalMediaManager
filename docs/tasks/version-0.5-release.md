# 任务书：发布版本 v0.5（版本号更新）

## 目标
仅更新应用版本号，从 `0.4.0` 统一改为 `0.5.0`，用于 DMG 打包与 GitHub `v0.5` 标签发布。

## 改动范围（严格限定）
1. `package.json` 顶层 `"version"`：`0.4.0` → `0.5.0`
2. `package-lock.json`：
   - 顶层 `"version"`（第 3 行）改为 `0.5.0`
   - `packages[""].version`（第 9 行）改为 `0.5.0`
   - **不要**修改其他依赖的 `0.4.0`（例如 `@malept/flatpak-bundler`、`asynckit`），那些是第三方依赖版本
3. `frontend/package.json` 顶层 `"version"`：`0.4.0` → `0.5.0`
4. `frontend/package-lock.json` 顶层与 `packages[""].version`：`0.4.0` → `0.5.0`
5. `backend/app.py`：`app = FastAPI(title="Emby Media Manager", version="0.4.0")` 中的版本改为 `0.5.0`

## 不做的事
- 不改任何业务逻辑、测试或样式
- 不提交 git、不打 tag、不推送
- 不构建 DMG、不重启服务
- 完成后把结果写入 `docs/tasks/version-0.5-release-result.md`
