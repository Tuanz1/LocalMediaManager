# 发布版本 v0.5（版本号更新）· 执行结果

## 状态

已完成。按任务书范围，仅将应用版本号 `0.4.0` → `0.5.0`，共 5 个文件、6 处改动。
未改任何业务逻辑、测试或样式；未提交 git、未打 tag、未推送；未构建 DMG、未重启服务。

## 改动文件

| 文件 | 位置 | 改动 |
|---|---|---|
| `package.json` | 第 5 行 | 顶层 `"version"`：`0.4.0` → `0.5.0` |
| `package-lock.json` | 第 3 行 | 顶层 `"version"`：`0.4.0` → `0.5.0` |
| `package-lock.json` | 第 9 行 | `packages[""].version`：`0.4.0` → `0.5.0` |
| `frontend/package.json` | 第 4 行 | 顶层 `"version"`：`0.4.0` → `0.5.0` |
| `frontend/package-lock.json` | 第 3 行 | 顶层 `"version"`：`0.4.0` → `0.5.0` |
| `frontend/package-lock.json` | 第 9 行 | `packages[""].version`：`0.4.0` → `0.5.0` |
| `backend/app.py` | 第 33 行 | `FastAPI(title="Emby Media Manager", version="0.5.0")` |

## 未改动的 `0.4.0`（第三方依赖，按要求保留）

`package-lock.json` 中仍存在以下 `0.4.0`，均为依赖自身版本或 engine 约束，未触碰：

- 第 536、537、920 行：`@malept/flatpak-bundler`（`0.4.0` / `^0.4.0`）
- 第 1155、1156、2693 行：`asynckit`（`0.4.0` / `^0.4.0`）
- 第 1994、4271 行：`"node": ">=0.4.0"`
- 第 4253 行：`"node": ">=10.4.0"`

## 验证

- 四个 JSON 文件均可正常解析，版本读取结果：
  - `package.json` → `0.5.0`
  - `package-lock.json` → `0.5.0`，`packages[""].version` = `0.5.0`
  - `frontend/package.json` → `0.5.0`
  - `frontend/package-lock.json` → `0.5.0`，`packages[""].version` = `0.5.0`
- `git diff -U0` 确认上述 6 处版本行按预期变化，`backend/app.py` 仅 `version=` 一行变化。
- 未运行 `pytest` / 前端构建：本次无代码逻辑改动，仅版本字符串。
- 工作区中其他未提交的业务代码改动为本轮之前已存在，本次未涉及。

## 后续（需人工执行，本轮未做）

```bash
git add package.json package-lock.json frontend/package.json frontend/package-lock.json backend/app.py
git commit -m "v0.5.0：版本号更新"
git tag v0.5
git push && git push --tags
```

打包 DMG 时按既有流程执行 `npm run dist:mac`。
