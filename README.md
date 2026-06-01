# XML 库存分析工具

本项目提供一个基于 Python 标准库的命令行脚本，用于读取**库存类 XML**，将物品记录转为结构化数据，并完成两类分析：

1. **库存风险视图**：按指定阈值列出**低库存**物品（数量可解析且小于阈值），并按数量升序排列，便于预警与补货决策。  
2. **价值汇总**：在数量与单价（或单位成本）均可解析的前提下，按「行价值 = 数量 × 单价」累加得到**总库存价值**；对缺失字段、不可解析数值等做统计，并在文本报告中写明**统计口径**。

仓库内附带 `sample_inventory.xml` 作为示例数据（含缺字段、货币符号、千分位等常见数据质量问题），便于对照报告中的「数据质量」章节。

## 环境要求

- **Python 3.9+**（推荐 3.10 及以上）  
- 仅使用标准库（`xml.etree.ElementTree`、`csv`、`json`、`argparse` 等），**无需** `pip install` 第三方依赖。

## 项目文件说明

| 文件 | 说明 |
|------|------|
| `analyze_inventory.py` | 主程序：结构盘点、解析、数值清洗、低库存筛选、价值汇总、报告与导出 |
| `sample_inventory.xml` | 示例 XML，默认字段为 `Item` / `SKU` / `Quantity` / `UnitCost` / `Name` |
| `README.md` | 本说明文档 |

运行后若指定 `--report` / `--csv` / `--json`，会在给定路径生成对应输出文件（目录不存在时会自动创建）。

## 快速开始

在项目目录下执行：

```bash
python3 analyze_inventory.py sample_inventory.xml --threshold 20
```

上述命令会在**终端打印**完整分析报告。若需同时落盘：

```bash
python3 analyze_inventory.py sample_inventory.xml \
  --threshold 20 \
  --report inventory_report.txt \
  --csv inventory_detail.csv \
  --json inventory_detail.json
```

## 推荐工作流：先盘点结构，再跑分析

当你的 XML 结构与示例不一致时，先用**仅盘点模式**查看标签与层级，再调整 `--item-tag` 与各字段参数：

```bash
python3 analyze_inventory.py 你的文件.xml --inspect-only
```

然后根据输出中重复出现的物品节点标签（如 `Product`、`LineItem`）及子元素名，设置下文「命令行参数」中的对应选项。

## 命令行参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `xml_path` | 必填，库存 XML 文件路径 | — |
| `--threshold` | 低库存阈值（数量 **&lt;** 该值即视为低库存） | `20` |
| `--item-tag` | 每条物品对应的元素**本地标签名**（忽略 XML 命名空间前缀） | `Item` |
| `--id-field` | 物品标识所在**子元素**标签名 | `SKU` |
| `--id-attr` | 若标识在物品元素的**属性**上，填属性名（与 `--id-field` 二选一逻辑：属性优先） | 无 |
| `--qty-field` | 数量子元素标签 | `Quantity` |
| `--price-field` | 单价或单位成本子元素标签 | `UnitCost` |
| `--extra-fields` | 额外带入 CSV/JSON 的子字段，逗号分隔 | `Name` |
| `--inspect-only` | 只输出 XML 结构盘点，不做数值分析 | 关闭 |
| `--report` | 文本报告输出路径 | 不写入文件 |
| `--csv` | 全量明细 CSV 路径 | 不写入文件 |
| `--json` | 结构化 JSON 路径（含 `summary`、`low_stock`、`all_items`） | 不写入文件 |

查看内置帮助：

```bash
python3 analyze_inventory.py -h
```

## 示例 XML 约定（与 `sample_inventory.xml` 一致）

- 根元素可为任意名；若根上存在 `currency` / `Currency` 属性，报告中会作为**币种提示**（脚本**不**做汇率换算）。  
- 每条物品为同名元素（默认 `Item`），其下为**直接子元素**文本，例如 `SKU`、`Quantity`、`UnitCost`、`Name`。  
- 若你的数据把 SKU 写在属性上，例如 `<Item sku="A001">...</Item>`，可使用：`--id-attr sku`（并视情况调整 `--id-field`，标识以属性为准）。

## 输出说明

### 终端与文本报告（`--report`）

报告通常包括：**统计口径**、**关键指标**（总条数、低库存条数、总库存价值、计入/未计入价值的行数）、**数据质量统计**、**低库存明细**、**存在问题的记录**（便于评阅与复核）。

### CSV（`--csv`）

每行一条物品，列为标准化后的数量、单价、行价值、原始字符串、解析失败原因等；`extra_json` 列为 `--extra-fields` 指定字段的 JSON 字符串。

### JSON（`--json`）

- `summary`：汇总指标与方法论描述  
- `low_stock`：低库存列表  
- `all_items`：全部解析结果  

便于在其他工具或作业报告中二次引用。

## 常见问题

**未找到任何物品元素**  
请使用 `--inspect-only` 确认实际物品标签，并修改 `--item-tag`；子字段名与 XML 不一致时修改 `--id-field`、`--qty-field`、`--price-field`。

**总库存价值与手工核对不一致**  
请阅读报告中「统计口径」：仅**数量与单价均可解析为数字**的行参与价值累加；混用多种货币时脚本不会自动换算，需在数据源侧统一币种或自行扩展。

**数量带 `N/A`、价格为 `$1,234.56` 等**  
脚本会对常见货币符号、空格、千分位与小数分隔做清洗；仍无法解析的字段会在报告与 CSV 的问题列中标注原因。

## 许可证与课程用途

若为课程作业，请遵循课程对引用与提交的说明；本仓库示例数据为虚构，仅供演示解析与报告格式。
