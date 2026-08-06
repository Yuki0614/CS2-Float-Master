"""CS 武器磨损合成工具配置。"""

# ===== 名称和磨损提取模块 src.wear_extractor =====
# 输入文件必须使用 UTF-8，首个非空行必须是“名称<Tab>磨损”，
# 之后每个非空行必须恰好包含名称、Tab 和磨损两列。
# 正常使用 scripts/start.ps1 时会直接读取剪贴板，不需要修改这里。
# 直接运行旧的命令行提取模块时读取此列表。
INPUT_FILES = [
    "data/input/新建文本文档.txt",
]

# 每次运行都会保存一份完整提取结果；工作列表会在合成成功后删除已用磨损。
ORIGINAL_LIST_FILE = "data/output/磨损列表_原始.txt"
REMAINING_LIST_FILE = "data/output/磨损列表.txt"
RESULT_FILE = "data/output/results/合成结果.txt"

# 自动剔除这些文本开头的磨损。
# 例如前缀 0.1314520 会剔除 0.13145201 和 0.131452001，但不会剔除 0.1314521。
EXCLUDED_WEAR_PREFIXES = [
    "0.1314520",
    "0.06666666",
    "0.5201314",
]

# ===== 磨损计算模块 src.float_calculator =====
# 每件输入皮肤的磨损上下限根据名称从 data/database/skin_wear_ranges.json 自动读取。
# 期望磨损、精度和目标皮肤上下限在每次运行时输入。
# 这里只保留组合数量和搜索窗口设置。

# 每组固定使用 10 件。每轮从前 30 件开始，无结果就每次增加 5 件，
# 即 30 → 35 → 40 → 45 → 50，直到找到组合、搜索全部剩余物品，
# 或到达 50 件的搜索上限。
# 找到并删除一组后，下一轮重新从前 30 件开始。
COMBO_SIZE = 10
WINDOW_SIZE = 30
WINDOW_STEP = 5
MAX_WINDOW_SIZE = 50

# None 表示不断合成，直到剩余不足 10 件或当前窗口找不到结果。
# 若只想先生成一组，可以改成 1。
MAX_GROUPS = None
