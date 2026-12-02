# GNSS 网页版本地部署与使用教程

本教程适用于 Windows 10 和 Windows 11 用户。完成后，GNSS 公路边坡形变监测工具会运行在自己的电脑上，可以通过浏览器上传 CSV、设置处理参数、查看图表并下载 Word 报告和完整结果包。默认情况下，观测数据不会上传到 GitHub 或第三方云服务。

## 一 准备工作

需要准备：

- 可以联网的 Windows 电脑。
- 至少约 2 GB 可用磁盘空间。
- Python 3.10 或更高版本。
- 从 GitHub 下载的 GNSS 项目。

推荐把项目放在路径较短的位置，例如 `D:\GNSS` 或 `C:\GNSS`。

### 安装 Python

1. 打开 [Python 官方下载页面](https://www.python.org/downloads/windows/)。
2. 下载 64 位 Windows 安装程序。
3. 开始安装时勾选 **Add python.exe to PATH**。
4. 安装完成后打开 PowerShell，执行：

```powershell
python --version
```

显示 `Python 3.10` 或更高版本即表示安装成功。如果 `python` 命令不可用，也可以在后续命令中用 `py` 代替 `python`。

## 二 从 GitHub 下载项目

项目地址：[alc040120-debug/GNSS](https://github.com/alc040120-debug/GNSS)

### 方法一 下载 ZIP

适合只需要使用、不准备修改代码的用户。

1. 打开项目 GitHub 页面。
2. 点击绿色的 **Code** 按钮。
3. 点击 **Download ZIP**。
4. 下载完成后解压 ZIP。
5. 将解压后的文件夹移动到 `D:\GNSS` 或其他固定位置。

请确认文件夹内能够看到 `web_app.py`、`requirements.txt`、`main.py` 和 `scripts` 文件夹。

### 方法二 使用 Git 克隆

适合需要持续获取更新的用户。安装 Git 后，在 PowerShell 中执行：

```powershell
git clone https://github.com/alc040120-debug/GNSS.git D:\GNSS
cd D:\GNSS
```

如果希望安装到其他位置，请把 `D:\GNSS` 替换成自己的目录。

## 三 安装网页运行环境

打开项目文件夹，在文件夹地址栏输入 `powershell` 并按 Enter。确认 PowerShell 当前路径就是项目目录，然后依次执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

依赖下载需要几分钟。安装完成后，项目目录会出现 `.venv` 文件夹。不要移动或单独复制这个文件夹；如果整个项目换了位置，建议删除 `.venv` 后在新位置重新执行以上命令。

## 四 第一次打开网页

在项目目录的 PowerShell 中执行：

```powershell
.\.venv\Scripts\python.exe -m streamlit run web_app.py
```

浏览器通常会自动打开。如果没有自动打开，请手动访问：

```text
http://127.0.0.1:8501/
```

网页运行期间不要关闭当前 PowerShell 窗口。需要停止网页时，在该窗口按 `Ctrl+C`。

## 五 创建桌面快捷方式

项目提供了自动创建快捷方式的脚本。在项目目录的 PowerShell 中执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\create_desktop_shortcut.ps1
```

执行成功后，桌面会出现 **GNSS Web App** 快捷方式。双击快捷方式时：

1. 如果网页尚未运行，会在后台自动启动。
2. 等待约 2 至 10 秒。
3. 默认浏览器会自动打开网页。
4. 如果网页已经运行，则直接打开，不会重复启动。

快捷方式记录了当前项目路径。项目文件夹移动后，需要在新目录重新执行创建快捷方式命令。

## 六 CSV 文件要求

输入必须是同一参考框架下的 ECEF 地心地固直角坐标，单位为米。不能直接上传经纬度、投影坐标或已经转换为 ENU 的数据。

CSV 至少包含以下字段，可以使用中文列名或 README 中规定的英文列名：

| 含义 | 中文列名 | 示例 |
|---|---|---|
| 时间 | 时间 | `2026-01-01 00:00:00` |
| X 坐标 | X坐标 | `6378137.000000` |
| Y 坐标 | Y坐标 | `0.000000` |
| Z 坐标 | Z坐标 | `0.000000` |
| 卫星数 | 卫星数 | `18` |
| PDOP | PDOP值 | `1.2` |

示例：

```csv
时间,X坐标,Y坐标,Z坐标,卫星数,PDOP值
2026-01-01 00:00:00,6378137.000000000,0.000000000,0.000000000,18,1.2
2026-01-01 01:00:00,6378136.999979167,0.000083333,-0.000041667,18,1.2
```

常见注意事项：

- 同一个文件中的时间不能重复。
- 时间需要提前统一到同一种时间标准。
- 坐标必须为有限数值。
- 卫星数必须为非负整数。
- PDOP 必须为正数。
- UTF-8 文件选择 `utf-8-sig`；常见中文旧格式可尝试 `gb18030`。

## 七 网页操作步骤

### 上传文件

点击 **上传 GNSS 观测文件**，可以一次选择多份 CSV。单次最多处理 20 个文件，总大小不超过 30 MB。

### 设置基础参数

- **统计分段**：默认 `1D`，也可以填写 `6h`、`30min` 或 `all`。
- **非法记录处理**：`停止并提示` 适合严格检查；`剔除并记录` 会跳过坏记录并输出拒绝明细。
- **CSV 编码**：优先选择 `utf-8-sig`，乱码或读取失败时尝试 `gb18030`。
- **粗差剔除倍数 σ**：默认 3.0。
- **基准点**：通常保留“使用首个有效点作为基准”；使用工程固定基准时取消勾选并填写 ECEF X、Y、Z。
- **质量筛选**：可选择启用最小卫星数和最大 PDOP。

### 设置滤波参数

- **原始位移**：正式结果不滤波。
- **滑动平均**：适合观察平滑趋势，窗口默认为 5 个有效观测点。
- **常速度卡尔曼**：适合连续时序分析，需要结合现场数据标定过程噪声和观测噪声。

无论选择哪种正式输出，结果包都会保留原始、滑动平均和卡尔曼三组对比数据。

### 设置预警参数

东向、北向和竖向阈值可以分别启用，单位为毫米。告警依据清洗后的未滤波位移，判断规则为绝对位移大于阈值。正式工程应用前，应根据测点稳定性、仪器精度和现场规范标定阈值。

### 开始分析

点击 **开始分析**。处理时间取决于文件数量、观测行数和电脑性能。完成后页面会显示：

- 文件总数、成功数和失败数。
- 告警事件数量。
- 批次汇总表。
- 东向、北向和沉降方向的滤波对比图。
- 未成功文件的错误信息。

## 八 下载和查看结果

页面提供三个主要下载按钮：

- **完整结果 ZIP**：包含所有 CSV、图片、JSON、日志和 Word 报告，建议每次分析后保存。
- **Word 分析报告**：适合归档、打印和进一步编辑。
- **批次汇总 CSV**：适合用 Excel 继续统计和制作图表。

ZIP 中常见文件包括：

| 文件 | 用途 |
|---|---|
| `summary_total.csv` | 每个输入文件一行的批次指标 |
| `monitoring_report.docx` | 完整监测分析报告 |
| `batch_report.json` | 批次状态与处理记录 |
| `batch_errors.csv` | 失败文件和错误原因 |
| `*_displacements.csv` | 位移时序明细 |
| `*_rejected.csv` | 被剔除的记录 |
| `*_east.png` | 东向位移和滤波对比 |
| `*_north.png` | 北向位移和滤波对比 |
| `*_settlement.png` | 沉降位移和滤波对比 |

## 九 更新项目

### Git 克隆方式

在项目目录执行：

```powershell
git pull
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

如果快捷方式仍指向同一个项目目录，不需要重新创建。

### ZIP 下载方式

重新下载最新 ZIP，解压到新目录，然后重新创建 `.venv`、安装依赖并创建快捷方式。不要直接用新文件覆盖正在运行的旧目录。

## 十 常见问题

### python 不是可识别的命令

重新安装 Python 并勾选 **Add python.exe to PATH**，或尝试：

```powershell
py -m venv .venv
```

### 安装依赖失败

确认网络正常，然后执行：

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 快捷方式没有反应

先在项目目录手动运行：

```powershell
.\.venv\Scripts\python.exe -m streamlit run web_app.py
```

然后查看错误信息。快捷方式启动日志位于：

```text
%LOCALAPPDATA%\GNSS-Web\streamlit-error.log
```

### 浏览器显示无法访问

等待几秒后刷新页面。如果仍不能访问，确认端口 8501 没有被其他程序占用，并使用上面的手动启动命令查看错误。

### CSV 读取失败

检查列名、编码、重复时间、坐标类型、卫星数和 PDOP。中文旧格式文件可以尝试把 CSV 编码选为 `gb18030`。

### 图中中文显示为方框

在 Windows 设置中安装常用中文字体，然后重新运行分析。项目会优先尝试微软雅黑、黑体等字体。

## 十一 数据与安全

- 本地运行时，数据只在本机临时目录中处理，不会自动上传到 GitHub。
- 关闭浏览器不会自动停止后台服务；电脑重启后服务会停止，再次双击快捷方式即可。
- 分析完成后及时下载 ZIP，网页会话不应当作为长期数据存储。
- 真实工程数据应按照单位的数据分级、保密和备份制度处理。
- 本工具用于监测分析辅助，不能替代现场巡查、专业判断和正式安全决策。

## 十二 卸载

1. 关闭正在运行的网页服务或重启电脑。
2. 删除桌面的 **GNSS Web App** 快捷方式。
3. 删除整个 GNSS 项目文件夹。
4. 如需删除启动日志，删除 `%LOCALAPPDATA%\GNSS-Web` 文件夹。

如果 Python 仅用于本项目，可以在 Windows“已安装的应用”中单独卸载 Python；否则无需卸载。
