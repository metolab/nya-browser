# nya-browser Python SDK

用 Python 管理 Nya Browser 的会话、代理、分组、文件和 Passkey，并通过 CDP 或服务端轻量诊断接口控制与排查会话浏览器。浏览器自动化框架交给你自己选择：Patchright / Playwright / Puppeteer / browser-use / 原始 CDP 都可以。

## 安装

```bash
pip install "nya-browser[patchright] @ git+https://github.com/metolab/nya-browser#subdirectory=sdk/python"
# 或者用原版 Playwright
pip install "nya-browser[playwright] @ git+https://github.com/metolab/nya-browser#subdirectory=sdk/python"
```

连接已有浏览器不需要 `playwright install`。

## 认证与配置

在网页右下角菜单（或管理后台左下角）打开 **API Keys** 创建 Key。Key 的权限和创建它的账号完全一样：

- 普通用户：列出、启动被授权的会话，开关自己的窗口，文件、诊断、Passkey 和 CDP 控制。
- 管理员：以上全部，加上创建/编辑/删除/停止会话，查看日志、备份导出导入，管理代理和分组。

配置加载优先级：**构造参数 / 命令行参数 > 环境变量 > 配置文件**（默认读取 `~/.config/nya-browser/env`）：

```bash
export NYA_BASE_URL=https://example.com/nya-browser   # 含 BASE_PATH
export NYA_API_KEY=nya_xxxxxxxxxx_...
```

也可以显式传入 `env_file`、代理和重试参数（幂等 `GET` 在网络瞬断 / 502 / 503 / 504 时默认自动退避重试 2 次）：

```python
from nya import Nya

nya = Nya(
    env_file="./api.env",
    timeout=60.0,
    max_retries=2,
    proxy="socks5://127.0.0.1:6153",   # 可选；使用 SOCKS5 需安装 nya-browser[socks]
    trust_env=False,                   # 可选；忽略系统 HTTP_PROXY/HTTPS_PROXY 直连内网
)
```

## 快速开始

```python
from nya import Nya

with Nya() as nya:
    proxy = nya.proxies.create(
        name="us-1", type="socks5", host="1.2.3.4", port=1080, username="u", password="p"
    )
    print(nya.proxies.test(proxy.id).exit_ip)

    # 不保存直接探测代理，可选验证目标站点连通性（不污染代理 lastTest）
    probe = nya.proxies.probe(
        type="socks5", host="5.6.7.8", port=1080, timeout_ms=8000, target_url="https://example.com"
    )
    print(probe.ok, probe.target.status)

    s = nya.sessions.create(
        name="shop-01",
        proxy_id=proxy.id,
        timezone="America/New_York",
        chrome_language="en-US",
    )

    with s.browser() as context:      # 自动启动会话，优先用 Patchright
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://example.com")
        print(page.title())
```

### 查询与定位会话

```python
# 按 id 或精确名称解析会话（不存在抛 NotFoundError，重名抛 ConflictError）
s = nya.sessions.resolve("shop-01")

# 服务端按条件过滤（不再本地拉全量遍历）
running = nya.sessions.list(search="shop", running=True, redact=True)
s = nya.sessions.get("SESSION_ID", redact=True)

# 统一、不含明文密码的代理摘要（屏蔽 none / saved / custom 差异）
ps = s.proxy_summary
print(ps.kind, ps.type, ps.host, ps.port, ps.last_test)
```

所有核心模型（`Session`、`Proxy`、`ProxySummary`、`ProxyTestResult`、`ProxyTargetResult`、`WebAuthnStatus`、`PasskeyWaitResult`、`RuntimeInfo`、`Window`、`Tab`、`PageSummary`、`CdpClientInfo`、`Passkey`、`PasskeyEvent`）均提供显式类型属性，可选字段缺失返回 `None`；`Record.get("custom_proxy")` 也支持 `snake_case` 自动映射并递归包装嵌套字典和列表。

嵌套分组路径辅助：

```python
folder = nya.groups.ensure_path("google/mi-3m")   # 逐层查找或创建
print(nya.groups.path_of(folder.id))              # "google/mi-3m"
```

### 创建会话的选项

- `timezone` / `chrome_language`：默认 `Asia/Shanghai`、`zh-CN`，不随代理出口变化。
- `gpu_profile`、`hardware_concurrency`、`device_memory`：不传就由服务端按显卡档位和常见占比一起随机搭配；只传其中一部分时，其余按已传的值搭配。
  - `gpu_profile`：`native`（真实显卡，不伪装），或 `gtx-1050-ti`、`gtx-1060`、`gtx-1650`、`gtx-1660-super`、`rtx-2060`、`rtx-3060`、`rtx-3070`、`rtx-4060`、`rtx-4070`、`rtx-4090` 等 NVIDIA 桌面卡。
  - `hardware_concurrency`：2/4/6/8/10/12/16/20/24/32；`device_memory`：2/4/8/16/32（GB）。
- `os`：`windows`（默认）/ `linux`；`windows_release`：`win11`（默认）/ `win10`。

`s.browser()` 给出的是会话自己的持久 context（Cookie、登录态都在里面），同时在管理器实例上暴露 `.endpoint` 与 `.browser`。**不要** 调 `browser.new_context()`，那会得到一个不带会话数据的临时 context。

### 自己管理 Playwright

```python
from patchright.sync_api import sync_playwright

with sync_playwright() as pw:
    context = s.connect(pw)           # 等价于 connect_over_cdp(ws_url, headers=...)
    ...
```

### 异步

`AsyncNya` 与 `AsyncSession` 和同步 API 一一对应，且拥有独立的异步类型签名（支持 `mypy` / `pyright` 完整静态检查）：

```python
import asyncio
from nya import AsyncNya

async def main():
    async with AsyncNya() as nya:
        s = await nya.sessions.resolve("shop-01")
        async with s.browser() as context:
            page = context.pages[0]
            await page.goto("https://example.com")

asyncio.run(main())
```

## 轻量页面诊断与 CDP 连接管理（无需启动 Playwright）

服务端复用内部常驻浏览器 CDP 连接，不消耗外部 8 个并发 CDP 名额：

```python
# 列出标签页（纯本地 /json/list，零 JS 注入）
for tab in s.tabs():
    print(tab.target_id, tab.active, tab.url, tab.title)

# 服务端截屏（支持 source="cdp" 默认、source="x11" 或 source="auto"/fallback_x11=True 自动兜底）
png = s.screenshot(save_to="./snap.png", fallback_x11=True)
x11_png = s.screenshot(source="x11", save_to="./desktop.png")

# 轻量页面摘要（URL、标题、可见文本、可见交互元素）
summary = s.page_summary(max_text=2000, max_elements=30)
print(summary.url, summary.title, summary.ready_state)

# 查看 / 清理僵尸 CDP 连接
for c in s.cdp_clients():
    print(c.id, c.actor_username, c.target, c.last_activity_at)
s.kick_all_cdp_clients()
```

## 其他框架与本地转发

```python
ep = s.ensure_running()      # 未运行就启动，并等到 CDP 可连
ep.ws_url                    # wss://host/ws/cdp/<id>
ep.headers                   # {"Authorization": "Bearer nya_..."}
ep.ws_url_with_token         # 不支持自定义请求头的工具用这个
ep.http_url                  # Chrome 兼容的 /json/version、/json/list
```

- Puppeteer：`puppeteer.connect({ browserWSEndpoint: ws_url, headers })`
- browser-use 等只收一个 URL 的库：`cdp_url=ep.ws_url_with_token`
- 原始 CDP：

```python
from nya.cdp import CdpClient

async with CdpClient.connect(ep) as cdp:
    targets = await cdp.send("Target.getTargets")
```

只认 `http://127.0.0.1:9222` 的工具（Selenium `debuggerAddress`、chrome-devtools-mcp `--browserUrl`、`chrome://inspect`）可以用本地转发（仅绑定 `127.0.0.1`）：

```bash
nya-browser cdp-forward shop-01 --port 9222 --start
```

## 会话的其他操作

```python
s.update(home_url="https://example.com", idle_timeout_minutes=0)
s.set_proxy(other_proxy.id)          # 运行中就地切换，不重启浏览器
s.set_proxy(custom="socks5://u:p@5.6.7.8:1080")   # 只属于这个会话的临时代理
s.set_proxy(custom={"type": "ss", "host": "5.6.7.8", "port": 8388, "password": "p",
                    "extra": {"method": "aes-256-gcm"}, "via_proxy_id": front.id})
res = s.test_proxy(timeout_ms=10000, target_url="https://example.com")
s.regenerate_fingerprint()
s.restart()                           # 返回 RuntimeInfo 并同步刷新 s.runtime
s.stop()

s.resize_display(1920, 1080)          # 调整桌面分辨率并最大化 Chrome
s.logs("chrome", tail=200)            # 查看会话进程日志（管理员）

s.files.upload(["./a.png"], dir=".")
s.files.list(".")
s.files.downloads()                   # 浏览器下载记录
s.files.download("report.pdf", "./out/")

s.type_text("hello")                  # 系统级键盘输入，不经过 CDP
s.set_clipboard("text")
s.set_clipboard_image("./a.png")
s.set_clipboard_files(["a.png"])
s.windows.list()

archive = s.export("./backups/")      # 导出会话归档（管理员）
restored = nya.sessions.import_(archive)
```

浏览器里的下载会落到会话文件夹，用 `s.files` 取回；Playwright 的 `download.save_as()` 在远程连接下不可用。网页上传文件请用 `set_input_files` 的内存文件形式（`{"name", "mimeType", "buffer"}`）。

## 通行密钥（Passkey）

服务端给会话的每个标签页挂一个虚拟平台认证器，网页创建的通行密钥会立刻存进服务端（包括私钥）。客户端断开、浏览器重启都不会丢失；人在网页 VNC 里手动登录也能直接用。

```python
s = nya.sessions.create("acct-1", webauthn={"enabled": True})   # 或对已有会话 s.webauthn.enable()
# 运行中 enable() 会同步等待所有已打开的标签页完成武装

# 注册：在 with 块里触发，退出时等到对应事件
with s.passkeys.expect("added", rp_id="aliyun.com") as ev:
    page.click("text=创建通行密钥")
cred = ev.value.passkey.to_dict()     # rpId、credentialId、userHandle、privateKey(PKCS#8)、signCount……

# 登录：凭据已在会话里，直接操作页面；需要确认时等 asserted
with s.passkeys.expect("asserted", rp_id="aliyun.com"):
    page.click("text=通行密钥登录")

# 迁移到另一个会话（或从自己的库恢复）
other.passkeys.import_(cred)

s.passkeys.list(status="active")      # 全部凭据，含私钥；不传 status 时包含 replaced / deleted_by_rp
s.passkeys.delete(cred["id"])
# 服务端按 kind / rp_id / order 过滤事件，每条事件均附带 origin 和 url
s.passkeys.events(after=0, kind="added,asserted", rp_id="aliyun.com", order="desc")
```

- 开启后页面里 `isUserVerifyingPlatformAuthenticatorAvailable()` 返回 true，属于指纹面变化，所以默认关闭。开启前已加载的旧页面可能已缓存旧状态，需刷新页面网站才会显示通行密钥入口。
- 开启后，CDP 连接里的 `WebAuthn.enable` / `disable` 会被忽略，其他 `WebAuthn.*` 命令会返回错误，请改用上面的接口。

## 命令行工具（`nya-browser`）

安装 SDK 后自带 `nya-browser` CLI，默认读取环境变量或 `~/.config/nya-browser/env`（全局参数 `--env-file`、`--proxy`、`--no-trust-env`、`--insecure`、`--timeout`、`--json` 可放在子命令之前或之后）：

```bash
nya-browser --version
nya-browser [--env-file FILE] sessions [--search Q] [--group ID] [--running|--stopped] [--json]
nya-browser start <id-or-name> [--url URL]
nya-browser stop <id-or-name>
nya-browser restart <id-or-name> [--url URL]

nya-browser tabs <id-or-name>
nya-browser screenshot <id-or-name> -o snap.png [--source cdp|x11|auto] [--fallback-x11] [--format png|jpeg|webp] [--full-page]
nya-browser summary <id-or-name> [--max-text 4000] [--max-elements 50]
nya-browser logs <id-or-name> [--file chrome|x11vnc|openbox|xvfb] [--tail 200]
nya-browser display <id-or-name> 1920 1080

nya-browser cdp-url <id-or-name> [--start] [--with-token]
nya-browser cdp-forward <id-or-name> --port 9222 --start
nya-browser cdp-clients <id-or-name> [--kick ID | --kick-all]

nya-browser proxy ls [--search Q]
nya-browser proxy set <id-or-name> [<proxy_id> | --custom URI_OR_JSON | --direct]
nya-browser proxy test <id-or-name> [--target-url https://example.com] [--timeout-ms 10000]

nya-browser webauthn status <id-or-name>
nya-browser webauthn enable <id-or-name> [--provider google|apple|windows|1password|yubikey]
nya-browser webauthn disable <id-or-name>

nya-browser files ls <id-or-name> [path]
nya-browser files upload <id-or-name> <file>... [--dir .]
nya-browser files download <id-or-name> <remote_path> [-o DEST]

nya-browser notepad get <id-or-name> [--mask]
nya-browser notepad set <id-or-name> "notes..."    # 或 --stdin

nya-browser passkeys ls <id-or-name> [--rp-id example.com] [--status active]
nya-browser passkeys events <id-or-name> [--kind added,asserted] [--rp-id example.com]
```

## 行为说明

- 一个会话就是一个 Chrome，CDP 能看到这个会话的所有窗口，人和 Agent 可以同时操作。
- `browser.close()` / `Browser.close` 只断开当前连接，不会关闭会话浏览器；停止会话请用 `s.stop()`。
- 改写身份的覆盖命令会被网关吞掉（直接返回成功）：UA、平台、语言、时区、CPU 核数、设备尺寸、触摸模拟、`navigator.webdriver`，以及改变窗口尺寸的 `Browser.setWindowBounds`。所以 `new_context(viewport=..., locale=..., timezone_id=..., user_agent=...)` 这些参数不生效，页面尺寸以会话窗口为准。
- 会话停止、浏览器重启或连接被踢出时，CDP 连接会被关闭（关闭码 `4001` `session_stopped` / `4002` `browser_closed` / `4003` `kicked`），重新 `connect` 即可。
- CDP 连接计入活跃状态，Agent 连着时不会触发空闲自动停止（服务端可配置 `NYA_CDP_IDLE_TIMEOUT_MINUTES` 自动清理长期无消息的僵尸连接）。
- 每个会话最多 8 个并发 CDP 连接。

## 错误

全部继承 `nya.NyaError`（带 `status`、`code`）：`NyaTransportError`、`NyaTimeoutError`、`AuthenticationError`(401)、`PermissionDeniedError`(403)、`NotFoundError`(404)、`ConflictError`(409，其中 `SessionNotRunningError`)、`RateLimitError`(429，其中 `CdpClientLimitError`)、`ServiceUnavailableError`(502/503)、`SessionStoppedError`。
