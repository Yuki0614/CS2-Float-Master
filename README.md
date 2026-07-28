# CS2 磨损合成工具

从 BUFF 库存采集“皮肤名称 + 磨损”，按名称或磨损前缀剔除不需要的饰品，
自动查询每件输入皮肤的磨损上下限，并按逐步 IEEE 754 float32 规则搜索
10 件合成组合。

## 环境

- Windows PowerShell
- Python 3
- 如需从 BUFF 采集，浏览器需安装可运行 userscript 的扩展

项目只使用 Python 标准库，不需要安装第三方 Python 包。

## 推荐使用流程

### 1. 安装浏览器脚本

1. 从浏览器官方扩展商店安装一个 userscript 管理器，并确认扩展已启用。
2. 打开 userscript 管理器的控制面板，选择“新建脚本”。
3. 打开 [buff_批量图片解析.user.js](./buff_批量图片解析.user.js)，复制全部内容，
   替换新脚本编辑器中的默认内容，然后保存并启用。
4. 再新建一个脚本，用同样方法安装
   [buff_采集名称磨损.user.js](./buff_采集名称磨损.user.js)。
5. 确认两个脚本都获准在
   `https://buff.163.com/market/steam_inventory*` 页面运行。
6. 打开或刷新 BUFF Steam 库存页面。右下角同时出现下面两个面板即表示安装成功。

![已安装的两个 BUFF userscript 面板](assets/01-buff-userscript-panels.png)

上图只展示插件面板本身；尺寸、配色、按钮和提示文字均取自项目当前 userscript。
如果页面中没有出现面板，先检查脚本是否启用，以及扩展是否允许在 BUFF 网站运行。

### 2. 从 BUFF 采集

项目包含两个浏览器脚本：

1. `buff_批量图片解析.user.js`：在 BUFF Steam 库存页面批量执行“图片解析”。
2. `buff_采集名称磨损.user.js`：图片解析完成并刷新页面后，采集名称和磨损，
   最终复制为 TSV。

使用时先点击“开始解析”。解析完成后按面板提示刷新页面，再点击
“刷新并采集全部”；采集结束后点击“复制已采集”。

采集结果必须是下面的格式，名称和磨损之间是一个 Tab：

```text
名称	磨损
沙漠之鹰 | 薄荷折扇 (略有磨损)	0.1014862135052681
P90 | 珊瑚挽歌 (略有磨损)	0.0884895995259285
```

`wear_extractor.py` 只接受这一种输入格式：

- 文件编码必须是 UTF-8，可带 BOM。
- 首个非空行必须恰好为 `名称<Tab>磨损`。
- 后续每个非空行必须恰好有两列。
- 名称不能为空，磨损必须是 0 到 1 之间的有限数值。
- 不再接受旧的 `磨损: 数值` 网页文本或无表头列表。

### 3. 启动合成

复制采集结果后，在项目目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

脚本会提示“复制完成后直接按回车”。不要把内容粘贴到 PowerShell；脚本会直接
读取剪贴板。

随后依次执行：

1. 显示皮肤总数、种类数、每种完整名称、数量和本地数据库中的磨损区间。
2. 输入要剔除的名称关键词；多个关键词用空格分隔，不剔除则直接回车。
3. 应用 `config.py` 中的磨损前缀剔除规则。
4. 输入期望输出磨损、精度、目标皮肤最小磨损和最大磨损。
5. 搜索组合，保存以当前日期时间命名的结果文件并自动打开。

![PowerShell 完整运行流程](assets/02-powershell-workflow.png)

上图使用项目中的 `新建文本文档.txt` 真实运行：共读取 51 件、3 种皮肤，
未剔除名称，最终生成 4 组合成并剩余 11 件。

名称剔除使用“不区分英文字母大小写的包含匹配”。例如输入 `珊瑚` 或 `P90`，
都会移除名称中含有该文本的所有饰品；它们不参与排序或组合计算。

## 文件输入与命令行

不使用剪贴板时，在 `config.py` 的 `INPUT_FILES` 中填写一个或多个 UTF-8
列表文件。文件按配置顺序合并：

```python
INPUT_FILES = [
    "名称磨损列表.txt",
]
```

运行完整流程：

```powershell
python float_tool.py
```

只预览输入，不写文件：

```powershell
python wear_extractor.py --inspect-only .\名称磨损列表.txt
```

只提取并按名称剔除：

```powershell
python wear_extractor.py --exclude-names "珊瑚 P90" .\名称磨损列表.txt
```

只使用已有的 `磨损列表.txt` 计算：

```powershell
python float_calculator.py
```

计算参数也可以直接通过命令行提供：

```powershell
python float_calculator.py `
  --target-float 0.06666666 `
  --precision 0.00000001 `
  --output-min 0 `
  --output-max 1
```

## 配置

`config.py` 中保留以下持久设置：

- `INPUT_FILES`：文件模式的输入列表。
- `ORIGINAL_LIST_FILE`：过滤后完整库存快照。
- `REMAINING_LIST_FILE`：会随成功合成而删除已用饰品的工作列表。
- `RESULT_FILE`：非 `start.ps1` 入口的默认结果文件。
- `EXCLUDED_WEAR_PREFIXES`：自动剔除的磨损文本前缀。
- `COMBO_SIZE`：每组合成使用的饰品数，默认 10。
- `WINDOW_SIZE`、`WINDOW_STEP`、`MAX_WINDOW_SIZE`：搜索窗口设置。
- `MAX_GROUPS`：最多生成的组合数；`None` 表示持续搜索。

期望磨损、精度和目标皮肤上下限是每次运行参数，不保存在配置中。输入皮肤的
上下限根据名称从 `skin_wear_ranges.json` 自动读取，不需要手动输入。

## 过滤与文件写入

- 名称关键词和 `EXCLUDED_WEAR_PREFIXES` 都会在写入工作列表前应用。
- 前缀按原始磨损文本匹配。例如 `0.1314520` 会匹配
  `0.13145201`，但不会匹配 `0.1314521`。
- 不检查重复磨损。相同数值会作为不同饰品全部保留并参与组合计算，
  `0.1` 和 `0.100` 也不会因此被删除或报错。
- 所有输入文件成功解析和过滤后才写入原始列表与工作列表；格式错误不会覆盖
  已有列表。

提取后生成：

- `磨损列表_原始.txt`：过滤后的完整“名称 + 磨损”快照。
- `磨损列表.txt`：当前工作库存；每找到一组就删除对应的 10 件并保存。
- `合成结果.txt`：直接运行 Python 入口时的默认结果。
- `YYYY-MM-DD_HH-mm-ss.txt`：通过 `start.ps1` 运行时的结果。

![合成结果列表](assets/03-combination-result.png)

截图中的全部 4 组均由 `新建文本文档.txt` 和当前计算代码实际生成。运行参数为：

- 期望磨损：`0.1314520`
- 精度：`0.0000001`
- 目标皮肤区间：`0–0.75`

前三组的 float32 结果为 `0.13145200908184052`，第四组为
`0.1314520239830017`。

## 磨损计算规则

每件输入皮肤可以有不同的磨损区间。对第 `i` 件饰品：

```text
normalized_i = (input_i - input_min_i) / (input_max_i - input_min_i)
normalized_average = sum(normalized_i) / 10
output = output_min + normalized_average * (output_max - output_min)
```

实现不是先用高精度完成整条公式再舍入一次，而是按以下顺序在每一步转换为
IEEE 754 binary32：

1. 输入磨损、每件输入上下限和输出上下限先读为 float32。
2. 输入区间宽度、减法和除法分别舍入，得到每件 `normalized_i`。
3. 按结果文件列出的饰品顺序逐项 float32 累加。
4. 除以饰品数量并舍入为 float32。
5. 输出区间宽度、乘法、加法和最终结果分别舍入为 float32。

逐项累加会产生顺序相关的舍入差异，因此实际合成时应按结果文件中的顺序放入饰品。

期望磨损会向上转换为“不小于用户输入值的最小 float32”。结果还必须位于：

```text
[期望磨损, 期望磨损 + 精度)
```

上限不包含。例如期望 `0.06666666`、精度 `0.00000001` 时，
`0.06666666269302368` 可接受，而 `0.06666667014360428` 会被拒绝。

## 搜索规则

- 每轮默认先搜索当前库存前 30 件。
- 无结果时按 5 件扩展为 35、40、45、50。
- 找到一组后立即从 `磨损列表.txt` 删除对应饰品。
- 下一组按删除后的列表重新编号，并从 30 件窗口重新开始。
- 剩余不足 10 件、达到组合数量限制，或搜索到配置上限仍无结果时停止。

## 皮肤磨损区间数据库

`skin_wear_ranges.json` 是本地简体中文皮肤区间数据库。普通合成不联网。
遇到新皮肤或数据库找不到名称时运行：

```powershell
python update_skin_ranges.py
```

更新器从 [ByMykel/CSGO-API](https://github.com/ByMykel/CSGO-API) 的简体中文
皮肤数据重新生成数据库。名称匹配会忽略 StatTrak、纪念品等品质前缀和
括号中的外观等级。

## 项目文件

- `start.ps1`：推荐的剪贴板交互入口。
- `wear_extractor.py`：严格解析、预览和剔除。
- `wear_list_io.py`：提取器与计算器之间的工作列表读写。
- `float_calculator.py`：float32 计算和组合搜索。
- `float_tool.py`：文件配置模式的一键编排入口。
- `skin_range_db.py`：本地区间数据库查询和名称规范化。
- `update_skin_ranges.py`：联网更新区间数据库。
- `config.py`：输入、输出和搜索配置。
- `app_config.py`：统一加载配置和解析项目路径。
- `test_float_tool.py`：解析、数据库、计算精度和搜索测试。
- `assets/`：README 使用的流程截图。

## 测试

```powershell
python -m unittest -v
```
