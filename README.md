# CS2 Float Master

**简体中文** · [English](README.en.md)

CS2 Float Master 是面向 Windows 的本地 Web 工作台，用于计算 CS2 饰品的汰换组合、连接 Steam 仓库，以及从 BUFF 查找和购买配料。网页界面使用简体中文。

## 快速启动

### Windows 便携版

从 [GitHub Releases](https://github.com/Yuki0614/CS2-Float-Master/releases/latest) 下载 Windows x64 ZIP，完整解压后双击 `Start CS2 Float Master.cmd`。包内自带 Python 和 Node.js，启动器会选用空闲端口并打开浏览器。使用 BUFF 浏览器登录时需要 Microsoft Edge。按 Ctrl+C 停止工作台。

### 从源码运行

- Python 3.10 或更新版本
- Node.js 22 或更新版本，以及 npm
- 使用浏览器登录 BUFF 时需要 Microsoft Edge

在项目根目录打开 PowerShell，运行以下命令。

```powershell
.\start.ps1
```

脚本会在缺少依赖时安装 Python 和 Steam GC 桥接组件所需的库，并打开 [本地工作台](http://127.0.0.1:8776/)。按 Ctrl+C 停止服务。如果 8776 已被占用，可以指定其他空闲端口，例如运行 `.\start.ps1 -Port 8777`，并打开 [对应地址](http://127.0.0.1:8777/)。

如需自行打包，在 Windows 下运行 `py -m scripts.build_portable --version 1.0.0`，ZIP 和 SHA-256 校验文件将生成在 `dist/`。

## 使用示意

特殊磨损合成使用示例库存，展示目标预览、组合和可能产物。

![特殊磨损合成页面的目标预览、材料组合及可能产物](docs/screenshots/target-float-tradeup.png)

皮肤数据库展示收藏品中的皮肤、品质和磨损范围。

![皮肤数据库中的收藏品与磨损范围](docs/screenshots/skin-catalog.png)

## 功能

| 页面 | 用法 |
| --- | --- |
| 特殊磨损合成 | 选择仓库账号和目标皮肤，输入期望磨损与精度。查看组合中的材料、库存来源、可能产物和出货概率，核对后可提交 Steam GC 汰换。 |
| Steam GC | 使用 Steam 账号和密码登录，按提示完成 Steam Guard 验证。可切换已保存的仓库账号，也可退出并移除当前账号的令牌。 |
| BUFF 配料 | 搜索在售材料并选择收货 Steam 账号。确认前可逐件选择 BUFF 返回的可用支付方式，并核对含手续费的总价。根据提示打开付款页面或扫码，付完后点击「核对付款」，再到 BUFF 手机端发送报价。 |
| 购买记录 | 查看已确认付款的材料和汰换结果。十件材料全部到货后，可核对库存并执行汰换。执行时需要在 Steam GC 页面保存该收货账号。 |
| 数据库 | 搜索皮肤、收藏品与武器箱，查看磨损范围，并在线更新目录。 |
| 指定 10 合 1 | 手动输入或批量粘贴十件饰品的名称和磨损，计算可能产物、产物磨损和出货概率。批量粘贴时每行填写一件饰品的名称和磨损。 |

特殊磨损采用 `float32` 计算，候选产物须落在区间 `[期望磨损, 期望磨损 + 精度)`。「计算一件」在找到首组后停止。「计算所有组合」继续查找材料互不重复的组合，每组最多抽样五轮。

随项目提供的皮肤目录基于 ByMykel 的 [CSGO-API](https://github.com/ByMykel/CSGO-API) 生成。[上游 MIT 许可](data/database/CSGO-API-LICENSE.txt)

### 下单超时后如何核对

请先查看 BUFF 官方购买记录，避免重复下单。重启后仍可在「购买记录」中找到待核对的批次。

- 已有交易订单号时，点击「核对付款」。如果软件未收到订单号，从官方记录复制交易订单号，点击「补录并核对」。软件会核实挂单、收货账号和游戏，再更新付款状态。
- 若官方记录暂未显示订单，请稍后再查。仅在确认未生成订单后选择「已核实未生成订单」。此操作只结束本地核对，不会取消或重新提交订单。
- 上一批次核对完成后才能继续购买。部分成交时，已确认的材料会保留，可在「BUFF 配料」中补齐上次购买。

## 本地数据

服务只监听本机地址。Steam 登录令牌与 BUFF Cookie 使用 Windows 加密，和 BUFF 专用浏览器配置、购买记录一起保存在 `data/private/`。Git 会按 [.gitignore](.gitignore) 跳过这些本机文件。发布项目时，请将该目录留在本机。

## 测试

在项目根目录运行以下命令。

```powershell
py -m pip install -r requirements.txt pytest
py -m pytest -q
npm.cmd --prefix gc_bridge ci
node --test 'gc_bridge/*.test.js'
```
