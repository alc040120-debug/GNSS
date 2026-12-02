"""从真实 JSON 和测试日志重建 GNSS 性能总结 TXT / DOCX。"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import statistics

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Mm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[1]
CASE_NAMES = {"samples": "两份常规样例", "load_12000": "12000 点负载", "extreme_raise": "极端数据 raise", "extreme_drop": "极端数据 drop"}
MODE_NAMES = {"none": "不滤波", "moving_average": "滑动平均", "kalman": "卡尔曼"}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def validate_sources(benchmark, stability, tests):
    if benchmark.get("in_progress") or {c["case"] for c in benchmark["cases"]} != set(CASE_NAMES):
        raise ValueError("必须提供四个完整实测场景，不得使用进行中的基准。")
    for case in benchmark["cases"]:
        if not case["comparison"]["equivalent_within_tolerance"]:
            raise ValueError("基准存在输出差异，不能生成通过结论。")
        for version in ("baseline", "optimized"):
            data = case[version]
            seconds = [item["wall_seconds"] for item in data["measurements"]]
            if len(seconds) != 3 or any(not math.isfinite(x) or x <= 0 for x in seconds):
                raise ValueError("各版本应具有三次有效正式计时。")
            if not math.isclose(statistics.median(seconds), data["median_seconds"], abs_tol=1e-9):
                raise ValueError("原始计时与记录中位数不一致。")
    if {row["mode"] for row in stability["modes"]} != set(MODE_NAMES):
        raise ValueError("必须先完成三种模式的稳定性复核。")
    if len(stability["file_observations"]) != 10:
        raise ValueError("稳定性摘要应包含十份极端输入。")
    if not all(row["identical_original_statistics_alarms_and_comparison"]
               and row["report_status"] == "generated" for row in stability["modes"]):
        raise ValueError("稳定性复核未全部完成。")
    found = re.search(r"Ran (\d+) tests in ([\d.]+)s\s+OK", tests)
    if found is None or "失败/错误 0 项" not in tests:
        raise ValueError("测试日志未确认全套通过。")
    return int(found.group(1)), float(found.group(2))


class Report:
    def __init__(self):
        self.doc = Document()
        section = self.doc.sections[0]
        section.page_width, section.page_height = Inches(8.5), Inches(11)
        section.top_margin, section.bottom_margin = Mm(19), Mm(19)
        section.left_margin, section.right_margin = Mm(21), Mm(21)
        section.footer_distance = Mm(9)
        self.txt = []
        # 清除默认模板的标题边框，使用黑色字体与留白构成正式报告层级。
        for border in self.doc.styles.element.xpath(".//w:pBdr"):
            border.getparent().remove(border)
        for name, size, face in (("Normal", 11, "宋体"), ("Title", 20, "黑体"),
                                 ("Heading 1", 14, "黑体"), ("Heading 2", 12, "黑体")):
            style = self.doc.styles[name]
            style.font.name = "Arial"
            style.font.size = Pt(size)
            style.font.color.rgb = RGBColor(0, 0, 0)
            fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
            for theme_key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
                fonts.attrib.pop(qn("w:" + theme_key), None)
            fonts.set(qn("w:eastAsia"), face)
            style.paragraph_format.space_after = Pt(7 if name == "Normal" else 9)
            style.paragraph_format.line_spacing = 1.15
            if name != "Normal":
                style.paragraph_format.space_before = Pt(9)
        footer = section.footer.paragraphs[0]
        footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
        footer.add_run("第 ")
        field = OxmlElement("w:fldSimple"); field.set(qn("w:instr"), "PAGE")
        footer._p.append(field)
        footer.add_run(" 页")
        for run in footer.runs:
            run.font.size = Pt(9)
        self.doc.core_properties.title = "GNSS边坡监测程序性能与稳定性测试总结"
        self.doc.core_properties.subject = "优化前后完整流程计时与极端输入边界验证"
        self.doc.core_properties.author = ""
        self.doc.core_properties.keywords = "GNSS,性能测试,稳定性,边坡监测"

    def title(self, text):
        self.doc.add_paragraph(text, "Title")
        self.txt += [text, ""]

    def heading(self, text):
        self.doc.add_paragraph(text, "Heading 1")
        self.txt += [text, ""]

    def paragraph(self, text, size=None):
        p = self.doc.add_paragraph(text)
        if size:
            for run in p.runs:
                run.font.size = Pt(size)
        self.txt += [text, ""]

    def page(self):
        self.doc.add_page_break()
        self.txt += ["\n"]

    def table(self, headers, rows, widths, left_columns=(0,)):
        table = self.doc.add_table(rows=1, cols=len(headers))
        table.autofit = False
        for column, width in zip(table.columns, widths):
            column.width = Mm(width)
        properties = table._tbl.tblPr
        borders = OxmlElement("w:tblBorders")
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
            edge = OxmlElement("w:" + side)
            edge.set(qn("w:val"), "single"); edge.set(qn("w:sz"), "4")
            edge.set(qn("w:color"), "D9D9D9"); borders.append(edge)
        properties.append(borders)
        margins = OxmlElement("w:tblCellMar")
        for side, value in (("top", 85), ("bottom", 85), ("left", 85), ("right", 85)):
            edge = OxmlElement("w:" + side); edge.set(qn("w:w"), str(value))
            edge.set(qn("w:type"), "dxa"); margins.append(edge)
        properties.append(margins)
        repeat = OxmlElement("w:tblHeader")
        table.rows[0]._tr.get_or_add_trPr().append(repeat)
        for row_index, values in enumerate([headers, *rows]):
            row = table.rows[0] if row_index == 0 else table.add_row()
            keep = OxmlElement("w:cantSplit"); row._tr.get_or_add_trPr().append(keep)
            for col_index, (cell, value, width) in enumerate(zip(row.cells, values, widths)):
                cell.width = Mm(width)
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                p = cell.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT if col_index in left_columns else WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(0)
                p.paragraph_format.space_after = Pt(0)
                p.paragraph_format.line_spacing = 1.05
                run = p.add_run(str(value))
                run.font.size = Pt(10.5)
                run.bold = row_index == 0
                fill = "DCE6F1" if row_index == 0 else ("F7F9FC" if row_index % 2 == 0 else "FFFFFF")
                shade = OxmlElement("w:shd"); shade.set(qn("w:fill"), fill)
                cell._tc.get_or_add_tcPr().append(shade)
        p = self.doc.add_paragraph()
        p.paragraph_format.space_after = Pt(1); p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.line_spacing = 0.3
        self.txt += [" | ".join(headers), *[" | ".join(map(str, row)) for row in rows], ""]


def create_report(benchmark_path, stability_path, tests_path, output_dir):
    benchmark = read_json(benchmark_path); stability = read_json(stability_path)
    test_count, test_seconds = validate_sources(benchmark, stability, Path(tests_path).read_text(encoding="utf-8-sig"))
    cases = {row["case"]: row for row in benchmark["cases"]}
    files = {row["name"]: row for row in stability["file_observations"]}
    date = datetime.fromisoformat(benchmark["measured_at_utc"]).astimezone(timezone(timedelta(hours=8))).strftime("%Y年%m月%d日")
    report = Report()
    report.title("GNSS边坡监测程序\n性能与稳定性测试总结")
    report.paragraph("测试日期  " + date + "    数据性质  模拟观测与故障注入", 10.5)
    load = cases["load_12000"]
    report.paragraph(
        f"本次对程序完整处理流程进行优化和复核。12000 点负载的墙钟中位耗时由 "
        f"{load['baseline']['median_seconds']:.3f} s 降至 {load['optimized']['median_seconds']:.3f} s，"
        f"减少 {load['reduction_percent']:.2f}%。四类场景的输出数据在规定容差内一致，"
        f"全套 {test_count} 项测试通过。三种模式均完成极端批次的 6 份有效输出和 4 份受控失败记录。")
    report.paragraph("测试同时暴露了普通 3σ 在成片污染条件下的严重漏检，以及有限但物理位置不合理的 ECEF 坐标仍可能通过。处理完成和数值一致性只能说明软件运行状态，工程有效性仍须结合测站基准与观测质量复核。")
    report.heading("1 完整流程耗时对比")
    report.table(["场景", "优化前 s", "优化后 s", "耗时减少", "加速比"],
                 [[CASE_NAMES[key], f"{cases[key]['baseline']['median_seconds']:.3f}",
                   f"{cases[key]['optimized']['median_seconds']:.3f}",
                   f"{cases[key]['reduction_percent']:.2f}%", f"{cases[key]['speedup']:.2f}×"]
                  for key in CASE_NAMES], [49, 31, 31, 32, 30])
    report.paragraph(f"表中均为三次正式运行的墙钟中位数。常规小样例仅减少 {cases['samples']['reduction_percent']:.2f}%，改善幅度较小，不据此推断稳定的显著收益；数据规模和告警密度增加后，本轮测量的总耗时改善更明显。未将各场景相加或把局部函数计时当作总提速。")
    report.heading("2 测试环境与计时口径")
    env = benchmark["environment"]
    versions = env["dependencies"]
    report.paragraph(f"环境为 Windows 11 64 位、Python {env['python'].split()[0]}、{env['cpu_count']} 个逻辑处理器；"
                     f"NumPy {versions['numpy']}、pandas {versions['pandas']}、Matplotlib {versions['matplotlib']}、python-docx {versions['python-docx']}。处理器标识为 {env['processor']}。", 10.5)
    report.paragraph("每版每场景在独立子进程中预热 1 次，再串行正式运行 3 次；场景间交替版本先后顺序。使用 time.perf_counter 计时，包含 CSV 读取、校验和清洗、三模式比较、统计、真实 180 dpi 三栏 PNG、明细与告警 CSV、JSON 和 DOCX 落盘。")
    report.paragraph("Python 启动、模块导入、预热及事后输出比对不计时；未清空操作系统缓存，因此结果代表热缓存重复运行。所有场景采用日统计与卡尔曼选择模式，东、北、沉降阈值依次为 5、3、1.5 mm；raise/drop 仅改变非法行策略。")

    report.page()
    report.heading("3 三次正式计时原始记录")
    records = []
    for key in CASE_NAMES:
        for version, label in (("baseline", "前"), ("optimized", "后")):
            item = cases[key][version]
            records.append([CASE_NAMES[key], label,
                            *[f"{run['wall_seconds']:.6f}" for run in item['measurements']],
                            f"{item['median_seconds']:.6f}"])
    report.table(["场景", "版本", "第1次 s", "第2次 s", "第3次 s", "中位数 s"],
                 records, [42, 16, 28, 28, 28, 31])
    report.paragraph("原始墙钟数据保留 6 位小数，完整精度、各次 CPU 时间、输入与源码 SHA256、版本路径和批次产物位置保存在 benchmark_results.json。正式运行重复写入各自独立目录；两版采用完全相同输入，未禁用绘图或报告生成。", 10.5)
    report.heading("4 已实施的效率优化")
    report.paragraph("卡尔曼滤波在三轴使用相同模型、噪声和采样间隔的条件下共享协方差和增益；各轴仍保存独立状态。固定 2×2 运算展开为标量 Joseph 更新，并保留逐历元有限性检查。")
    report.paragraph("统计模块复用三轴数组和时间索引，按整数编号枚举实际存在的窗口，减少逐历元 Timestamp 和 pandas 分组开销。跨世纪时间差使用 Python 整数兜底，避免 int64 回绕。")
    report.paragraph("数据清洗仅为非法行建立理由列表，已排序的全有效数据跳过重复筛选和排序；默认质量筛选与迭代 3σ 复用中间数组。告警和绘图减少非必要列复制与排序，仍绘制全部观测点。")
    report.paragraph("报告模块逐行校验并汇总告警，统计只保留整体记录，重名计数集中完成。主程序继续按文件隔离输出、顺序处理和失败续跑；坐标转换保留既有批量 NumPy 运算。关键修改均标注中文“性能优化”注释，未增加运行依赖。")
    report.heading("5 数值一致性与单元验证")
    tables = sum(c['comparison']['checked_tables'] for c in cases.values())
    largest = max(c['comparison']['maximum_numeric_absolute_difference'] for c in cases.values())
    report.paragraph(f"原有 65 项与新增 32 项测试合计 {test_count} 项，全部通过，日志耗时 {test_seconds:.3f} s。"
                     "覆盖冻结旧版对照、极端数据、滤波边界、严格 CSV 校验、统计溢出和报告汇总。")
    report.paragraph(f"四场景共核对 {tables} 张前后对应 CSV 表，采用 rtol=1e-9、atol=2e-8，实测最大数值绝对差为 {largest:g}；"
                     "处理数量、告警数量及失败类型一致。PNG/DOCX 未做二进制相等判定，结构和内容另行校验；部分单测使用小图，但本节计时全部生成真实图件。", 10.5)

    report.page()
    report.heading("6 极端输入的整套功能验证")
    row_count = sum(row['raw_count'] for row in files.values())
    report.paragraph(f"极端数据共 10 个 CSV、{row_count} 行记录，随机种子为 20261125。manifest.json 保存输入摘要、注入位置和模拟真值。下表按 drop 策略统计；非法行可定位时剔除，空文件、结构损坏、全无效和数值失稳则跳过整份文件。")
    notes = {
        "01_heavy_outliers.csv": "3600 条注入粗差全部保留",
        "02_mixed_invalid.csv": "剔除 650 非法行和 5 粗差",
        "03_extreme_magnitude.csv": "1e300 触发稳定计算防护",
        "04_implausible_ecef.csv": "约 2000 km 半径坐标通过",
        "05_all_invalid.csv": "校验后无有效观测",
        "06_empty.csv": "空文件",
        "07_malformed_width.csv": "第 3 条记录为 7 字段 应为 6",
        "08_gaps_short.csv": "3 个历元产生 9 个方向事件",
        "09_single_epoch.csv": "样本标准差和速率为空",
        "10_valid_tail.csv": "坏文件之后继续处理成功",
    }
    report.table(["数据文件", "输入行", "保留行", "处理观察"],
                 [[name, str(row['raw_count']), str(row['cleaned_count']) if row['status']=='success' else '整份跳过', notes[name]]
                  for name, row in files.items()], [64, 19, 24, 66], (0, 3))
    report.heading("7 三种模式交叉复核")
    report.table(["模式", "成功文件", "受控失败", "DOCX嵌图"],
                 [[MODE_NAMES[row['mode']], str(row['success_count']), str(row['failed_count']), str(row['embedded_plot_count'])]
                  for row in stability['modes']], [55, 38, 40, 40])
    report.paragraph("三模式的成功和失败文件集合相同，原始位移统计、三组滤波对比及原始告警逐值一致，每份报告嵌入 18 张图。末尾正常文件成功处理，证明前序故障未中止后续处理。none 与 moving_average 的 CLI 实测返回 1，对应 partial 批次；kalman 本轮复用直接调用 run_batch 的基准产物，未另记录 CLI 返回码。", 10.5)
    report.paragraph("raise 策略下，混合非法输入被整份拒绝，结果为 5 成功、5 失败；drop 为 6 成功、4 失败。两种策略均生成错误清单和监测报告。应依据 batch_report.json 识别本次有效产物，不能把目录中旧文件当作本次成功结果。", 10.5)

    report.page()
    report.heading("8 程序边界与工程判断")
    heavy = files['01_heavy_outliers.csv']
    report.paragraph(f"成片粗差漏检。12000 行中注入 {heavy['injected_count']} 条粗差，占 30%；"
                     f"本次 3σ 仅检出 {heavy['injected_removed']} 条，仍保留 {heavy['injected_retained']} 条。"
                     f"该文件产生 {heavy['alarm_count']} 个方向事件，涉及 {heavy['alarm_point_count']} 个历元。"
                     "污染抬高均值和标准差后，普通 3σ 检出能力失效。滤波不会修复这类质量识别缺陷；本次未更换算法或扩大阈值。后续宜用带标签样本评估稳健初筛与趋势残差方法，同时检查真实突变的误剔风险。")
    report.paragraph("坐标物理合理性不足。约 2000 km 半径的 24 行有限 ECEF 坐标全部通过。当前数值校验不足以识别单位错误、站点偏移或错误参考框架。实际应用需结合测站基准和项目批准的合理范围复核，本轮未擅自增加统一尺度阈值。")
    report.paragraph("数值范围。1e300 有限坐标在 3σ 统计阶段触发 DataValidationError，并记录后继续处理其他文件；这属于受控拒绝。跨 500 年纳秒差溢出已修复；固定时间窗口仍受 pandas 纳秒时间范围限制，超界会明确报错。")
    report.paragraph("样本不足与缺测。单历元可完成输出，但样本标准差与变化速率为空。长缺测仅处理实际观测，不插值、不补齐空窗口；卡尔曼预测跨度增大时，数值有限也不代表预测已具备工程可信度。")
    report.paragraph("规模边界。CSV 与图形仍以全量数据处理，报告保留去重历元集合，内存会随数据规模增长。大量文件时，逐目标保护校验与全部输入比较、累计批次 JSON 反复写入仍可能接近 O(F²)。本轮未测峰值内存或大文件数量扩展性，不能据此宣称支持百万点或实时处理。")
    report.paragraph("图形判读。大量告警标记和高密度曲线会重叠，整图不适合逐历元判读，应结合 source_row 和 alarm_log.csv 定位；本轮未降采样。长缺测时连接线仅连接两端观测，不表示期间存在实测记录。", 10.5)
    report.heading("9 证据与复现入口")
    report.paragraph("基线保存在 performance/baseline_20261125/；冻结清单和候选源码摘要用于确认对比版本。主要证据为 performance/results/benchmark_results.json、performance/results/stability_modes.json、extreme_data/manifest.json 和 TEST_REPORT.txt。逐文件图件、CSV 和报告保存在基准 runs 目录及 output/extreme_* 目录。", 10.5)
    report.paragraph("在项目目录使用 .venv 运行 python test_case.py 可复核全部测试，运行 python benchmark_performance.py 可重新计时。需保留既有实测时，以 --output performance/recheck 指定新目录。报告重建命令为 python performance/build_report.py；重建过程读取已有证据，不重新计时。", 10.5)
    output_dir = Path(output_dir); output_dir.mkdir(parents=True, exist_ok=True)
    text_path = output_dir / "PERFORMANCE_REPORT.txt"
    docx_path = output_dir / "PERFORMANCE_REPORT.docx"
    text_path.write_text("\n".join(report.txt), encoding="utf-8")
    report.doc.save(docx_path)
    return text_path, docx_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", type=Path, default=ROOT / "performance/results/benchmark_results.json")
    parser.add_argument("--stability", type=Path, default=ROOT / "performance/results/stability_modes.json")
    parser.add_argument("--test-report", type=Path, default=ROOT / "performance/results/TEST_REPORT_optimization.txt")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "performance")
    args = parser.parse_args()
    for path in create_report(args.benchmark, args.stability, args.test_report, args.output_dir):
        print(path)


if __name__ == "__main__":
    main()
