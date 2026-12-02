# GNSS 公路边坡形变监测与分析工具

基于 **Python、pandas、NumPy、Matplotlib 和 python-docx** 的模块化命令行项目，面向公路边坡 GNSS 形变监测，完成 CSV 批量处理、数据清洗、ECEF—ENU 坐标转换、位移滤波、统计分析、阈值告警和 Word 报告生成。

- **批量处理**：自动扫描 CSV，显示进度，按文件独立归档；损坏文件记录错误后继续处理。
- **三种滤波模式**：不滤波、滑动平均、常速度卡尔曼；各方向均生成原始/滑动平均/卡尔曼三栏对比图。
- **监测成果**：输出位移明细、分段统计、告警日志、`summary_total.csv` 和 Word 监测分析报告。
- **配置与可追溯性**：通过 `config.py` 调整参数，使用标准 `logging` 记录 INFO、WARNING、ERROR 日志。
- **测试与样例**：提供常规和极端模拟数据生成脚本，以及单元和集成测试。

仓库发布源码、配置、说明和数据生成脚本；**CSV 数据、图片、DOCX 报告、日志、缓存及历史测试产物不上传**，由用户在本地生成。滤波方法对比见 `FILTER_COMPARISON.txt`；配置详见第 11 节；批次总表与分级日志见第 12 节。本文默认数字均为配置文件初始值，修改配置后以新值为准。

## 网页版快速使用

项目同时提供 Streamlit 网页入口。它复用与命令行完全相同的处理流程，支持浏览器上传多份 CSV、设置清洗/滤波/预警参数、查看批次汇总与三方向对比图，并下载 Word 报告、汇总 CSV 和完整 ZIP 结果包。

面向普通 Windows 用户的完整下载、安装、快捷方式与操作说明见 [GNSS 网页版本地部署与使用教程](WINDOWS_WEB_GUIDE.md)。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run web_app.py
```

浏览器会自动打开本地页面；如果没有自动打开，可访问终端显示的 Local URL。上传数据在每次分析的临时目录中处理，不会写入仓库，任务结束后即清理。

部署到 Streamlit Community Cloud 时，选择本仓库、`main` 分支和入口文件 `web_app.py`。云端会读取根目录的 `requirements.txt` 与 `packages.txt` 安装 Python 依赖和中文字体；仓库更新后应用会自动重新部署。公开部署前请确认数据是否允许上传到第三方云服务，并根据实际站点标定滤波参数与告警阈值。

## 1. 环境与快速运行

### 依赖

推荐 Python 3.10 或以上版本。四个直接运行依赖在 `requirements.txt` 中声明：

| 依赖 | 最低版本 | 用途 |
|---|---|---|
| pandas | 2.0 | CSV 读取、数据整理和表格输出 |
| NumPy | 1.24 | 数值计算与坐标转换 |
| Matplotlib | 3.7 | 位移时序和滤波对比绘图 |
| python-docx | 1.1 | Word 监测分析报告生成 |

### 首次安装与演示运行

从 GitHub 克隆或下载项目后，在**包含 `main.py` 的项目根目录**打开 Windows PowerShell，依次执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe generate_samples.py
.\.venv\Scripts\python.exe main.py
```

样例生成器会创建 `sample_data/sample_1.csv`、`sample_2.csv` 和 `metadata.json`。这些均为模拟数据；生成器会覆盖同名样例，勿将自己的原始观测保存为这些名称。新克隆的仓库不包含 CSV，必须先生成样例或放入符合第 3 节格式的自有数据。

无需激活虚拟环境，上述命令直接调用项目环境中的 Python。后续示例中的 `python` 也可替换为 `.\.venv\Scripts\python.exe`。macOS/Linux 可将该路径替换为 `.venv/bin/python`。

安装依赖并生成所需数据后，Windows 也可双击 `run.cmd` 运行，或将 CSV 拖到 `run.cmd` 上处理；成功后打开实际输出目录。`test.cmd` 运行测试，所需数据准备见第 7 节。

Word 报告通过 `python-docx` 直接生成 `.docx`，无需安装 Microsoft Word、Excel、SciPy 或 pyproj。字体显示取决于运行和查看文档的平台及已安装字体。

不带参数运行主程序会扫描 `config.INPUT_DIR`（初始为项目 `sample_data`）直接子层的全部 CSV，扩展名大小写不敏感、不递归，按文件名排序并显示 `i/total` 进度。每个输入结果写入 `output/<文件名主干>/`，坏文件记录错误后继续处理。选定模式默认为 `none`，但始终计算两种滤波用于比较，每个成功文件生成三张三栏时序图。批次结束后自动生成 `output/report/monitoring_report.docx` 和 `output/summary_total.csv`，运行日志位于 `log/`。使用 `--output` 可更改结果根目录；配置内相对目录始终相对于项目目录。

## 2. 文件结构

下图同时展示源码和运行后产生的本地目录。标注“本地生成”的内容不随仓库发布。

```text
GNSS/
├── config.py               # 集中配置路径、滤波、预警、清洗、统计与绘图
├── main.py                 # 主入口、参数解析、完整处理流程
├── data_clean.py           # CSV 读取、数据校验、质量筛选、3σ 剔除
├── coord_transform.py      # WGS84 ECEF、大地坐标、站心 ENU 转换
├── alarm.py                # 独立三向阈值校验、原始位移超限检测与事件表
├── displacement_filter.py  # 滑动平均、卡尔曼及滤波参数校验
├── plot_draw.py            # 三方向图片，各含原始/滑动平均/卡尔曼三栏
├── stats_calc.py           # 分段与全时段统计、线性拟合速率
├── report_generator.py     # 基于本次批处理结果生成 Word 监测分析报告
├── test_case.py            # 独立 unittest 测试及中文通过/失败汇总
├── test_filter_optimized.py     # 滤波优化数值、时序、溢出回归
├── test_processing_optimized.py # 统计与清洗优化回归
├── test_extreme_data.py         # 极端数据与三模式批处理稳定性
├── test_output_optimized.py     # 报告流式汇总回归
├── batch_summary.py            # 每文件一行的批次总表
├── logging_utils.py            # 每批独立的标准 logging 日志
├── test_boundary_fixes.py       # 数值溢出与短路径保护
├── test_batch_summary.py        # 总表数值及空表测试
├── test_logging_utils.py        # 日志等级、独立性及关闭测试
├── test_batch_features.py       # 新功能集成与文件名冲突测试
├── test_config.py               # 动态配置、CLI覆盖、路径隔离与真实图尺寸
├── generate_extreme_data.py     # 固定种子生成十组极端数据，保护已有文件
├── benchmark_performance.py    # 冻结旧版/当前版端到端计时与结果核对
├── extreme_data/               # 本地生成：10 CSV、18473 行及摘要清单
├── performance/                # 保留基线源码与报告脚本；不含历史数据和结果
├── generate_samples.py     # 固定参数/随机种子，重新生成两组样例
├── run.cmd                 # Windows 双击运行或拖入 CSV
├── test.cmd                # Windows 双击运行测试
├── requirements.txt        # 四个直接运行依赖，含 python-docx
├── README.md
├── FILTER_COMPARISON.txt   # GNSS 边坡滤波方法对比、参数含义与资料来源
├── sample_data/             # 本地生成，不上传
│   ├── sample_1.csv         # 赤道站点，已知线性位移，无粗差
│   ├── sample_2.csv         # 非赤道站点，含噪声及三个预设粗差
│   └── metadata.json       # 样例真值、基准及说明（生成器输出）
├── log/                       # 本地生成：独立运行日志，路径可配置
└── output/                    # 本地生成，不上传
    ├── batch_report.json       # 本次总数、成功/失败及各文件状态
    ├── batch_errors.csv        # 逐文件错误；没有失败时仅表头
    ├── summary_total.csv       # 每个输入文件一行的指标总表
    ├── report/                # 保留的批次报告目录
    │   └── monitoring_report.docx
    ├── sample_1/
    │   ├── summary.csv         # 此文件原始位移统计
    │   ├── selected_summary.csv # 当前所选模式的统计
    │   ├── alarm_log.csv       # 无告警时仍有表头
    │   ├── filter_comparison.csv # 三组统计
    │   ├── filter_comparison.txt # 方法说明 + 本次参数/整体统计
    │   ├── processing_report.json
    │   ├── sample_1_displacements.csv
    │   ├── sample_1_rejected.csv
    │   ├── sample_1_east.png
    │   ├── sample_1_north.png
    │   └── sample_1_settlement.png
    └── sample_2/               # 第二份文件的完整独立结果
```

### 项目截图与结果查看

运行演示后，可在本地查看以下成果。仓库按规则忽略所有图片，因此此处提供生成位置和截图说明，不引用未上传的图片链接。

| 展示内容 | 本地生成路径 | 查看重点 |
|---|---|---|
| 东向滤波对比图 | `output/sample_1/sample_1_east.png` | 原始位移、滑动平均、卡尔曼三栏对比 |
| 北向滤波对比图 | `output/sample_1/sample_1_north.png` | 北向位移趋势与滤波响应 |
| 沉降滤波对比图 | `output/sample_1/sample_1_settlement.png` | 沉降向下为正，比较峰值与平滑效果 |
| 批次汇总表 | `output/summary_total.csv` | 每文件最大绝对位移、标准差、告警数 |
| 监测分析报告 | `output/report/monitoring_report.docx` | 数据概况、统计表、时序图、告警与工程分析 |

## 3. 输入格式与坐标前提

输入必须是同一参考框架下的**地心地固直角坐标 ECEF，单位米**。程序使用 WGS84 椭球计算站心方向。不能直接输入经纬度、投影坐标或已经转换过的 ENU。其他参考框架数据应先完成必要的框架统一。

| 含义 | 中文列名 | 英文列名 | 校验规则 |
|---|---|---|---|
| 时间 | 时间 | time / timestamp | ISO 8601，无时区；同一文件历元不能重复 |
| X 坐标 | X坐标 | x | 有限数值，单位 m |
| Y 坐标 | Y坐标 | y | 有限数值，单位 m |
| Z 坐标 | Z坐标 | z | 有限数值，单位 m |
| 卫星数 | 卫星数 | satellites | 非负整数 |
| PDOP | PDOP值 | pdop | 有限正数 |

列名不区分英文字母大小写，允许首尾空白；额外列不参与处理。重复列名或中英文同义列同时出现会报错。默认支持 UTF-8 / UTF-8 BOM；GBK 文件可用 `--encoding gb18030`。

```csv
时间,X坐标,Y坐标,Z坐标,卫星数,PDOP值
2026-01-01 00:00:00,6378137.000000000,0.000000000,0.000000000,18,1.2
2026-01-01 01:00:00,6378136.999979167,0.000083333,-0.000041667,18,1.2
```

输入记录会按时间升序排序。日期时间按输入的统一时间标准解释；不自动将北京时间转换到 UTC，也不自动校正 GNSS 时间与 UTC 的差异。带 `Z` 或时区偏移的时间须事先统一并去掉时区表示。跨日边界采用输入时间的午夜 00:00。

## 4. 使用方法

默认扫描项目 `sample_data` 中全部 CSV，或指定另一输入目录：

```powershell
python main.py
python main.py --input-dir "data/stations" --output output_stations
```

目录扫描只取直接子层的 CSV，按文件名确定顺序，不读取子目录。显式提供 CSV 路径时只处理这些文件，不再扫描默认目录；CLI 不能同时传入文件路径和 `--input-dir`。输入路径先转为绝对路径并去重，再按文件名排序；显式文件列表也采用这一确定顺序。不同路径存在同名主干时，子目录名采用 `<主干>__<路径摘要>`，避免相互覆盖。普通文件仍使用 `<主干>` 子目录。`config.REPORT_SUBDIR` 为 Word 报告保留目录，初始值为 `report`；输入主干与之同名时使用 `<主干>__<路径摘要>` 子目录，避免冲突。

处理自己的文件，默认每天分段，结果位于 `output/station_A/`：

```powershell
python main.py "data/station_A.csv"
```

显式指定固定基准（ECEF 米），每 6 小时统计：

```powershell
python main.py sample_data/sample_1.csv --reference 6378137 0 0 --segment 6h
```

同时处理多份 CSV，设置质量阈值，非法记录剔除并记录：

```powershell
python main.py sample_data/sample_1.csv sample_data/sample_2.csv --min-satellites 8 --max-pdop 3 --on-invalid drop --output output
```

仅计算全时段统计，指定文件编码：

```powershell
python main.py "data/station.csv" --segment all --encoding gb18030
```

| 参数 | 默认值 | 说明 |
|---|---|---|
| 位置参数 | 扫描项目 sample_data | 一个或多个明确 CSV 路径；传入后不扫描目录，不展开通配符 |
| `--input-dir` | 项目下 sample_data | 扫描此目录直接子层的全部 CSV；与位置参数互斥 |
| `--output` | 项目下 output | 批次输出根目录；每个输入的结果放入独立子目录 |
| `--reference X Y Z` | 每文件清洗后首历元 | 固定 ECEF 基准，三个数值单位米 |
| `--segment` | 1D | 固定时长如 1D、6h、30min；all 表示仅整体；不支持月/季等变长周期 |
| `--on-invalid` | raise | raise 报错；drop 剔除非法记录并写入拒绝明细 |
| `--min-satellites` | 不启用 | 保留卫星数大于等于此值的记录 |
| `--max-pdop` | 不启用 | 保留 PDOP 小于等于此值的记录 |
| `--sigma` | 3.0 | 均值两侧的标准差倍数 |
| `--max-iterations` | 1 | 默认单轮，可显式增加迭代次数 |
| `--encoding` | utf-8-sig | 输入文件编码 |

`python main.py --help` 查看完整命令帮助。

使用 `--filter-mode` 选择原始位移、滑动平均或卡尔曼作为当前输出序列。默认 `none`；三种模式均保留全部三组对比数据和三栏图片，区别在于 `selected_summary.csv` 以及 `*_filtered_mm` 别名所对应的序列。

```powershell
.\.venv\Scripts\python.exe main.py --filter-mode none --output output_none
.\.venv\Scripts\python.exe main.py --filter-mode moving_average --filter-window 5 --output output_moving_average
.\.venv\Scripts\python.exe main.py --filter-mode kalman --kalman-process-noise 0.01 --kalman-measurement-noise 1 --kalman-initial-velocity-variance 1 --output output_kalman
```

`run.cmd` 接受同样的参数，例如 `.\run.cmd "data/station_A.csv" --filter-mode kalman`。

| 滤波参数 | 默认值 | 说明 |
|---|---|---|
| `--filter-mode` | none | none、moving_average 或 kalman；决定选定序列 |
| `--enable-filter` | 不指定 | 兼容旧命令，等价于 moving_average |
| `--disable-filter` | 不指定 | 兼容旧命令，等价于 none |
| `--filter-window` | 5 | 滑动平均窗口的有效观测点数，必须为正整数 |
| `--kalman-process-noise` | 0.01 | 过程噪声谱密度 q，单位 mm²/day³；有限非负数 |
| `--kalman-measurement-noise` | 1.0 | 观测噪声方差 r，单位 mm²；有限正数 |
| `--kalman-initial-velocity-variance` | 1.0 | 初始速度方差 pv，单位 (mm/day)²；有限正数 |

`--filter-mode`、`--enable-filter`、`--disable-filter` 三者互斥。单独指定窗口或卡尔曼参数不会改变当前模式，但会影响始终生成的对应对比序列。`none` 不增加 `*_filtered_mm` 别名，`selected_summary.csv` 采用原始位移；它仍输出滑动平均和卡尔曼对比结果。

这些卡尔曼默认值用于演示，未经具体监测站点标定。算法、时间间隔和参数单位见第 5 节；GNSS 边坡中的适用条件与方法限制见 `FILTER_COMPARISON.txt`。

三方向预警默认关闭，设置哪个方向的阈值就启用哪个方向，单位均为毫米：

| 预警参数 | 默认值 | 说明 |
|---|---|---|
| `--east-threshold MM` | 不启用 | 东向绝对位移阈值，必须是有限正数 |
| `--north-threshold MM` | 不启用 | 北向绝对位移阈值，必须是有限正数 |
| `--vertical-threshold MM` | 不启用 | 竖向绝对位移阈值，必须是有限正数；沉降和抬升均检查 |

完整示例：处理两组样例，分别设置东向 5 mm、北向 3 mm、竖向 1.5 mm 阈值，选择卡尔曼输出，同时以 5 点窗口生成滑动平均对比：

```powershell
.\.venv\Scripts\python.exe main.py sample_data/sample_1.csv sample_data/sample_2.csv --east-threshold 5 --north-threshold 3 --vertical-threshold 1.5 --filter-mode kalman --filter-window 5 --kalman-process-noise 0.01 --kalman-measurement-noise 1 --kalman-initial-velocity-variance 1 --output output_alarm
```

阈值可独立设置，例如只传入 `--east-threshold 5` 时仅检查东向。零、负数、NaN、无穷大及非数字阈值会报错；未设置阈值的方向保持关闭。三种模式的预警均检查清洗后未滤波的位移，不随所选模式改变。

每个文件独立清洗、独立统计。未指定固定基准时，各文件之间的位移零点不同；比较连续观测文件时请使用相同的 `--reference`。一份文件内所有分段始终使用同一基准，不会在每天午夜重置位移。

## 5. 计算方法

### 数据清洗

先校验必需字段、时间、缺失值、数值有限性、卫星数和 PDOP，再执行可选的质量筛选，最后执行坐标 3σ。不会用 0 填补缺测，也不会自动插值。

每一轮同时计算 X、Y、Z 三轴的均值 μ 和样本标准差 s（`ddof=1`）。某条记录任何一轴满足 `abs(value - μ) > 3s` 就剔除整条记录；恰好等于阈值时保留，标准差为零的轴不剔点。实现先减去固定原点，降低百万米 ECEF 数值计算的舍入影响。

默认仅执行一轮。如果增加 `--max-iterations`，每轮都在剩余数据上重新估计均值与标准差，直到无新增剔除或达到上限。少于 3 个样本不进行 σ 剔除；使用样本标准差时，不超过 10 个样本的 3σ 判据无法检出单个超限点，因此程序给出短样本提示。

全局 3σ 假设序列相对平稳。长期真实趋势、阶跃形变或成片粗差可能影响阈值，异常点过多也可能相互遮蔽。拒绝明细会保留原因，便于人工核查真实突变是否被当作粗差。两种后续优化见第 9 节。

### 站心坐标转换

WGS84 长半轴 `a=6378137 m`，扁率 `f=1/298.257223563`。从基准 ECEF 反算**大地纬度** φ 和经度 λ。令 `dX=X-X0`，`dY=Y-Y0`，`dZ=Z-Z0`：

```text
E = -sinλ·dX + cosλ·dY
N = -sinφ·cosλ·dX - sinφ·sinλ·dY + cosφ·dZ
U =  cosφ·cosλ·dX + cosφ·sinλ·dY + sinφ·dZ
沉降 = -U
```

乘 1000 后输出毫米：东向、北向、向上为各自正方向；沉降向下为正，负沉降表示抬升。极点经度约定为 0；地心和明显不合理尺度的基准坐标会被拒绝。沉降图倒置纵轴，使正沉降在图上向下。

公式参考：[ESA Navipedia：ECEF 与 ENU 坐标转换](https://gssc.esa.int/navipedia/index.php/Transformations_between_ECEF_and_ENU_coordinates)。ENU 竖向是椭球法线方向，不能直接当作经过大地水准面改正的水准高程。

### 可选三向位移阈值预警

独立模块 `alarm.py` 在清洗、坐标转换之后，两种滤波之前检测预警。判据为 **`abs(displacement_mm) > threshold_mm`**：绝对位移严格大于阈值才告警，恰好等于阈值不告警。被清洗剔除的记录不参与预警，也不会因滤波减弱峰值而漏掉原始位移的超限事件。

东向检查 `east_mm`，北向检查 `north_mm`，竖向检查 `settlement_mm`。竖向沉降为正、抬升为负，两者均按绝对值检查；例如竖向阈值为 2 mm 时，+3 mm 沉降和 −3 mm 抬升均告警，±2 mm 均不告警。阈值对应相对于统一基准的位移，不是相邻历元变化量或变化速率。

每个超限历元、每个超限方向各记录一条事件；连续超限会逐历元记录，同一历元三个方向超限会产生三条事件。三张时序图只在各图的**原始位移子图**中以红色三角形标记超限点，图例为“原始告警 (数量)”（无中文字体时为 `Raw alarms (数量)`）。滑动平均和卡尔曼子图展示对应滤波曲线，不承载告警标记；没有该方向告警时不显示告警图例。

### 三模式与共同口径

`none`、`moving_average`、`kalman` 分别选择清洗后原始位移、后向滑动平均和卡尔曼位移。本文“原始位移”均指**清洗后、尚未滤波的位移**，不包括已剔除的非法、质量不合格或粗差记录。两种滤波都保留历元、原始位移列和统一基准，不生成缺测点，不使用未来观测。

每份文件独立处理，文件内跨日连续滤波，再按既有分段方式统计；日分段不会重置滤波状态，也不会改变位移基准。所有模式都计算两种滤波用于比较；模式只决定选定输出序列，`summary.csv` 和告警仍使用原始位移。

明细始终新增 `east`、`north`、`up`、`settlement`、`horizontal`、`displacement_3d` 六种量各自的 `*_moving_average_mm` 和 `*_kalman_mm` 列。例如 `east_moving_average_mm` 与 `east_kalman_mm` 是两种方法的东向位移。选择 moving_average 或 kalman 时另有六个 `*_filtered_mm` 别名，等于对应方法列；选择 none 时不生成这些别名。水平和三维模长由各方法的滤波后分量重新计算，不直接平滑原模长。

### 后向滑动平均

当前点取自身及之前最多 `W-1` 个有效点的均值，默认 `W=5`，`min_periods=1`。开头不足窗口时使用已有点；窗口为 1 时等于原值，大于记录数时逐点使用截至当前的全部已有点。

窗口按**点数**而非时间长度计算。缺测和不等间隔采样会使同一窗口覆盖的实际时长变化，点之间仍等权。后向窗口可能滞后趋势、削弱峰值或摊平阶跃，因此不能仅以曲线变平滑判断效果。一般定义参考 [NIST：Single Moving Average](https://www.itl.nist.gov/div898/handbook/pmc/section4/pmc421.htm)。

### 卡尔曼滤波

本项目在 E、N、U 三个分量上分别使用二维常速度状态 `x=[d, v]`，位移 d 为 mm，速度 v 为 mm/day；沉降由滤波后 `-U` 得到。三轴共用参数值，但独立计算。相邻有效历元的真实间隔 `dt` 以天计：

```text
F = [[1, dt], [0, 1]]                 H = [1, 0]
Q = q * [[dt³/3, dt²/2], [dt²/2, dt]] R = r
x0 = [首点位移, 0]                    P0 = diag(r, pv)
```

Q 是连续白噪声加速度驱动下的离散过程协方差；q 的单位为 mm²/day³，不是每步固定的位移方差。首点用于初始化并原样输出，不重复更新。后续先按实际时间预测，再使用当前位移更新，协方差采用 Joseph 形式 `P=(I-KH)P_pred(I-KH)^T+KRK^T`。这是前向滤波，不进行使用未来数据的后向平滑。

q 必须是有限非负数（可为 0）；r 与 pv 必须是有限正数。默认 q=0.01、r=1.0、pv=1.0 仅供演示，没有从 PDOP 自动换算观测方差，也没有自动辨识参数。真实 dt 进入 F 和 Q，可处理不等间隔历元；长间断期间不补点，恢复观测后的结果仍受常速度假设影响。阶跃、加速、系统偏差或不合适参数都可能造成失配或滞后。

预测—更新及协方差调节的一般原理参考 [Welch 与 Bishop：An Introduction to the Kalman Filter（UNC 原论文，UT Austin 托管副本）](https://www.cs.utexas.edu/~pstone/Courses/393Rfall18/readings/Welch%2BBishop-TR-95.pdf)。本项目模型和参数是具体实现选择，不表示该资料验证过本项目效果。

### 如何比较结果

每个方向的图片固定为原始、滑动平均、卡尔曼三个并排子图，共享时间和位移尺度；选定模式的子图以“当前输出”标记，两个滤波子图保留浅色原始参考曲线。以相同文件、相同分段窗口对照 `filter_comparison.csv` 中的均值、标准差、峰值和 OLS 速率。整体标准差包含真实形变趋势，减小不能单独证明精度改善；还需检查峰值、转折时刻和真实异常保留情况。两种方法都不保证优于原始位移，也不自动校正多路径等系统误差。详细的 GNSS 边坡场景分析、参数说明和资料来源见 `FILTER_COMPARISON.txt`，每次运行会以它为模板，追加本次模式、窗口、卡尔曼参数和各文件三方向三组序列的整体统计，写入输出目录内的 `filter_comparison.txt`。

### 分段与统计

固定窗口从首个观测日的 00:00 起划分，**左闭右开**；窗口边界上的观测归入后一个窗口。空窗口不输出行。除了每段统计，还输出 `segment=overall` 的全时段统计；`--segment all` 只输出整体。

每个窗口分别计算 east（东向）、north（北向）、settlement（沉降）：

| 字段 | 含义 |
|---|---|
| source_file | 来源文件 |
| segment | 固定分段时长，或 overall |
| window_start / window_end | 分段窗口边界；overall 时为实际首末时刻 |
| start_time / end_time | 该段有效观测的实际首末时刻 |
| count / duration_days | 有效样本数 / 实际观测跨度（天） |
| direction | east、north、settlement |
| mean_mm / std_mm | 位移均值 / 样本标准差 |
| min_mm / max_mm | 有符号最小值 / 最大值 |
| max_abs_mm | 相对于统一基准的最大绝对位移 |
| net_change_mm | 本段最后位移减去最初位移 |
| rate_mm_per_day | 全部有效历元的普通最小二乘线性拟合速率 |
| endpoint_rate_mm_per_day | 净变化除以实际时间跨度，作为辅助端点速率 |
| raw_count / invalid_count | 整份文件原始记录数 / 非法记录数 |
| quality_count / outlier_count / cleaned_count | 整份文件质量剔除数 / σ 粗差数 / 保留数 |

主速率令 `t=(时间-本段首时刻)/86400秒`，按 `sum((t-mean(t))*(d-mean(d)))/sum((t-mean(t))²)` 计算，适用于非等间隔采样。单点的样本标准差和速率不可估计，CSV 留空，不能解释为 0。窗口的标准差包含真实形变趋势，并非剔除趋势后的观测噪声。表中的最大绝对位移不是段内峰峰值；需要段内范围可计算 `max_mm-min_mm`。

## 6. 输出说明与异常处理

主入口和 `run_batch` 在批次根目录写入批次 JSON 和错误 CSV，并在 `report/` 中生成 Word 监测分析报告；每个成功输入的完整结果放在独立子目录。批次根目录不汇总生成所有站点共用的 `summary.csv` 或 `alarm_log.csv`。

| 批次文件 | 内容 |
|---|---|
| batch_report.json | total_files、success_count、failed_count、status、results、errors、输入/输出位置、滤波模式、开始/结束时间，以及 batch_report_path、error_log_path |
| batch_errors.csv | 每条失败的 index、source_file、output_dir、error_type、message；无失败也写带表头的空文件 |
| summary_total.csv | 每个输入文件一行，汇总三向最大绝对位移、样本标准差、告警事件及历元数，失败文件注明原因 |
| report/monitoring_report.docx | 本次批处理的监测分析报告，随 `--output` 根目录变化 |

数据处理完成后的 `status` 为 success（非空且全部成功）、partial（部分成功）、failed（全部失败）或 empty（没有输入文件）。处理中报告会逐文件更新，`status=running` 表示尚未结束；程序被中断时也可能保留这一状态，不能视为完成。

`results` 只包含成功文件，每项保留底层处理报告，并增加 `index`、`source_file`、`output_dir`、`processing_report_path`；`errors` 包含与错误 CSV 一致的失败项。`index` 对应从 1 开始的处理进度，可能因中间文件失败而不连续。失败项中的 `source_file` 和 `output_dir` 定位输入及计划输出目录，`error_type` 和 `message` 记录异常类型与可读原因。

批次根字段 `input_dir` 为扫描目录，显式文件列表时为 `null`；`output_dir` 为输出根目录，`filter_mode` 为本次模式。`started_at`、`finished_at` 记录数据处理阶段的 UTC ISO 8601 时间，该阶段尚未完成时后者为 `null`；Word 报告是否完成另看 `report_status`。批次完成后先检查总报告和错误表，再进入成功文件的子目录查看结果。

Word 报告只使用本次 `batch_report.json` 的成功结果和错误记录，不扫描输出目录中的旧文件。内容包括监测与处理概况、原始位移 `overall` 统计表、三方向图、告警汇总和基于本次数据的工程分析。部分失败时列出失败清单；空批次或全部失败时也生成说明报告。告警与分析仍以清洗后未滤波的位移为依据，未设置阈值不代表监测对象安全。

批次 JSON 用独立字段记录文档生成状态：`report_status` 为 pending、generated 或 failed；`report_path` 在生成成功前为 `null`，成功后指向文档；`report_error` 为 `null` 或错误说明。数据处理的 `status` 含义保持不变，所以可能出现 `status=success` 但 `report_status=failed`。报告成功生成后原子替换同名旧文档；报告失败会保留已完成的数据产物和批次报告，旧 Word 文件若仍存在也不属于本次成功结果。

以下文件位于各输入的子目录，例如 `output/sample_1/`：

- `summary.csv`：该输入的分段和整体统计，始终使用清洗后未平滑的原始位移，UTF-8 BOM 编码，便于 Excel 打开。
- `alarm_log.csv`：该输入的逐历元、逐方向超限事件，UTF-8 BOM 编码；按时间、来源文件和方向排序。每次成功运行均写入，未设置任何阈值或没有超限时仍用带表头的空日志覆盖同名旧日志，避免误用历史告警。
- `selected_summary.csv`：当前所选模式的分段和整体统计，保留 `series` 字段，等于 `filter_comparison.csv` 中对应序列的子集。none 对应 `series=original`，其余模式与 series 同名。
- `filter_comparison.csv`：所有模式均生成，使用与 `summary.csv` 相同的统计口径，额外以 `series=original` / `moving_average` / `kalman` 区分三组，以 `source_file` 区分输入文件。按相同文件、方向和窗口比较。
- `filter_comparison.txt`：随本次输出附带的方法说明，由项目 `FILTER_COMPARISON.txt` 模板加上本次参数和整体均值、标准差、最大绝对位移、OLS 速率生成。模板保持不变。
- `*_displacements.csv`：保留记录、ECEF 坐标、来源记录号、原始位移和第 5 节列出的两种方法列；位移均为 mm。非 none 模式另增六个 `*_filtered_mm` 别名，原始列保持不变。
- `*_rejected.csv`：被拒绝记录及 `reason` 原因，`stage` 为 validation、quality 或 sigma。无拒绝记录时仍生成带表头的空文件。
- `processing_report.json`：记录本次所选模式、窗口、卡尔曼参数、时间和坐标约定、各文件计数、实际基准和输出路径；`parameters.plot_settings` 记录实际绘图尺寸、分辨率和字号。所有模式的 `summary_path`、`selected_summary_path`、`filter_comparison_path`、`filter_explanation_path` 分别指向原始统计、选定统计、三组对比表与本次对比说明，均非 `null`。
- `*_east.png`、`*_north.png`、`*_settlement.png`：三张图片（初始为 16.5×4.5 英寸、180 dpi，可在配置中调整），每张固定为原始、滑动平均、卡尔曼三个并排子图；只有原始子图显示红三角告警。沉降三栏均向下为正。有中文字体时采用中文；无中文字体时自动使用英文。

各文件的 `processing_report.json` 中，`parameters` 的滤波字段可按下表读取；none 模式仍记录用于比较的窗口和卡尔曼参数。

| 字段 | 含义 |
|---|---|
| filter_mode / selected_series | 所选模式 / 所选统计序列；none 对应 original |
| enable_filter | 兼容字段；当前模式不是 none 时为 true，不表示是否生成三组对比 |
| filter_method | none、trailing_moving_average 或 constant_velocity_kalman，与所选模式对应 |
| filter_window / filter_min_periods | 滑动平均窗口点数 / 启动窗口最少点数（固定为 1） |
| comparison_series | 固定为 original、moving_average、kalman 三组 |
| kalman_process_noise | q，单位 mm²/day³ |
| kalman_measurement_noise | r，单位 mm² |
| kalman_initial_velocity_variance | pv，单位 (mm/day)² |
| kalman_time_unit / kalman_state | day / [displacement_mm, velocity_mm_per_day]，说明内部时间和状态；状态速度不作为明细列输出 |

三组统计中的 `rate_mm_per_day` 都是对各自位移序列重新计算的 OLS 拟合速率，不是直接导出的卡尔曼内部速度状态。

`alarm_log.csv` 的字段与单位如下。每条事件同时保留三个方向的原始位移，便于核对同一历元的形变：

| 字段 | 含义与单位 |
|---|---|
| source_file | 来源 CSV 文件名 |
| source_row | 原 CSV 记录序号，包含标题；无单位 |
| time | 该历元时间，沿用输入的统一时间标准，无时区 |
| x / y / z | 该历元原始 ECEF 坐标，单位 m；不是相对于基准的坐标差 |
| direction | 超限方向：east、north、vertical；vertical 对应沉降/抬升 |
| east_mm / north_mm / settlement_mm | 清洗后未滤波的东向、北向、沉降位移，单位 mm；保留正负号 |
| displacement_mm | 本条事件对应方向的有符号位移，单位 mm；vertical 使用 settlement_mm |
| threshold_mm | 本条事件对应方向的阈值，单位 mm |
| exceedance_mm | 超限差值 `abs(displacement_mm) - threshold_mm`，单位 mm；事件中始终大于 0 |

各文件的 `processing_report.json` 顶层 `alarm_log_path` 指向该文件本次日志，`alarm_count` 为方向事件数；若直接调用底层 `run_pipeline` 合并多文件，它是该次底层调用的全部方向事件总数。`results` 内每个文件的 `alarm_count` 为该文件方向事件数，`alarm_point_count` 为至少一个方向超限的不同历元数；同一历元三向超限计 3 条事件、1 个历元。`parameters.alarm_thresholds_mm` 记录 east、north、vertical 三个阈值，未启用方向为 `null`；`alarm_basis="cleaned_unfiltered_displacement"` 和 `alarm_rule="abs(displacement_mm) > threshold_mm"` 记录检测口径。

文件不存在、空文件、缺列、格式错误、非法日期、重复历元、NaN/Inf、无有效观测等输入问题会使该文件失败；主入口显示失败原因、记录到批次错误表，然后继续其他文件；可预期的单文件读写错误也按此处理。默认非法行使所属文件失败；`--on-invalid drop` 只跳过记录级错误，缺列或整份数据无效仍按文件失败处理。

模式、窗口、噪声、阈值等公共配置错误及输出路径冲突在逐文件处理前检查，整批停止且不写本次数据结果，已有批次报告也不会更新；本次错误写入运行日志，此时应先查看本次日志、错误输出和退出码。CLI 只有非空批次全部处理成功且总表、Word 报告均生成成功时返回 0；部分失败、全部失败、没有 CSV、总表或报告生成失败时返回 1；命令语法错误由 argparse 返回 2。批次报告自身无法写入等输出错误也会报错，不能把已有目录视为本次完成依据。

`source_row` 是包含标题的 CSV 记录序号；普通一条记录一行时就是文件行号。含多行引号字段时不等于物理行号。重复历元全部拒绝，不擅自保留其中一条。

重复运行会覆盖相同名称的**生成文件**，不改写输入，也不清空已有目录或删除用户文件。失败文件的子目录可能保留前次产物，磁盘写入中途失败也可能留下部分文件；这些均不代表本次成功，应以本次 `batch_report.json` 为准。希望保留完整历史时，请使用新的 `--output` 根目录。

底层 `run_pipeline` 保留原有整体处理方式：先完成该调用全部输入的校验和计算，再将结果写到传入的单一目录；其中的多文件主干必须不同，遇到错误会抛出异常。不要把项目根目录本身传给它作为输出目录，以免 `filter_comparison.txt` 与 Windows 下的 `FILTER_COMPARISON.txt` 模板同名冲突。模板随项目分发，运行时必须可读。

每个成功文件都会更新其子目录中的 `selected_summary.csv`、三组 `filter_comparison.csv` 和方法说明 `filter_comparison.txt`，包括 none 模式。每次完成的批次也会更新批次报告和错误表；没有失败时空错误表覆盖旧错误记录。

## 7. 自动化测试与样例

新克隆的仓库需要先生成两类模拟数据，再运行统一测试入口。在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe generate_samples.py
.\.venv\Scripts\python.exe generate_extreme_data.py
.\.venv\Scripts\python.exe test_case.py
```

`test_filter_optimized.py` 和 `test_processing_optimized.py` 引用 `performance/baseline_20261125/` 中的基线源码，因此需保留该目录的源码文件。常规功能测试不依赖未发布的历史性能结果。测试是否通过以本次运行的退出码和末尾汇总为准，历史记录不代表当前环境的验证结果。

脚本自动运行测试，逐项打印通过/失败，末尾显示总计；失败时非零退出。测试使用临时目录，不覆盖用户的 `output`。覆盖数据读取与异常分支、3σ、坐标转换、日分段、非等间隔速率、绘图文件、汇总 CSV 以及两组样例的端到端流程。

预警测试覆盖手算边界（等于不告警）、正负超限、连续与同历元多方向事件、方向独立启用、非法阈值和输入、空日志覆盖旧日志及输入文件保护。两组样例验证不同滤波模式的预警完全一致，并核对日志坐标、位移、超限差值和事件/历元计数；绘图测试核对红三角位置、图例及沉降轴方向；CLI 测试核对三向参数传递和中文错误提示。

批处理测试覆盖目录扫描与大小写扩展名、单文件输出隔离、进度顺序、损坏和缺失输入继续处理、空目录与全部失败、重复路径去重、同名目录稳定性、公共配置提前拒绝、输入路径保护、旧错误清空以及 CLI 退出状态。

Word 报告测试核对正文五部分、原始与所选统计数值、两文件六张图片实际嵌入、告警阈值及事件数、空批次和全部失败说明、旧结果隔离，以及缺图或文档写入失败时的数据保留和退出状态；还验证报告保留目录与输入硬链接保护。报告无需 Word 或 WPS 即可生成，测试也不依赖它们。

滤波测试覆盖独立手算卡尔曼递推、单点与常量序列、因果性、不等间隔与缺测、参数边界和原始数据保留；核对三模式选择、三组统计独立复算、三栏图及各模式告警一致性，并在固定随机种子的已知趋势模拟中比较 RMSE。两组样例对照各方向整体均值、样本标准差、最大绝对位移和 OLS 速率；模拟中的误差表现不保证可推广到真实站点，也不以“滤波后数值更小”作为普遍精度提升的判断标准。

配置测试覆盖运行时读取、CLI/API 覆盖、显式 `None`、固定/自动基准切换、自定义报告目录重名保护、非法尺寸提前拒绝、PNG 实际像素尺寸，以及从其他工作目录启动时配置路径与 CLI 路径的不同解析规则。

测试包含独立可手算基准：赤道的 ECEF 轴对应关系、纬度 45° 站点的固定预期位移、非均匀时间 `[0,1,3]` 天的 OLS 速率，避免只用同一个转换实现生成期望答案。

两组 CSV 均为**模拟数据**：第一组给出已知线性趋势，便于核对均值和速率；第二组用于展示噪声与粗差剔除。精确点数、时间、固定基准与粗差索引见 `sample_data/metadata.json`。可用 `python generate_samples.py` 重新生成；这会覆盖两份样例，勿将自己的原始数据保存为同名样例。

## 8. 模块调用

批量入口与 CLI 一致，默认扫描 `config.INPUT_DIR`（初始为项目 `sample_data`），并隔离每个输入的输出：

```python
from main import run_batch

batch = run_batch(
    output_dir='output_batch',
    filter_mode='kalman',
    filter_window=5,
    east_threshold=5,
    north_threshold=3,
    vertical_threshold=1.5,
)
print(batch['status'], batch['success_count'], batch['failed_count'])
print(batch['batch_report_path'])
print(batch['error_log_path'])
print(batch['report_status'], batch['report_path'])
```

`run_batch(input_files=None, output_dir=…, input_dir=None, **pipeline_options)` 接受与底层相同的清洗、滤波、统计和预警选项，省略输出目录及处理参数时动态读取 `config.py`。可用 `input_dir='data/stations'` 替换默认扫描目录，或用 `input_files=[...]` 提供明确路径；显式输入文件优先。公共配置错误直接抛出异常；逐文件输入错误记录在返回报告中，其他文件继续处理。

`run_batch` 完成逐文件处理后自动调用 Word 报告模块；也可基于同一批次结果独立生成：

```python
from report_generator import generate_monitoring_report

path = generate_monitoring_report(batch)
print(path)
```

需要原有单一输出目录和多文件合并统计时，可直接调用底层 `run_pipeline`；它不执行目录扫描、子目录隔离、逐文件容错或自动 Word 报告：

```python
from main import run_pipeline

report = run_pipeline(
    input_files=['sample_data/sample_1.csv'],
    output_dir='output_alarm',
    reference_xyz=(6378137, 0, 0),
    segment='1D',
    filter_mode='kalman',
    filter_window=5,
    kalman_process_noise=0.01,
    kalman_measurement_noise=1.0,
    kalman_initial_velocity_variance=1.0,
    east_threshold=5,
    north_threshold=3,
    vertical_threshold=1.5,
)
print(report['summary_path'])  # 始终为原始位移统计
print(report['selected_summary_path'])
print(report['filter_comparison_path'])
print(report['filter_explanation_path'])
print(report['alarm_log_path'])
print(report['alarm_count'])  # 方向事件总数
```

`run_pipeline` 省略模式时读取 `config.FILTER_MODE`（初始为 none）。旧 `enable_filter=True` 解析为 moving_average，False 解析为 none，显式旧开关同样覆盖配置；显式 `filter_mode` 与旧布尔参数不一致时会拒绝。新代码宜只传 `filter_mode`。窗口与卡尔曼参数影响各自对比序列，单独设置参数不会切换模式。

预警参数省略时读取配置中的三个阈值（初始均为 None）；API 显式传入 `east_threshold=None` 等可关闭对应方向。设置时使用有限正数，单位 mm；即使全部为 `None`，成功运行仍输出本次的空 `alarm_log.csv`。

各模块也可独立导入。`data_clean.read_gnss_csv`、`filter_quality` 和 `sigma_clip` 均返回 `(有效记录, 拒绝记录)`；`coord_transform.transform_displacements` 返回 `(位移表, 基准元数据)`；`stats_calc.calculate_statistics` 返回长表；`plot_draw.plot_displacements` 返回三张图片路径。

两种独立滤波函数接收包含 `time`、`east_mm`、`north_mm`、`up_mm`、`settlement_mm` 的非空 DataFrame；时间必须无时区、严格升序且无重复，位移必须有限。它们保留输入列、索引与记录数，返回副本。

- `moving_average(displacements, window_size=5)`：新增六个 `*_moving_average_mm` 列，并保留旧 API 的六个 `*_filtered_mm` 同值别名；窗口必须是非布尔正整数。
- `kalman_filter(displacements, process_noise=0.01, measurement_noise=1.0, initial_velocity_variance=1.0)`：新增六个 `*_kalman_mm` 列，不自动改写已有 `*_filtered_mm`。API 噪声参数必须是实数，拒绝字符串和布尔值；单位与范围见第 5 节。
- `validate_kalman_parameters(process_noise=0.01, measurement_noise=1.0, initial_velocity_variance=1.0)`：返回 `(q, r, pv)` 浮点数元组。

`run_pipeline` 负责按所选模式设置或移除 `*_filtered_mm`，直接串联上述两个函数时没有这一步模式选择。独立使用 `plot_displacements(data, output_dir, prefix='gnss', alarms=None, filter_mode='none')` 必须提供 time、东/北/沉降原始三列及两种方法的同三方向六列。绘图函数不调用滤波算法；`filter_mode` 只标记当前输出子图，不改写数据。

`alarm.validate_thresholds(east_threshold=None, north_threshold=None, vertical_threshold=None)` 返回以 east、north、vertical 为键的阈值字典，值为 `float` 或 `None`。`alarm.detect_alarms` 可独立检查单站清洗后的位移表，返回第 6 节的事件 DataFrame，不修改输入：

```python
from pathlib import Path
from data_clean import read_gnss_csv, sigma_clip
from coord_transform import transform_displacements
from alarm import detect_alarms
from displacement_filter import moving_average, kalman_filter
from plot_draw import plot_displacements

# 在项目目录运行：先读入、清洗、转换，再检查原始位移。
valid, _ = read_gnss_csv('sample_data/sample_1.csv')
cleaned, _ = sigma_clip(valid)
displacements, _ = transform_displacements(cleaned)
alarms = detect_alarms(
    displacements,
    east_threshold=5,
    north_threshold=3,
    vertical_threshold=1.5,
    source_file='sample_1.csv',
)
output = Path('output_api')
output.mkdir(exist_ok=True)
alarms.to_csv(output / 'alarm_log.csv', index=False, encoding='utf-8-sig')
comparison = kalman_filter(moving_average(displacements, window_size=5))
plot_displacements(comparison, output, prefix='sample_1', alarms=alarms,
                   filter_mode='none')
```

非空输入必须包含 `time`、`x`、`y`、`z`、`east_mm`、`north_mm`、`settlement_mm`，坐标与位移必须有限，时间不得缺失、重复或带时区；允许输入乱序，输出按时间排序。`source_row` 可选，缺少时日志中该列为空。空 DataFrame 或无告警时返回具有固定表头的空表。`plot_displacements(..., alarms=alarms)` 只绘制传入事件，不重新计算阈值；绘制多个站点时应分别传入对应站点的事件表。

## 9. 两种后续优化方案对比

以下为可选演进方案；当前交付版使用前文的原始坐标 3σ 与普通最小二乘口径，并提供滑动平均和常速度卡尔曼的三模式比较。两种滤波不改变粗差判别方法，也不等同于下面的质量控制与趋势建模方案。

| 对比项 | 方案 A：改进质量控制与趋势建模 | 方案 B：分块读取与流式统计 |
|---|---|---|
| 核心做法 | 增加滚动中位数/MAD 初筛，在去趋势残差上执行 3σ；保留原始与标记序列，必要时增加经过标定的加权回归 | 用 pandas chunksize 分块；第一遍以稳定的在线算法计算全局均值/方差，后续遍历按一致阈值剔除、转换和累计统计；绘图单独降采样 |
| 主要优点 | 减轻长期趋势和成片粗差对阈值的影响；对不同观测质量更有针对性 | 显著降低大文件的内存需求；适合多站点、百万级记录批处理；统计使用全部有效点 |
| 主要缺点 | 需要确定窗口和趋势模型；真实突变可能被误判；PDOP 不是直接的位移误差方差，权重需要标定 | 代码与边界状态管理更复杂；增加磁盘遍历；迭代 3σ 需更多遍历，乱序和重复时间需额外处理 |
| 验证重点 | 用独立标签分别评估漏检、误剔和真实阶跃保留率，不能只看曲线更平滑 | 与当前版逐项比对保留行、基准、均值、样本标准差、OLS；确保分块边界不截断统计窗口 |
| 合适场景 | 长期观测、观测质量变化明显、需要区分仪器异常与真实变形 | 数据量超过内存或需要自动处理大量站点 |
| 依赖与代价 | 仍可只用现有三个库；主要成本是模型与阈值验证 | 仍可只用现有三个库；主要成本是工程复杂度和 I/O |

若当前问题是粗差误判，优先方案 A；若当前问题是内存和吞吐量，优先方案 B。两者可分阶段结合。分块方案应要求输入已排序，先确认最早保留历元以固定基准；绘图降采样只能作用于显示，不能代替全量统计或掩盖峰值。


## 10. 性能优化与极端稳定性验证

本次优化保留原有三模式、尾随滑动平均、常速度卡尔曼、单轮 3σ、样本标准差、OLS 速率和原始位移告警口径。代码的关键优化点以“性能优化”注释标注：

- `displacement_filter.py`：在三轴采用相同模型、噪声和时间间隔的前提下，共享协方差与卡尔曼增益，保留各轴独立状态；把固定 2×2 矩阵操作展开为标量 Joseph 更新，并逐历元校验有限性。
- `stats_calc.py`：复用三轴数值数组和时间索引，以整数窗编号枚举实际有观测的窗口，减少逐行 Timestamp 与 groupby 开销；极长时间差使用 Python 整数兜底，避免 int64 回绕。
- `data_clean.py`：仅为非法行分配理由列表；全有效且已排序数据跳过多余筛选/排序；默认质量筛选、迭代 3σ 减少中间对象。
- `alarm.py`、`plot_draw.py`：仅复制必需列，绘图跳过无必要的排序；仍绘制全部观测与原始告警点，不降采样。
- `report_generator.py`：逐行校验并聚合告警，统计只保留整体行，文件重名用一次计数；DOCX 仍包含原有五部分、数值表和真实三栏图。

主程序保留逐文件隔离、顺序进度与失败续跑；坐标转换保留已有 NumPy 批量运算。优化没有增加运行依赖。优化回归与其他测试统一由 `test_case.py` / `test.cmd` 执行。部分集成单测使用有效小 PNG 控制耗时；实际批处理使用配置指定的图片尺寸、DPI 和 DOCX 报告。

### 10.1 极端数据

运行 `generate_extreme_data.py` 后生成的 `extreme_data/manifest.json` 记录随机种子 20261125、每份数据 SHA256、原始记录序号、注入类型/幅度和模拟真值公式。10 个 CSV 共 18473 行，全部为模拟数据：

| 文件主干 | 行数 | 测试内容 |
|---|---:|---|
| 01_heavy_outliers | 12000 | 3600 条成片和离散坐标粗差，占 30% |
| 02_mixed_invalid | 4000 | 650 条缺失、非法时间/质量字段、重复时间等；另含异常坐标 |
| 03_extreme_magnitude | 24 | 1e300 量级有限值触发数值防护 |
| 04_implausible_ecef | 24 | 半径约 2000 km 的有限坐标，观察工程语义校验边界 |
| 05_all_invalid | 16 | 全部无有效记录 |
| 06_empty | 0 | 空文件 |
| 07_malformed_width | 3 | CSV 字段宽度损坏 |
| 08_gaps_short | 5 | 长缺测和短序列 |
| 09_single_epoch | 1 | 单历元 |
| 10_valid_tail | 2400 | 坏文件之后仍需完成的正常数据 |

```powershell
.\.venv\Scripts\python.exe generate_extreme_data.py
.\.venv\Scripts\python.exe main.py --input-dir extreme_data --output output/extreme_kalman --on-invalid drop --filter-mode kalman --segment 1D --east-threshold 5 --north-threshold 3 --vertical-threshold 1.5
```

生成器对相同内容可重复调用；遇到不匹配的已有文件会拒绝覆盖。需要其他种子时请指定新的输出目录，参数见 `--help`。不要将实际观测数据放入此模拟数据目录。

`--on-invalid drop` 只移除可定位的非法记录；空文件、字段结构损坏、全无效和无法稳定计算的数据仍整文件失败。极端批次应出现 `partial`，CLI 返回 1，并生成 `batch_errors.csv` 与 Word 报告；这表示故障用例被记录并跳过，需结合成功清单和后续正常文件结果判断稳定性。默认 `raise` 会拒绝含非法行的整份文件。更换 `--filter-mode none` 或 `moving_average` 可复核另外两种模式。

### 10.2 历史性能基准与发布范围

`benchmark_performance.py` 保留优化前后比较的测量方法：两版使用相同输入，各场景在独立子进程中预热后重复计时，比较墙钟中位数，并核对 CSV 数值与处理状态。计时覆盖读取、清洗、三种滤波、统计、图像、告警和报告生成，不包含导入、预热及事后比对。

**本仓库不包含历史性能输入、测试日志或实测结果归档，不能在新克隆后直接运行该脚本复现历史计时。** 脚本会校验 `performance/baseline_20261125/snapshot_manifest.json` 中每个文件的摘要，其中包括未发布的基线 CSV 和历史测试报告。仅重新生成根目录的样例数据不能补齐该归档。

仓库保留基线源码供常规优化回归测试使用，并保留 `benchmark_performance.py` 和 `performance/build_report.py` 供了解测量与报告流程。重跑历史基准或重建性能报告前，需要恢复与清单匹配的完整基线和相应历史输入、JSON 结果及测试日志；不得通过删除校验条目来冒充原始基准复现。

不同机器、字体、磁盘缓存、数据规模、告警密度和 `config.py` 参数都会影响耗时。函数级提速不等于端到端提速；不同配置下的结果不宜直接比较。项目未据此宣称支持百万点数据或实时处理，也未提供峰值内存测试结论。

### 10.3 已知边界

大量成片粗差会抬高普通 3σ 的均值/标准差并造成漏检；三种滤波无法代替粗差识别。当前 ECEF 检查也不等同于站点物理位置与单位的完整校核，有限但错误的坐标可能通过。正式工程应结合站点基准、合理坐标范围和观测质量复核，可通过第 10.1 节的模拟数据检查这些边界。

单历元保留空标准差和空速率；长缺测不插值，也不保证卡尔曼预测具有工程可信度。已修复跨世纪纳秒差溢出，但固定窗口仍受 pandas 支持的时间范围限制。读取和图形仍处理全量数据，报告汇总仍保存去重历元集合；本次优化降低重复计算和临时对象开销，尚未改造成分块流水线。

实际污染用例中，3600 条注入粗差全部保留；约 2000 km 半径的异常 ECEF 文件也全部保留。这是已记录的算法/校验边界，不能把“执行成功”解释为数据可信。高密度告警图会发生标记重叠，应依据源行号查阅告警日志；大量文件下路径与硬链接保护、累计 JSON 检查点仍可能产生近 O(F²) 开销，尚未开展千文件压力试验。


## 11. 集中配置 config.py

只修改项目根目录的 `config.py`，保存后重新运行 `python main.py` 或双击 `run.cmd` 即可使用新参数，无需修改业务模块。配置是普通 Python 文件，字符串需要引号，关闭可选项使用 `None`，布尔值使用 `True` / `False`。已导入模块的函数也在调用时读取当前配置对象；若是在编辑磁盘文件，请重新启动程序使文件重新加载。

优先级为 **命令行/函数显式参数 > config.py**。所有处理模块使用同一配置：`main.py`、`data_clean.py`、`coord_transform.py`、`displacement_filter.py`、`alarm.py`、`stats_calc.py`、`plot_draw.py`、`report_generator.py`。两组模拟数据生成器也从配置读取各自输出路径。WGS84 物理常量、输入字段名、三栏结构及算法公式不作为运行参数调整；冻结的历史基线保留原版本。

### 11.1 路径和报告

| 配置项 | 初始值 | 含义与约束 |
|---|---|---|
| `PROJECT_DIR` | 自动计算为 config.py 所在目录 | 配置相对路径的基准，通常无需修改 |
| `INPUT_DIR` | `'sample_data'` | 默认扫描的原始 CSV 文件夹，只扫描直接子层，不递归 |
| `OUTPUT_DIR` | `'output'` | 批次输出根目录；每个原始文件仍使用独立子目录 |
| `LOG_DIR` | `log` | 每批独立运行日志目录；相对路径以项目目录为准，不随 `--output` 改变 |
| `REPORT_SUBDIR` | `'report'` | 输出根目录中的报告文件夹，只能填一个简单目录名，不允许路径分隔符、`..`、系统保留名称或批次结果文件名 |
| `REPORT_FILENAME` | `'monitoring_report.docx'` | 报告文件名，必须是简单名称并以 `.docx` 结尾，不允许目录或系统保留名 |
| `SAMPLE_DATA_DIR` | `'sample_data'` | `generate_samples.py` 的模拟数据生成目录；独立于实际输入目录，原生成器仍会覆盖同名样例 |
| `EXTREME_DATA_DIR` | `'extreme_data'` | `generate_extreme_data.py` 的生成目录，保留原有非匹配内容拒绝覆盖规则 |

路径可用字符串或 `Path` 对象。**配置内相对路径始终以 PROJECT_DIR 为基准**；命令行或函数显式传入的相对路径仍以当前工作目录为基准。需要使用绝对路径时，请填写自己电脑上实际存在的目录。报告默认位置为 `OUTPUT_DIR / REPORT_SUBDIR / REPORT_FILENAME`；独立调用 `generate_monitoring_report(batch, output_dir=...)` 时，显式参数仍代表完整报告目录，文件名来自配置。报告目录与 CSV 主干重名时自动加摘要后缀隔离，既有路径/硬链接保护继续生效。

### 11.2 滤波与预警

| 配置项 | 初始值 | 含义、单位和取值 |
|---|---|---|
| `FILTER_MODE` | `'none'` | 正式输出序列：`none` 不滤波、`moving_average` 滑动平均、`kalman` 卡尔曼；三种模式始终生成全部三栏比较 |
| `FILTER_WINDOW` | `5` | 尾随滑动平均窗口，单位为有效观测点数，必须为正整数，不能用布尔值；开头不足窗口使用已有点 |
| `KALMAN_PROCESS_NOISE` | `0.01` | 连续白噪声加速度谱密度 q，mm²/day³，有限非负数，可为 0 |
| `KALMAN_MEASUREMENT_NOISE` | `1.0` | 观测噪声方差 R，mm²，有限正数 |
| `KALMAN_INITIAL_VELOCITY_VARIANCE` | `1.0` | 初始速度方差，(mm/day)²，有限正数 |
| `EAST_THRESHOLD_MM` | `None` | 东向绝对位移阈值，mm；有限正数启用，None 关闭 |
| `NORTH_THRESHOLD_MM` | `None` | 北向绝对位移阈值，mm；有限正数启用，None 关闭 |
| `VERTICAL_THRESHOLD_MM` | `None` | 竖向阈值，mm；沉降/抬升均取绝对值，有限正数启用，None 关闭 |

告警仍按清洗后**未滤波**位移的 `abs(位移) > 阈值` 判断，等于阈值不告警。修改滤波模式不会改变告警依据。配置中的卡尔曼数值和下方阈值例子用于演示，现场参数仍需按测站与工程要求确定。

### 11.3 读取 清洗 基准与统计

| 配置项 | 初始值 | 含义与约束 |
|---|---|---|
| `INPUT_ENCODING` | `'utf-8-sig'` | 输入 CSV 文本编码，兼容 UTF-8 BOM；可改为 `'gb18030'` 等 |
| `ON_INVALID` | `'raise'` | `'raise'` 遇非法行拒绝整份文件；`'drop'` 剔除并记录非法行；结构损坏和无有效数据仍拒绝整文件 |
| `MIN_SATELLITES` | `None` | 最小卫星数，含边界，非负整数；None 不额外筛选 |
| `MAX_PDOP` | `None` | 最大 PDOP，含边界，有限正数；None 不额外筛选 |
| `SIGMA` | `3.0` | 均值±倍数×样本标准差的粗差倍数，有限正数 |
| `MAX_ITERATIONS` | `1` | σ 剔除最多迭代轮数，正整数；每轮在保留点上重估阈值 |
| `REFERENCE_XYZ` | `None` | None 使用每文件首个有效历元；或 `(X, Y, Z)` 固定米制 WGS84 ECEF 基准，须为三个有限值并通过现有坐标检查 |
| `STAT_SEGMENT` | `'1D'` | 正固定时间窗，例如 `'1D'`、`'6h'`、`'30min'`；`'all'` 仅统计整体。不支持月/年等非固定周期 |

None 的语义不会因配置中设置了值而丢失：函数省略参数才读取配置，**显式传入 None** 可关闭对应告警/质量阈值，或恢复首历元参考点。例如 `run_batch(east_threshold=None, reference_xyz=None)`。对窗口和噪声等必需数值，显式 None 仍属于非法值。

### 11.4 绘图尺寸 分辨率与字体

| 配置项 | 初始值 | 含义与约束 |
|---|---|---|
| `PLOT_FIGSIZE` | `(16.5, 4.5)` | 整张三栏图的 `(宽, 高)`，单位英寸，两个有限正数，不是单个子图尺寸 |
| `PLOT_DPI` | `180` | PNG 分辨率，正整数；像素尺寸约为宽高英寸数×DPI |
| `PLOT_FONT_CANDIDATES` | Microsoft YaHei、SimHei、Noto Sans CJK SC、Source Han Sans CN、SimSun | 按配置元组中的完整名称顺序选择已安装中文字体；均不可用时使用英文标签与 DejaVu Sans。可用空元组强制英文回退 |
| `PLOT_FONT_SIZE` | `10` | 基础字体大小，pt |
| `PLOT_TITLE_SIZE` | `15` | 整张图片总标题字号，pt |
| `PLOT_PANEL_TITLE_SIZE` | `12` | 三个子图的标题字号，pt |
| `PLOT_LABEL_SIZE` | `10` | 坐标轴标题字号，pt |
| `PLOT_LEGEND_SIZE` | `9` | 图例字号，pt |
| `PLOT_TICK_SIZE` | `9` | 刻度及日期附加说明字号，pt |

所有字号必须为有限正数，图像宽、高换算后均须至少为 1 像素。初始图像为约 2970×810 像素；例如 `(12, 4)` 与 DPI 150 得到约 1800×600 像素。缩小尺寸时可同步调整字号；增大尺寸或 DPI 会增加渲染耗时与内存。Word 报告保持既有页面版式，嵌入图片按比例限制在 26.5 cm 宽、7.25 cm 高以内，避免改变图形宽高后挤出双图页面。

非法窗口、绘图尺寸/DPI、报告目录名等会在批次输出创建前报错。各文件 `processing_report.json` 的 `parameters` 记录实际滤波、阈值、清洗和分段配置，`plot_settings` 记录实际图形设置；报告中使用本批结果的实际参数，不把配置文件后来修改的值当成本次已运行参数。

### 11.5 修改示例与临时覆盖

例如在 `config.py` 中编辑以下现有赋值，其余项保持需要的设置：

```python
INPUT_DIR = 'sample_data'
OUTPUT_DIR = 'output_custom'
REPORT_SUBDIR = 'analysis_report'
FILTER_MODE = 'kalman'
FILTER_WINDOW = 7
EAST_THRESHOLD_MM = 5.0
NORTH_THRESHOLD_MM = 3.0
VERTICAL_THRESHOLD_MM = 1.5
PLOT_FIGSIZE = (12, 4)
PLOT_DPI = 150
```

然后直接运行主程序即可。只想临时覆盖这一次运行，可使用：

```powershell
python main.py --filter-mode moving_average --filter-window 3 --output output_once
python main.py --disable-east-alarm --north-threshold 4 --disable-vertical-alarm
python main.py --auto-reference
```

`--disable-east-alarm`、`--disable-north-alarm`、`--disable-vertical-alarm` 会显式关闭对应配置阈值，不能与同方向 `--*-threshold` 同时使用；`--auto-reference` 覆盖配置中的固定参考坐标，不能与 `--reference` 同时使用。旧 `--enable-filter` / `--disable-filter` 仍可覆盖配置的默认模式。API 参数覆盖同理，例如 `moving_average(data, window_size=3)`、`run_pipeline(files, output_dir, filter_mode='none', east_threshold=None)`。

配置回归测试覆盖动态默认值、显式覆盖与 None、不同启动目录、只修改隔离副本中的 config.py 后运行新解释器、自定义报告目录冲突保护、非法配置提前拒绝及真实 PNG 像素尺寸。测试不修改项目配置，不写入用户的默认输出目录。

## 12. 分级日志与批次汇总总表

照常运行 `python main.py` 即可自动生成两类新增产物，无需安装额外依赖。日志使用 Python 标准库 `logging`。

### 12.1 运行日志

每次 `run_batch` 调用在 `config.LOG_DIR`（初始为项目 `log`）建立独立的 `gnss_时间戳_唯一标识.log`，UTF-8 编码，不覆盖以前的日志。控制台保留 `[处理 当前序号/总数]` 进度，增加时间与级别。日志路径同时写入本批 `batch_report.json` 的 `log_path`。

| 级别 | 记录内容 |
|---|---|
| INFO | 批次开始、逐文件进度与完成、总表/报告路径、批次统计 |
| WARNING | 非法行/质量筛选/粗差剔除数量、位移超限事件、短样本等模块警告、没有 CSV |
| ERROR | 单文件处理失败、总表或 Word 报告生成失败、批次环境或公共参数错误 |

文件失败仍继续处理后续文件；ERROR 不必然表示整批中止，应结合批次状态查看。日志创建失败时停止本批并报告错误，避免无日志地继续运行。命令行语法错误仍由 argparse 输出并返回 2，`--help` 不启动批处理。每批结束自动关闭日志文件，重复调用不会叠加 handler 或重复打印。单独调用底层 `run_pipeline` 不创建批次日志。

### 12.2 `summary_total.csv`

批处理完成后在实际输出根目录写入 `summary_total.csv`（UTF-8 BOM，可供 Excel 打开），只汇总本次输入清单，不扫描历史输出。与处理顺序一致，每个去重后的输入文件占一行；同名文件用 `source_file` 绝对路径区分。

| 字段 | 含义 |
|---|---|
| `source_file` / `file_name` | 原始文件绝对路径 / 文件名 |
| `status` | `success` 或 `failed`，成功与失败都列入总表 |
| `filter_mode` | 本批正式输出模式：`none` / `moving_average` / `kalman` |
| `statistics_series` | 固定为 `original`，表示清洗后未滤波的原始位移统计，与告警口径一致 |
| `raw_count` / `cleaned_count` | 输入记录总数 / 清洗后保留数量 |
| `east_max_abs_mm` / `east_std_mm` | 东向全时段最大绝对位移 / 样本标准差，mm |
| `north_max_abs_mm` / `north_std_mm` | 北向全时段最大绝对位移 / 样本标准差，mm |
| `settlement_max_abs_mm` / `settlement_std_mm` | 竖向（沉降为正）全时段最大绝对位移 / 样本标准差，mm；最大绝对值包含抬升 |
| `alarm_count` | 三方向超限事件总数，同一历元多方向分别计数 |
| `alarm_point_count` | 存在任一超限方向的不同历元数 |
| `error_type` / `error` | 失败类型与原因；成功时为空 |

最大位移来自 `summary.csv` 的 `overall.max_abs_mm`，为相对于该文件所用基准的最大绝对值，不是首末净变化；标准差为 `ddof=1`，包含真实变化趋势，不能单凭标准差比较滤波精度。滤波模式不会改变本总表的原始统计口径；所选滤波结果仍见各文件 `selected_summary.csv`。

告警数为 0 也可能因为阈值未启用，须结合各文件 `processing_report.json` 的 `alarm_thresholds_mm` 判断。单历元的标准差留空；失败文件的统计与告警数量留空，不伪造为 0；空批次写出只有表头的总表。重新运行会更新总表，不残留上批文件行。`summary_total_status` 为 `pending`、`generated` 或 `failed`，`summary_total_error` 记录失败原因；应以本批 JSON 状态判断旧总表是否有效。总表失败不丢弃已完成的单文件结果，仍尝试生成 Word 报告，CLI 返回非零。

### 12.3 边界修复

- `batch_report.json.csv`、`batch_errors.csv.csv`、`summary_total.csv.csv` 等输入主干与批次固定文件同名时，输出子目录自动添加稳定摘要后缀，避免将有效输入错误跳过。总表也纳入原始输入及硬链接保护；报告目录不能取这些批次固定文件名。
- 独立报告 API 接受合法 Windows 短路径；真实符号链接、目录联接及输入硬链接的保护保留。
- 有限但异常巨大的位移造成统计计算溢出时，受控报错并由批处理记录、跳过该文件，不再将无穷大写入统计表。正常单点不可估计的标准差/速率仍留空。

这些修复不改变第 10.3 节所列高比例粗差漏检、物理坐标合理范围和大规模内存等工程边界；历史性能基准未重新计时。

相关测试位于 `test_boundary_fixes.py`、`test_batch_summary.py`、`test_logging_utils.py` 和 `test_batch_features.py`，并纳入统一测试入口。历史测试输出不随仓库发布；当前环境的验证结果以实际运行输出为准。
