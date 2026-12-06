# MT5 AU QQ

项目提供一个本地 Web 页面，用于管理 TradingView 黄金策略警报、接收策略 webhook，并通过本机 MetaTrader 5 模拟账户执行交易。后端使用 Python/FastAPI，前端使用原生 HTML、CSS 和 JavaScript。

## 功能

- 输入 1～20 个价格创建警报，支持空格、回车、逗号和分号等分隔符
- 自动替换 `payload.json` 中对应的二十组价格和开关
- 创建时自动把 Pine 策略开始时间更新到当前 K 线
- 只展示名称以 `MT5_AU::GOLD_PRICE::` 开头的警报
- 删除前在服务端确认警报属于本项目
- 使用请求 UUID 防止相同创建请求被重复执行
- 接收 TradingView 策略 webhook，并根据仓位变化识别开多、开空、平多、平空
- SQLite 持久化信号、执行状态和 MT5 订单
- 每个 MT5 客户端使用独立执行进程，账户内串行执行交易，支持两个客户端接收同一信号
- 支持通过共用配置限制为模拟账户，使用固定手数和独立 magic number
- 页面展示 MT5 状态、模板中的 webhook URL、各客户端独立交易开关和手动测试按钮，交易开关状态会持久化
- 显示 MT5 返回的完整账户模式（Demo、Contest/考核、Real 技术模式）及服务器和脱敏账号
- 交易统计支持自定义起止日期、近 7 / 30 天快捷选择和客户端筛选，显示累计 / 每日净收益、止盈止损数量及最近平仓成交

### 交易统计口径

页面时间、起止日期和每日交易统计按浏览器时区计算。统计包含起止当天，单次最多查询 366 天，首次访问默认近 7 天。修改日期后点击“应用”或按 Enter；已成功应用的日期区间和客户端筛选会保存在当前浏览器中，刷新或重新打开页面后自动恢复。切换客户端会自动应用；已保存的客户端不再配置时回到“全部客户端”。“刷新全部”刷新已应用的区间和客户端。超过 30 天时，图表会按连续日期分组显示，汇总数仍包含区间内全部记录。直接调用统计接口时，可传入 IANA 时区名称作为 `time_zone` 参数，缺省为 `Asia/Shanghai`。

止损信号使用 `alertMessage == "__STOPLOSS"` 分类，其余平仓信号计为止盈。只统计成功执行的平仓信号；全部客户端按原始信号去重，单客户端按该客户端成功执行的时间统计。清除信号列表不会删除这些统计记录。止盈占比表示信号分类比例，不等于实际盈利胜率。

收益读取各客户端当前登录账户中、匹配配置品种及 magic number 的 MT5 平仓成交历史，包含平仓手续费、费用和隔夜利息，并按平仓手数分摊对应持仓的开仓手续费及费用。最近成交原因优先识别券商止损，再通过成交订单号匹配本地止损信号，其余按止盈显示；不会按收益正负推断原因。各账户币种相同时才合并收益，币种不同时显示分币种小计，并可按客户端查看曲线。任一目标终端历史读取失败时，合计收益显示为不可用，信号统计仍可查看。

## 安装和运行

### TradingView 图表同步扩展

前端入口默认开启。扩展配对和网页管理授权分别保存：扩展配对只需首次完成；公网网页首次填写管理密钥后，会保存 HttpOnly 管理会话（30 天，访问页面时续期），刷新、重新打开和后端重启后自动恢复，无需重新生成配对码或反复填写密钥。浏览器和目标图表选择也会保留；目标的页面、脚本、品种或周期变化时需要重新选择。网页发现已连接扩展但图表列表为空时会自动读取图表，不会自动重放写入。

程序通过 WebSocket 向已配对的 Chrome 扩展发送参数。扩展在原来的 TradingView 标签页操作，不创建新的浏览器资料目录，因此沿用该 Chrome 的登录状态。图表预览位于创建区域底部，默认收起为一行并显示连接状态；收起不会断开连接或清除选择。展开后可“预览当前输入”；已有警报的入口位于该行的“更多 → 同步到图表”。

1. 更新并启动后端，在服务器本机打开 `http://localhost`，展开“TradingView 图表预览 → 扩展安装与配对”。
2. 下载扩展 ZIP 并解压到固定位置；也可直接使用仓库中的 `browser-extension` 文件夹。
3. 在保留原登录状态的 Chrome 中打开 `chrome://extensions`，开启开发者模式，点击“加载已解压的扩展程序”，选择该文件夹。更新代码后在这里点击扩展的重新加载按钮。
4. 在程序网页生成配对码，在扩展弹窗填写后端地址（默认 `http://127.0.0.1`）、浏览器名称和配对码。配对码 2 分钟有效且仅能使用一次；后续会自动连接，不需要每次允许远程调试。
5. 在 TradingView 打开“黄金价格策略”，回到程序网页选择浏览器，点击“读取图表”，明确选择标签页、图表和策略实例，再选择任一同步入口并确认。

同步要求**脚本 ID、Pine 脚本修订版本、完整品种（含数据源）和图表周期均一致**。例如 `FX:XAUUSD` 与 `FOREXCOM:XAUUSD` 会被视为不同品种。扩展不会自动切换品种或周期，也不会将不同版本的输入强行套用。页面会展示实际脚本版本和 ID。切换图表、刷新 TradingView 或更新脚本后，应重新读取图表。

同步会替换该实例的全部 `in_*` 策略输入，包含价格、方向、开始时间、有效 K 线数、信号、价格距离及模板内其他输入（包括策略仓位参数）。最多支持 20 个价格，未使用的位置会关闭并清零。当前输入使用同步时当前 K 线的开始时间；已有警报使用创建时保存的完整快照，保留原开始时间和到期时间。历史记录缺少快照时，只有 TradingView 返回完整原始条件才可回放，不能用当前默认配置补出历史参数。

成功表示扩展已经对同一图表实例完成参数回读且与请求一致；图表计算可能稍后完成。**图表修改不会更新已创建的 TradingView 警报**，警报继续使用其服务器快照（[TradingView 说明](https://www.tradingview.com/support/solutions/43000481368-strategy-alerts/)）。预览本身不会创建、删除警报或调用 MT5 下单接口。

扩展使用的网站图表接口属于 TradingView 网页内部接口，不保证长期兼容。接口、价格字段映射或版本不兼容时会拒绝写入；写入后回读不一致、断线或后端重启会明确显示失败或结果未确认，不会自动重发。任务按请求 UUID 去重，页面刷新后可查询原任务结果。配对、扩展凭据摘要和任务状态保存在现有 SQLite 数据库中；请勿复制含配对凭据的 Chrome 扩展存储到其他浏览器。

服务器本机的 localhost 页面自动取得管理会话。需要从远程程序网页管理时，在后端 `.env` 配置长随机 `BROWSER_SYNC_ADMIN_TOKEN`，重启后在“远程页面管理密钥”中填写一次即可。管理密钥不会写入 localStorage；Cookie 按来源签名，HTTPS 下带 Secure 标记，并使用 HttpOnly 和 SameSite=Strict。清除站点 Cookie、退出网页授权、会话到期或更换管理密钥后，需要重新授权网页；这些操作不会撤销扩展配对。配对后扩展凭据只保存在扩展自己的存储中。远程扩展连接要求 HTTPS/WSS，远程管理网页也应使用 HTTPS。可在网页撤销所选浏览器；扩展弹窗的“断开配对”只删除该浏览器本机凭据。

测试命令：`python -m pytest -q` 和 `node --test tests/*.cjs`。可选的完整链路检查：安装 `playwright` 后运行 `python scripts/check_browser_sync.py`，使用本机 Edge 的全新临时资料目录、模拟 TradingView 页面和测试数据库，验证真实 MV3 扩展配对、WebSocket、两种同步、回读、页面跳转保护及桌面/手机布局；不连接真实 MT5 或使用真实登录凭据。该检查不能替代实际 TradingView 网页接口的最终验证。

建议使用虚拟环境：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Windows 上的上海时区数据由 `tzdata` 提供，已包含在依赖清单中。更新项目后，请用启动程序所用的 Python 重新运行 `python -m pip install -r requirements.txt`。如果启动时报 `No module named 'tzdata'` 或 `No time zone found with key Asia/Shanghai`，先在同一 Python 环境执行 `python -m pip install tzdata`，然后重启程序。`启动程序.cmd` 优先使用项目 `.venv`，其次使用 `py -3`，最后使用 `python`；安装依赖时也应使用对应解释器。

可在项目目录执行以下命令检查依赖，检查过程不会启动服务：

```powershell
.\启动程序.cmd --check
```

确认项目根目录存在有效的 `.tv-cookie` 和 `payload.json`，然后启动：

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop
```

浏览器打开 <http://127.0.0.1:8000>。API 文档位于 <http://127.0.0.1:8000/docs>。

Windows 启动时明确使用 `SelectorEventLoop`，避免默认 `ProactorEventLoop` 在接收连接遇到 `WinError 64` 时关闭监听端口、但 Python 进程仍然存活的问题。此启动参数需要 Uvicorn 0.36 或更新版本；`启动程序.cmd --check` 也会检查这项要求。MT5 使用的独立进程通过 `multiprocessing` 通信，不依赖 asyncio 子进程接口。Windows 的 Selector 循环最多支持 512 个 socket，适合当前管理页面和 webhook 的连接规模。

不要使用多个 Uvicorn worker。每个 MT5 客户端的操作在独立进程中串行执行，两个客户端可以独立处理信号。首次运行默认停止交易；在页面手动切换后，开关状态会保存到 SQLite 并在后续重启时恢复。

MT5 需要满足以下条件：

- Windows MT5 终端已经启动并登录模拟账户
- MT5 顶部“算法交易/Algo Trading”已经开启
- “工具 → 选项 → 智能交易系统”允许算法交易
- 券商提供的黄金品种名称与 `MT5_SYMBOL` 一致

## 配置

程序启动时会自动读取项目根目录的 `.env` 文件。首次配置可以复制示例：

```powershell
Copy-Item .env.example .env
```

修改 `.env` 后需要重启服务。系统/PowerShell 环境变量的优先级高于 `.env`，因此仍可临时覆盖某个配置。`.env` 已被 Git 忽略，不应提交账户或部署机的私有配置；`.env.example` 用于记录可配置项和默认示例。

可通过环境变量覆盖默认值：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TV_COOKIE_FILE` | 项目根目录 `.tv-cookie` | TradingView Cookie 文件 |
| `TV_PAYLOAD_FILE` | 项目根目录 `payload.json` | TradingView 警报模板 |
| `TV_ALERT_NAME_PREFIX` | `MT5_AU::GOLD_PRICE::` | 本项目警报名标识 |
| `TV_ORIGIN` | `https://cn.tradingview.com` | TradingView Origin/Referer |
| `TV_REQUEST_TIMEOUT_SECONDS` | `20` | TradingView 请求超时秒数 |
| `MANAGEMENT_ALLOWED_IPS` | 空 | 配置后，管理页面和 API 仅允许本机及列出的源 IP 访问。多个地址用逗号分隔 |
| `DATABASE_FILE` | `data/trading.db` | SQLite 数据文件 |
| `MT5_TERMINAL_PATH` | 自动识别当前终端 | MT5 terminal64.exe 路径 |
| `MT5_SYMBOL` | `XAUUSD` | MT5 黄金品种名称 |
| `MT5_VOLUME` | `0.01` | 各账户尚未保存配置时使用的默认开仓手数 |
| `MT5_MAGIC` | `26082301` | 本程序仓位标识 |
| `MT5_DEVIATION` | `20` | 下单允许偏差点数 |
| `MT5_DEMO_ONLY` | `false` | 是否只允许 MT5 技术类型为 Demo 的账户；Prop Firm 模拟资金账户如被标记为 Contest/Real，设为 `true` 后也会被拒绝 |
| `SIGNAL_MAX_AGE_SECONDS` | `180` | webhook 信号最大有效秒数 |
| `TRADING_ENABLED_AT_START` | `false` | 各客户端尚无已保存开关状态时的首次默认值 |

### Windows 双 MT5 客户端配置

准备两个安装在不同目录的 MT5 终端，分别登录对应账户并开启算法交易。在项目根目录 `.env` 中填写 **`terminal64.exe` 的完整路径**：

```dotenv
MT5_A_TERMINAL_PATH="C:\MT5-A\terminal64.exe"
MT5_B_TERMINAL_PATH="C:\MT5-B\terminal64.exe"

# 两个客户端共用以下交易参数。
MT5_SYMBOL=XAUUSD
MT5_VOLUME=0.01
MT5_MAGIC=26082301
MT5_DEVIATION=20
MT5_EMERGENCY_SL_DISTANCE=20
MT5_DEMO_ONLY=false
```

示例路径需替换为实际值。账号和服务器使用各终端当前登录的账户，不需要在 `.env` 中填写账号或密码。两个终端应分别登录对应账户。

支持直接粘贴 Windows“复制文件地址”得到的带双引号路径，也支持单引号、不加引号或正斜杠 `C:/MT5-A/terminal64.exe`。程序会自动恢复 `.env` 双引号解析产生的路径转义（例如 `\terminal64.exe` 中的 `\t`），无需手动更改斜杠或引号。此兼容处理同时适用于 `MT5_TERMINAL_PATH`、`MT5_A_TERMINAL_PATH` 和 `MT5_B_TERMINAL_PATH`。

两个路径均留空时继续使用原来的 `MT5_TERMINAL_PATH`（或自动检测）。仅填写 A 时使用一个明确指定的客户端；填写 B 时必须同时填写 A，且两个路径不能相同。程序路径按客户端区分，品种、默认手数、magic、允许偏差和模拟账户限制共用 `MT5_*` 配置；不读取 `MT5_A_VOLUME`、`MT5_B_SYMBOL` 等客户端专属环境变量。修改 `.env` 后需要重启服务。前端单独保存的账户手数优先于 `MT5_VOLUME`。

“MT5 交易控制”中的“兜底止损距离”由所有客户端共用，默认 **4**，按品种价格差计算（例如买入参考价 2700、距离 4，则提交 SL 2696），不是账户亏损金额。支持非负有限小数，0 表示关闭。点击保存后写入 SQLite，刷新或重启后保留，无需重启服务或重建 TradingView 警报。每次 Webhook、手动开仓或反手都会读取最新值，随开仓订单提交券商端 SL；已有持仓不自动修改。原 `MT5_EMERGENCY_SL_DISTANCE` 环境变量不再读取。券商拒绝止损参数时订单失败，不会取消止损重试；实际成交仍可能受滑点影响。

`MT5_SYMBOL` 同时用于校验 TradingView 信号品种和指定两个终端实际交易的品种，因此两个终端都需要提供相同名称的交易品种。

管理页面显示两个客户端的账户、连接、报价、持仓、手数和独立交易开关。每个客户端仅由自己的交易开关控制，互不影响，开关状态独立持久化。首次运行默认停止各客户端，启用时校验对应终端是否就绪。升级旧版时自动将原总开关与客户端开关共同决定的实际启停状态迁移到各客户端，之后不再读取旧总开关。手动操作可选择单个客户端或所有已启用客户端。

在每个客户端的“开仓手数”栏输入数值并点击“保存”，各账户配置独立写入 SQLite，刷新或重启后保留，无需重建 TradingView 警报。执行 Webhook 或手动开仓、反手时读取该账户最新保存的手数，已有持仓不变，平仓仍使用持仓实际手数。手数必须是大于 0 的有限数值，程序不设额外上限，旧 `MT5_MAX_VOLUME` 配置不再限制手数。终端可用时保存会校验品种最小/最大手数和步进，下单时再次校验。

`PUT /api/trading/clients/{client_id}/volume` 接收 `{"volume": 0.02}`，返回保存的手数。`GET /api/trading/status` 的各客户端状态返回当前生效的 `volume`。为兼容旧客户端保留的 `max_volume` 响应字段为 `null`，表示没有程序上限；品种实际限制来自 MT5 状态。

同一条 webhook 只保存一次原始信号，并为各客户端原子创建执行任务。重复 webhook 不会重复下单，订单记录包含 `client_id`，信号列表显示各客户端结果。A 成功、B 失败会显示“部分成功”，不会自动撤销 A 的交易，也不保证两边完全同时成交。

重启时仅恢复仍在等待且未过期的客户端任务；正在执行时服务中断、进程退出或调用超时的任务不会自动重试，需要核对终端订单和持仓。旧版尚未执行且没有客户端分配的任务会被阻止，避免升级后被意外广播。数据库表会自动增加所需字段，保留已有记录。

### 获取 TradingView Cookie

`.tv-cookie` 保存 TradingView 登录会话的 Cookie，后端通过它以当前账号的身份查询、创建和删除警报。接收 webhook 和连接 MT5 的流程本身不使用这个文件。

使用 Chrome 或 Edge 获取：

1. 在浏览器登录自己的 TradingView 账号，打开图表页面。
2. 按 `F12` 打开开发者工具，切换到 **Network（网络）**。
3. 刷新页面并打开警报列表，在网络请求中搜索 `list_alerts` 或 `pricealerts.tradingview.com`。如果没有找到，保持开发者工具打开，再次刷新页面或重新打开警报列表。
4. 选中对应请求，在 **Headers（标头）→ Request Headers（请求标头）** 中复制 `Cookie` 的完整值。不要复制响应标头中的 `Set-Cookie`。
5. 将复制的内容保存到项目根目录的 `.tv-cookie`，使用 UTF-8 纯文本，全部内容放在一行。确认文件名没有变成 `.tv-cookie.txt`。

文件格式示例（以下为占位内容，需替换为实际复制的完整 Cookie）：

```text
sessionid=实际值; sessionid_sign=实际值; 其他字段=实际值
```

程序要求内容包含 `sessionid=`，也接受带 `Cookie:` 前缀的内容。请复制完整 Cookie，不要只保留示例中的字段，也不要保存成 JSON。

保存后，在本地管理页面刷新警报列表即可验证。后端每次请求都会重新读取文件，因此更新 Cookie 后无需重启服务。如果提示 Cookie 失效，请重新登录 TradingView，按上述步骤获取并覆盖文件。

Cookie 相当于登录凭证，不要发送给他人。`.tv-cookie` 已加入 `.gitignore`，不能提交到版本库。如果 Cookie 曾经被提交或泄露，应立即退出 TradingView 会话并重新登录。

### 获取 TradingView 警报模板（payload.json）

`payload.json` 是创建 TradingView 策略警报的完整请求模板，包含策略标识 `pine_id`、策略版本 `pine_version`、输入参数、品种、周期、警报消息和 webhook 地址等。后端创建警报时会读取模板，自动替换 20 组价格及开关、开仓方向、有效 K 线数、开始时间、周期、警报名称和 webhook 地址；策略标识、版本、品种及其他设置仍取自模板。

项目已有一个模板，但其中的策略标识和版本对应具体的 TradingView 策略。使用自己的账号或更新策略后，建议重新获取：

1. 在 TradingView 的 Pine 编辑器中打开本项目的 `strategy.pine`，保存并添加到图表。
2. 选择需要的黄金品种，配置策略参数。警报消息中的 `{{ticker}}` 应与后端配置的 `MT5_SYMBOL` 对应。
3. 按 `F12` 打开开发者工具，切换到 **Network（网络）**，搜索 `create_alert`。
4. 在 TradingView 为该策略创建一条临时警报，选择策略订单成交触发方式。在消息栏填写本项目管理页面提供的“警报消息 JSON”；若模板缺失导致页面无法读取消息，可使用下方 JSON。填写 TradingView 可访问的 webhook 地址，本机 `127.0.0.1` 地址不能直接用于 TradingView 回调。
5. 点击创建后，在网络面板找到发往 `https://pricealerts.tradingview.com/create_alert` 的请求。
6. 选中请求，在 **Payload（载荷）** 中查看请求正文，点击 **View source（查看源代码）**，复制完整 JSON，以 UTF-8 编码保存到项目根目录的 `payload.json`。
7. 保存后刷新本地管理页面，确认警报消息能够正常显示。模板每次使用时都会重新读取，更新文件后无需重启服务。抓取时创建的临时警报可以在 TradingView 中删除。

可填写到 TradingView 警报消息栏的 JSON：

```json
{
  "name": "AU-BOT",
  "side": "{{strategy.order.action}}",
  "exchange": "{{exchange}}",
  "period": "{{interval}}",
  "marketPosition": "{{strategy.market_position}}",
  "prevMarketPosition": "{{strategy.prev_market_position}}",
  "symbol": "{{ticker}}",
  "price": "{{close}}",
  "timestamp": "{{timenow}}",
  "size": "{{strategy.order.contracts}}",
  "positionSize": "{{strategy.position_size}}",
  "id": "{{strategy.order.id}}",
  "alertMessage": "{{strategy.order.alert_message}}",
  "comment": "{{strategy.order.comment}}",
  "qtyType": "fixed"
}
```

保存到 `payload.json` 的是整个创建请求，必须包含最外层 `payload` 对象以及 `conditions` 中的完整策略信息和输入参数。不要复制响应数据，也不要只保存上面的警报消息。请求中的 `payload.message` 是一个包含 JSON 文本的字符串，直接复制原始请求正文可以保留正确的转义格式。

后端按固定的 `in_*` 字段映射策略参数。如果调整了 `strategy.pine` 中输入参数的顺序或数量，需要同步检查 `app/alert_template.py` 中的参数映射；仅重新抓取模板不能修复参数错位。

`strategy.pine` 使用两个 `varip map` 按基准价格分别记录多空额度：同一策略实例中，每个价格水平最多提交一次多方向订单和一次空方向订单。提交时即占用对应额度，平仓、止盈、止损或切换价格水平都不会恢复；同价重复配置共享额度，不同价格及多空方向相互独立。此限制按订单提交计数，因此订单未成交、被取消，或反向订单仅平掉已有仓位时也会占用额度。记录不跨独立警报共享，脚本重新加载时会随历史重新计算。更新策略后需重新获取对应版本的模板，并重建需要应用新规则的已有警报。

## 策略入场类别

`strategy.pine` 以 2 分钟为主周期。按客户需求，三种入场信号来源归为两个类别。

- **回调**分为两个子类。

  - **5 分钟与 2 分钟共振**（做多 `longSignal`，做空 `shortSignal`）。
  - **30 分钟收盘形态确认与 2 分钟穿价后的分型**（做多 `longSignal_1`，做空 `shortSignal_1`）。

  两个子类先产生候选信号，再等待 15 分钟与 30 分钟共振，或 1 小时与 15 分钟／30 分钟共振。

- **突破**对应「30 分钟与 1 小时同向共振，加上上一根已收盘的 4 小时 K 线确认价格线」。做多要求至少三分之二的 4 小时 K 线实体在支撑线上方，且两个周期的多头形态拐点中较低的那个低于支撑线。做空要求至少三分之二的 4 小时 K 线实体在阻力线下方，且两个周期的空头形态拐点中较高的那个高于阻力线。分型取中间 K 线的极值，Pinbar 取形态 K 线的极值，Inside Bar 和吞没取组成形态的 K 线极值。

两类信号确认后都按配置的开仓距离等待价格触发。

## API

```text
GET    /api/alerts
POST   /api/alerts
DELETE /api/alerts/{alert_id}
GET    /api/health
POST   /api/webhooks/tradingview
GET    /api/tradingview/setup
GET    /api/trading/status
POST   /api/trading/clients/{client_id}/enable
POST   /api/trading/clients/{client_id}/disable
POST   /api/mt5/actions/open_long
POST   /api/mt5/actions/open_short
POST   /api/mt5/actions/close_long
POST   /api/mt5/actions/close_short
GET    /api/trade-signals
POST   /api/trade-signals/clear
GET    /api/trade-orders
```

创建请求示例：

```json
{
  "prices": "4600, 4620.5\n4660",
  "side": "自动",
  "email": true,
  "valid_hours": 24,
  "resolution": "2",
  "request_id": "6ec3de30-cbfc-4402-b418-168b40d18b38"
}
```

前端创建警报固定使用 2 分钟周期，可选择开仓方向、有效时长（小时）和 TradingView 邮件通知。`email` 会显式写入创建请求中的 `payload.email`，默认为 `true`。后端会按周期向上换算为 K 线数；例如 24 小时对应 720 根 2 分钟 K 线。API 仍可指定其他支持的周期，旧客户端仍可提交 `valid_bars`，但不能与 `valid_hours` 同时提交。开始时间由后端自动对齐当前 K 线。未提供时长或 K 线数时默认有效 24 小时。有效期按自然时间计算，因此包含休市时间。新警报的参数会按 TradingView `alert_id` 保存到 SQLite，并在警报列表中回显。每条警报同时保存创建时实际提交的邮件通知状态、信号开关、三个价格距离，以及用户输入的有效时长；列表的“查看参数”可查看该警报的历史配置。修改默认配置、重复提交相同请求或重启服务不会覆盖已有快照。升级前的警报若没有保存对应参数，会标记为未记录，不会用当前默认配置补填。

创建区域的“信号配置”弹窗可分别启用或关闭分型、Pinbar、Pinbar More、Inside Bar、吞没的 5 分钟和 2 分钟信号，主页显示各开关状态。首次从 `payload.json` 读取；保存后写入 SQLite，重启后保留，只影响新创建的警报。取消或按 Esc 放弃未保存修改。

在“当前警报”点击“历史警报”，弹窗会显示已保存的记录、创建时间和后台删除时间，并提供“查看参数”。当前警报也会记入历史。TradingView 返回的活动警报标记为“正在运行”，无法确认的状态显示为“未确认”。通过后台删除警报时，TradingView 确认后记录删除时间，创建参数继续保留。在 TradingView 直接删除时，已保存的快照仍可查询，后台删除时间显示为 `—`。升级前已经清掉的记录无法通过这个列表恢复。

“当前警报”右上角的“策略问题”打开问题列表，点击“新增记录”可打开新增表单。策略类别为选填，可选“回调 · 5 分钟与 2 分钟共振”“回调 · 30 分钟收盘形态确认与 2 分钟穿价后的分型”和“突破”，留空的记录显示为“未分类”。新增时必须选择关联警报和该警报保存的水平价，填写发生时间和问题说明。从“查看参数 → 记录问题”进入会直接打开新增表单并选中该警报。记录保存在 SQLite，查询时可按发生时间起止筛选，快捷的最近 7 天和最近 30 天均包含今天。发生时间按浏览器时区填写和显示，精确到分钟。

新增及已有记录默认标为“未解决”，可在新增或修改时选择“已解决”。问题原因可选填，填写后会显示在查询结果的问题说明下方。查询结果显示解决状态，并支持逐条修改或删除。确认删除后，记录会从查询结果中移除。

“信号配置”同时支持信号价格区间偏离（`price_delta` / `in_64`）、开仓距离（`entry_delta` / `in_65`）、止损价格距离（`stop_delta` / `in_66`），均支持非负有限小数。主页显示当前数值，首次从模板读取；旧版保存配置中缺少这三项时自动从模板补齐。这里的止损价格距离属于 TradingView 策略参数。

`GET /api/alerts/signal-settings` 读取配置，`PUT /api/alerts/signal-settings` 保存完整配置。配置包含 `fractal`、`pinbar`、`pinbar_more`、`insidebar`、`engulfing`，每项均包含布尔值 `minute_5` 和 `minute_2`，以及上述三项价格距离。旧客户端省略价格距离时保留已有设置。`POST /api/alerts` 可提交可选的 `signal_settings` 快照；省略时使用已保存配置，尚未保存时使用模板配置。

TradingView webhook 根据 `prevMarketPosition` 和 `marketPosition` 判断操作。相同 webhook 会通过信号哈希去重。公网部署通过服务器防火墙限制 webhook 的来源 IP。

管理页面会显示可复制的 webhook URL 和警报消息 JSON。两者也可以通过 `GET /api/tradingview/setup` 获取；消息来自 `payload.json` 的 `payload.message`，后端会校验必要的 TradingView 占位符。

手动修改 `payload.json` 的 `payload.web_hook` 来设置 webhook URL。管理页面显示该字段，新建警报也直接使用它。保存后刷新页面即可看到新地址。已创建的警报在 TradingView 保存各自的回调地址。

手动操作接口 `POST /api/mt5/actions/{action}` 可附加 `?client_id=A` 或 `?client_id=B`，不指定时分发到所有已启用客户端。

“清除记录”只会在页面隐藏已经结束的信号，不会删除去重数据；等待中和执行中的信号不会被清除。

程序只查询和操作 `MT5_MAGIC` 匹配的仓位，不会主动平掉手工仓位或其他 EA 的仓位。停止某个客户端不会自动平掉该客户端已经存在的仓位，也不影响其他客户端。

## 同步 FOREX.com 黄金历史行情

在 Windows 桌面版 MT5 登录 [FOREX.com MT5 模拟账户](https://www.forex.com/en/demo-mt5-account/) 或已有 FOREX.com 账户，再从同一台 Windows 机器运行。先下载最近 7 天的原生 2 分钟 K 线，再按需补足历史。

```powershell
python scripts/sync_forexcom_xauusd.py --history-days 7
python scripts/sync_forexcom_xauusd.py --history-days 365
python scripts/sync_forexcom_xauusd.py --watch
```

脚本保留已收盘 K 线，在 `data/forexcom_history.db` 中按 MT5 服务器、品种、周期和原始开盘时间更新。CSV 的 `time_mt5` 保留券商时间，`time_utc` 按纽约夏令时规则转换为 UTC。默认输出 CSV 的路径和实际取到的起止时间会显示在终端。重复运行会续拉并刷新末尾两天。`--watch` 每小时执行一次，关闭窗口或按 `Ctrl+C` 即停止。

多终端环境可用 `--terminal` 指定 FOREX.com 的 `terminal64.exe`。用 `--symbol` 指定终端里的实际品种名，用 `--minutes` 切换周期。历史覆盖取决于券商及 MT5 的 [图表最大 K 线数](https://www.mql5.com/en/docs/python_metatrader5/mt5copyratesrange_py)。

## 用服务器警报参数回放黄金策略

从警报创建时保存的 `chart_snapshot_json` 取得策略输入。命令接受快照本身，也接受带有 `chart_snapshot` 字段的警报 JSON。回放以本仓库的 `strategy.pine` 为逻辑依据，行情使用同一 FOREX.com MT5 服务器下载的原生 2、5、15、30 分钟及 1、4 小时 CSV。各周期需要覆盖警报时间窗口并预留指标预热数据。

```powershell
python -X utf8 scripts/backtest_forexcom_strategy.py --snapshot data/backtests/alert-6175243561.json --output data/backtests/6175243561
```

`summary.json` 保存参数和结果，`signals.csv` 逐根记录价格线、信号及待触发价，`trades.csv` 保存模拟成交。有效期结束后继续处理已有仓位。成交采用历史收盘计算和下一根开盘成交规则，结果以未扣交易成本的价格点计算。5 分钟嵌套请求按已收盘 K 线计算。30 分钟形态在 30 分钟收盘时确认，各周期共振在参与周期同时收盘时确认。FOREX.com MT5 历史 K 线、TradingView 的实时逐笔更新和线上 Pine 发布版本都会影响逐笔一致性。 [TradingView 策略成交模型](https://www.tradingview.com/pine-script-docs/concepts/strategies/) [多周期请求](https://www.tradingview.com/pine-script-docs/concepts/other-timeframes-and-data/)

要在同一警报窗口内按报价顺序验证触发和成交，可以从已登录的 FOREX.com MT5 终端拉取逐笔报价。下载窗口覆盖开仓有效期，并保留期满后的报价以供模拟平仓。以警报 `6175243561` 为例。

```powershell
python -m scripts.sync_forexcom_xauusd_ticks --terminal 'C:/Program Files/MT5 by FOREX.com Terminal/terminal64.exe' --start 2026-11-29T23:00:00Z --end 2026-12-01T04:00:00Z --output data/backtests/forexcom-xauusd-6175243561-ticks.csv.gz
python -X utf8 -m scripts.backtest_forexcom_ticks --snapshot data/backtests/alert-6175243561.json --ticks data/backtests/forexcom-xauusd-6175243561-ticks.csv.gz --output data/backtests/6175243561-tick
```

逐笔回放先核对 Bid 报价重建的 OHLC，再按报价顺序模拟触发和下一笔成交。报告中的 `historical_signals` 按历史 K 线的时间对齐信号，`realtime_signals` 以 2 分钟收盘时能看到的最近一根已收盘 5 分钟 K 线对齐信号。两种模式都用 Bid 计算模拟价差。用该结果比较历史与实时计算时，仍需考虑线上行情流、精确收盘时序和发布源码是否一致。

## 测试

测试不会请求 TradingView，也不会创建或删除真实警报：

```powershell
python -m pytest -q
```
