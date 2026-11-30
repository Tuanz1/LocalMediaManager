// Electron 主进程：FastAPI sidecar 的宿主。
// 职责：挑空闲端口 → 拉起 sidecar（打包二进制 / 开发态 uvicorn）→ 健康检查 → 开窗口。
// 退出时负责回收 sidecar 进程，避免留下孤儿 uvicorn。
const { app, BrowserWindow, Menu, shell, dialog } = require('electron')
const { spawn } = require('child_process')
const net = require('net')
const fs = require('fs')
const path = require('path')
const http = require('http')

const APP_NAME = 'Emby Media Manager'
const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
}

let win = null
let sidecar = null
let sidecarPort = 0
let quitting = false
let restartTimer = null
let restarts = 0
const MAX_RESTARTS = 3
const RESTART_BASE_DELAY_MS = 600
const STABLE_WINDOW_MS = 30000

// ---- 端口：让系统挑一个空闲端口 ----
function pickFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.unref()
    srv.on('error', reject)
    srv.listen(0, '127.0.0.1', () => {
      const port = srv.address().port
      srv.close(() => resolve(port))
    })
  })
}

// ---- sidecar 命令解析 ----
// 打包态：resources/backend/emby-backend（PyInstaller 产物）
// 开发态：python3 -m uvicorn（仓库 backend 目录）
function resolveSidecar(port) {
  const env = {
    ...process.env,
    EMBY_PORT: String(port),
    // 沙箱/终端注入的 Python 钩子会干扰 uvicorn，这里统一清掉
    PYTHONPATH: '',
    PYTHONSTARTUP: '',
    PYTHONHOME: '',
  }

  if (app.isPackaged) {
    // PyInstaller onedir 产物：resources/backend/emby-backend/ 目录 + 目录内同名可执行文件
    const bin = path.join(process.resourcesPath, 'backend', 'emby-backend', 'emby-backend')
    if (!fs.existsSync(bin)) {
      throw new Error(`sidecar 缺失：${bin}（请先运行 npm run build:sidecar）`)
    }
    env.EMBY_FRONTEND_DIST = path.join(process.resourcesPath, 'frontend-dist')
    // 首次启动把捆绑的 ffprobe 复制到数据目录（config.py 约定的捆绑路径）
    try {
      const src = path.join(process.resourcesPath, 'backend', 'ffprobe')
      const dataDir = path.join(app.getPath('home'), '.emby-media-manager', 'bin')
      if (fs.existsSync(src) && !fs.existsSync(path.join(dataDir, 'ffprobe'))) {
        fs.mkdirSync(dataDir, { recursive: true })
        fs.copyFileSync(src, path.join(dataDir, 'ffprobe'))
        fs.chmodSync(path.join(dataDir, 'ffprobe'), 0o755)
      }
    } catch (_) { /* 复制失败不致命，回退系统 PATH */ }
    return { cmd: bin, args: [], cwd: path.dirname(bin), env }
  }

  const backendDir = path.join(app.getAppPath(), 'backend')
  env.EMBY_PORT = String(port)
  return {
    cmd: 'python3',
    args: ['-m', 'uvicorn', 'app:app', '--host', '127.0.0.1',
           '--port', String(port), '--timeout-keep-alive', '75'],
    cwd: backendDir,
    env,
  }
}

function startSidecar(port) {
  const { cmd, args, cwd, env } = resolveSidecar(port)
  const child = spawn(cmd, args, { cwd, env, stdio: ['ignore', 'pipe', 'pipe'] })
  sidecar = child
  const tag = `[sidecar]`
  child.stdout.on('data', (d) => process.stdout.write(`${tag} ${d}`))
  child.stderr.on('data', (d) => process.stderr.write(`${tag} ${d}`))
  child.on('exit', (code, signal) => {
    // 旧进程迟到退出时不要把它当成当前 sidecar 的崩溃。
    if (sidecar !== child || quitting) return
    sidecar = null
    handleSidecarExit(code, signal)
  })
  return child
}

function clearRestartTimer() {
  if (restartTimer) {
    clearTimeout(restartTimer)
    restartTimer = null
  }
}

// sidecar 意外退出：有界自动重启 + 退避；连续稳定一段时间后才清零计数。
function handleSidecarExit(code, signal) {
  if (quitting) return
  if (restarts >= MAX_RESTARTS) {
    dialog.showErrorBox(
      APP_NAME,
      `后端服务连续退出 ${restarts} 次（code=${code || signal}），已停止自动重启。请重新启动应用。`
    )
    app.quit()
    return
  }
  restarts += 1
  const delay = RESTART_BASE_DELAY_MS * restarts
  console.warn(`[sidecar] unexpected exit code=${code} signal=${signal || '-'}; restart ${restarts}/${MAX_RESTARTS} in ${delay}ms`)
  clearRestartTimer()
  restartTimer = setTimeout(async () => {
    restartTimer = null
    if (quitting) return
    try {
      startSidecar(sidecarPort)
      const ok = await ensureHealthy(sidecarPort, 20000)
      if (!ok) throw new Error('自动重启后健康检查失败')
      if (win && !win.isDestroyed()) win.loadURL(`http://127.0.0.1:${sidecarPort}/`)
      // 稳定运行一段时间才视为恢复，避免崩溃循环把计数反复清零。
      setTimeout(() => {
        if (sidecar && !quitting) {
          restarts = 0
          console.info('[sidecar] stable after restart; counter reset')
        }
      }, STABLE_WINDOW_MS)
    } catch (err) {
      if (!quitting) {
        dialog.showErrorBox(APP_NAME, `后端服务自动重启失败：${err.message}`)
        app.quit()
      }
    }
  }, delay)
}

function stopSidecar() {
  clearRestartTimer()
  if (!sidecar) return
  const p = sidecar
  sidecar = null
  try { p.kill('SIGTERM') } catch (_) {}
  // uvicorn 通常 1s 内退出；兜底强杀
  setTimeout(() => { try { p.kill('SIGKILL') } catch (_) {} }, 3000)
}

// ---- 健康检查：直到 /api/settings 返回 200 才开窗 ----
function pingHealthy(port) {
  return new Promise((resolve) => {
    const req = http.get({ host: '127.0.0.1', port, path: '/api/settings', timeout: 1500 }, (res) => {
      res.resume()
      resolve(res.statusCode === 200)
    })
    req.on('error', () => resolve(false))
    req.on('timeout', () => { req.destroy(); resolve(false) })
  })
}

// 崩溃重启期间 sidecar 会短暂为空，此时继续轮询而不是立刻判失败。
async function ensureHealthy(port, timeoutMs = 30000) {
  const started = Date.now()
  while (!quitting && Date.now() - started <= timeoutMs) {
    if (await pingHealthy(port)) return true
    if (!sidecar && !restartTimer) return false
    await new Promise((r) => setTimeout(r, 300))
  }
  return false
}

// ---- 原生菜单：macOS 惯例 ----
function buildMenu() {
  const template = [
    {
      label: APP_NAME,
      submenu: [
        { role: 'about', label: `关于 ${APP_NAME}` },
        { type: 'separator' },
        {
          label: '打开数据目录',
          click: () => shell.openPath(path.join(app.getPath('home'), '.emby-media-manager')),
        },
        { type: 'separator' },
        { role: 'hide' }, { role: 'hideOthers' }, { role: 'unhide' },
        { type: 'separator' },
        { role: 'quit', label: `退出 ${APP_NAME}` },
      ],
    },
    {
      label: '编辑',
      submenu: [
        { role: 'undo' }, { role: 'redo' }, { type: 'separator' },
        { role: 'cut' }, { role: 'copy' }, { role: 'paste' },
        { role: 'selectAll' },
      ],
    },
    {
      label: '显示',
      submenu: [
        { role: 'reload' }, { role: 'forceReload' }, { role: 'toggleDevTools' },
        { type: 'separator' },
        { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' },
        { type: 'separator' },
        { role: 'togglefullscreen' },
      ],
    },
    { role: 'windowMenu' },
  ]
  Menu.setApplicationMenu(Menu.buildFromTemplate(template))
}

function createWindow() {
  win = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 820,
    minHeight: 560,
    show: false,
    title: APP_NAME,
    backgroundColor: '#12141a',
    titleBarStyle: 'hiddenInset',   // 原生红绿灯内嵌，前端补拖拽区
    trafficLightPosition: { x: 14, y: 14 },
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  win.once('ready-to-show', () => win.show())
  win.on('closed', () => { win = null })
  win.loadURL(`http://127.0.0.1:${sidecarPort}/`)
  // 调试用：EMM_CAPTURE=<路径> 时，加载完成后把窗口内容截图保存并退出。
  // 用于无屏幕录制权限的环境下做视觉回归（窗口自身渲染，不经系统截屏）。
  if (process.env.EMM_CAPTURE) {
    win.webContents.once('did-finish-load', async () => {
      try {
        await new Promise((r) => setTimeout(r, 2500))  // 等首屏数据与图片
        const img = await win.webContents.capturePage()
        fs.writeFileSync(process.env.EMM_CAPTURE, img.toPNG())
        console.log('[capture] saved:', process.env.EMM_CAPTURE)
      } catch (e) {
        console.error('[capture] failed:', e.message)
      }
      app.quit()
    })
  }
  // 外链走系统浏览器，不在应用内跳走
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url) && !url.startsWith(`http://127.0.0.1:${sidecarPort}`)) {
      shell.openExternal(url)
      return { action: 'deny' }
    }
    return { action: 'allow' }
  })
}

app.on('second-instance', () => {
  if (win) { if (win.isMinimized()) win.restore(); win.focus() }
})

app.whenReady().then(async () => {
  try {
    // 开发态 Dock 图标：打包后由 .app 自带 icns，无需设置
    if (!app.isPackaged && process.platform === 'darwin') {
      const iconPath = path.join(__dirname, 'build', 'icon.icns')
      if (fs.existsSync(iconPath)) {
        try { app.dock?.setIcon(iconPath) } catch (_) {}
      }
    }
    sidecarPort = await pickFreePort()
    startSidecar(sidecarPort)
    if (!(await ensureHealthy(sidecarPort))) throw new Error('sidecar 启动超时')
    buildMenu()
    createWindow()
  } catch (err) {
    dialog.showErrorBox(APP_NAME, `启动失败：${err.message}`)
    app.quit()
  }

  app.on('activate', () => { if (!win) createWindow() })
})

// macOS 惯例：关窗不退出，Dock 点图标恢复
app.on('window-all-closed', () => { /* 保持运行 */ })

app.on('before-quit', () => {
  quitting = true
  stopSidecar()
})

app.on('quit', () => { quitting = true; stopSidecar() })
process.on('exit', () => { if (sidecar) { try { sidecar.kill('SIGKILL') } catch (_) {} } })
