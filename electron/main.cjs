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
  sidecar = spawn(cmd, args, { cwd, env, stdio: ['ignore', 'pipe', 'pipe'] })
  const tag = `[sidecar]`
  sidecar.stdout.on('data', (d) => process.stdout.write(`${tag} ${d}`))
  sidecar.stderr.on('data', (d) => process.stderr.write(`${tag} ${d}`))
  sidecar.on('exit', (code) => {
    sidecar = null
    if (!quitting) {
      dialog.showErrorBox(APP_NAME, `后端服务意外退出（code=${code}），应用即将关闭。`)
      app.quit()
    }
  })
}

function stopSidecar() {
  if (!sidecar) return
  const p = sidecar
  sidecar = null
  try { p.kill('SIGTERM') } catch (_) {}
  // uvicorn 通常 1s 内退出；兜底强杀
  setTimeout(() => { try { p.kill('SIGKILL') } catch (_) {} }, 3000)
}

// ---- 健康检查：直到 /api/settings 返回 200 才开窗 ----
function waitHealthy(port, timeoutMs = 30000) {
  const started = Date.now()
  return new Promise((resolve, reject) => {
    const tick = () => {
      const req = http.get({ host: '127.0.0.1', port, path: '/api/settings', timeout: 1500 }, (res) => {
        res.resume()
        if (res.statusCode === 200) return resolve()
        retry()
      })
      req.on('error', retry)
      req.on('timeout', () => { req.destroy(); retry() })
    }
    const retry = () => {
      if (Date.now() - started > timeoutMs) return reject(new Error('sidecar 启动超时'))
      setTimeout(tick, 300)
    }
    tick()
  })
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
    await waitHealthy(sidecarPort)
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
