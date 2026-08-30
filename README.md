# Float Lab

一个本地运行的 CS2 磨损合成 WebUI。输入库存后，可以搜索特殊磨损组合、计算指定 10 合 1 的全部可能结果，并查询收藏品、武器箱、品质与磨损范围。

![特殊磨损合成结果预览](assets/special-synthesis-result.png)

## 功能

| 页面 | 用途 |
| --- | --- |
| 特殊磨损合成 | 粘贴库存、选择目标皮肤或手填目标范围，搜索符合实际收藏品关系的 10 件组合。 |
| 指定 10 合 1 | 输入 10 件皮肤与磨损，计算所有可能产物、概率、外观和实际 float32 磨损。 |
| 数据库 | 浏览收藏品与武器箱，查看其中全部皮肤的品质和完整磨损范围。 |

特殊磨损页面会在本机浏览器中保存库存、目标、参数和结果；切换页面后返回仍会保留。点击“清空全部”才会删除这些内容。

## 快速开始

需要 Windows PowerShell 和 Python 3；项目没有第三方 Python 依赖。

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

启动脚本会打开 `http://127.0.0.1:8765`。关闭 PowerShell 窗口或按 `Ctrl+C` 即可停止服务。

不自动打开浏览器：

```powershell
.\scripts\start.ps1 -NoOpen
```

也可以直接运行：

```powershell
python -m src
```

## 使用说明

### 1. 特殊磨损合成

将 BUFF 脚本复制的列表直接粘贴到“导入库存”。表头可有可无，格式如下：

```text
名称	磨损
P90 | 珊瑚挽歌 (略有磨损)	0.0884895995259285
沙漠之鹰 | 薄荷扇贝 (略有磨损)	0.1014862135052681
```

然后搜索目标皮肤，页面会自动填写目标皮肤的磨损范围。填写期望磨损与精度后开始计算。

如果不选择目标皮肤，可以手动输入目标磨损范围。系统仍会验证输入是否能组成一份有效的 10 合 1 合同。

搜索会检查：

- 输入皮肤的实际磨损是否在数据库范围内；
- 10 件皮肤是否为同一品质；
- StatTrak™ 是否与普通/纪念品皮肤混合；
- 输入收藏品是否存在下一品质产物；
- 选定目标是否真的可以从当前合同中产出。

每组搜索从前 30 件开始；未找到组合时依次扩展到 35、40、45、50 件，
最多检查前 50 件。找到并移除一组后，下一组重新从前 30 件开始。

### 2. 指定 10 合 1

逐项搜索并输入 10 件皮肤与磨损，或点击“从剪贴板粘贴”。页面会列出每种可能产物的：

- 概率；
- 皮肤品质；
- 实际结果磨损；
- 外观等级。

普通和纪念品皮肤可以混合，纪念品属性会在产物中移除；StatTrak™ 只能与 StatTrak™ 合成。

### 3. 数据库

可在“收藏品”和“武器箱”间切换、搜索。详情按品质分组，展示每款皮肤的完整磨损区间和可视化范围。

## 更新数据库

更新时会下载简体中文皮肤、收藏品和武器箱数据，并重新生成合成关系：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\update_database.ps1
```

生成的本地数据库位于 `data/database/skin_wear_ranges.json`。数据来自 [ByMykel/CSGO-API](https://github.com/ByMykel/CSGO-API)，更新脚本会在覆盖旧数据库前检查数据量。

## 磨损计算

对于每件输入皮肤：

```text
normalized_i = (input_i - input_min_i) / (input_max_i - input_min_i)
normalized_average = sum(normalized_i) / 10
output = output_min + normalized_average * (output_max - output_min)
```

每次减法、除法、累加、平均、乘法和加法都会转换为 IEEE 754 binary32，以贴近游戏内计算。特殊磨损搜索接受的结果区间是：

```text
[期望磨损, 期望磨损 + 精度)
```

## 项目结构

```text
src/                         Python 核心、合成关系和本地 Web 服务
web/                         三个页面及前端资源
assets/                      README 截图与项目展示资源
data/database/               本地皮肤、收藏品、武器箱数据库
scripts/start.ps1            WebUI 启动入口
scripts/update_database.ps1  数据库更新入口
scripts/buff/                BUFF 库存采集 userscript
tests/                       单元与 API 测试
```

## 验证

```powershell
python -m unittest discover -s tests -v
```
