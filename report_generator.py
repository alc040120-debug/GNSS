"""以本批次显式结果清单生成公路边坡 GNSS 监测分析 Word 报告。

仅报告生成时导入 python-docx。数据表、图件均来自 batch_report 的当前批次结果，
不会扫描输出目录补入历史资料。最终文件经同目录临时文件原子替换。
"""

from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime, timezone
import hashlib
import math
import os
import stat
from pathlib import Path
import tempfile

import config


DIRECTIONS = ('east', 'north', 'settlement')
LABELS = {'east': '东向', 'north': '北向', 'settlement': '沉降', 'vertical': '竖向'}
MODES = {'none': '不滤波', 'original': '不滤波', 'moving_average': '滑动平均滤波',
         'kalman': '卡尔曼滤波'}
# 对应 generate_samples.py 随项目提供的两份模拟数据的字节摘要；不依赖文件名。
SAMPLE_DIGESTS = frozenset({
    '385dcb28d97dbade9530d1df95ea86262275bc6444d479cc4a2d183907dad985',
    '1b8ab33d4ba34eacfdfa2eaa96230ccead8bb3f1010ccc24f0fd1f947ae0fb95',
})


def _number(value, *, optional=False):
    if optional and (value is None or str(value).strip() == ''):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f'报告数据包含非法数值：{value!r}') from exc
    if not math.isfinite(result):
        raise ValueError(f'报告数据包含非有限数值：{value!r}')
    return result


def _fmt(value, digits=3):
    number = _number(value, optional=True)
    return '—' if number is None else f'{number:.{digits}f}'


def _completed_time(value):
    if not value:
        return '未提供'
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        return moment.strftime('%Y-%m-%d %H:%M:%S') + '（时区未提供）'
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def _count(value):
    number = _number(value)
    if number < 0 or not number.is_integer():
        raise ValueError(f'报告数据包含非法记录数：{value!r}')
    return int(number)


def _csv_rows(path, required):
    with Path(path).open('r', encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        missing = set(required).difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f'报告源表 {path} 缺少字段：{", ".join(sorted(missing))}')
        # 性能优化：逐行校验并产出，统计表只保留overall，告警表不常驻全部字符串字典。
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f'报告源表 {path} 存在字段数量错误。')
            yield row


def _statistics(path):
    required = ('segment', 'direction', 'start_time', 'end_time', 'count',
                'mean_mm', 'std_mm', 'max_abs_mm', 'rate_mm_per_day')
    rows = [row for row in _csv_rows(path, required) if row['segment'] == 'overall']
    if len(rows) != 3 or {row['direction'] for row in rows} != set(DIRECTIONS):
        raise ValueError(f'报告源表 {path} 必须包含三个方向各一行的 overall 统计。')
    result = {row['direction']: row for row in rows}
    for row in rows:
        _count(row['count'])
        for key in ('mean_mm', 'max_abs_mm'):
            _number(row[key])
        for key in ('std_mm', 'rate_mm_per_day'):
            _number(row[key], optional=True)
    return result



def _alarm_summary(path):
    """单次扫描告警日志；仅保存方向汇总与去重时间，不保留每个事件的完整行。"""
    directions = {key: {'count': 0, 'first': None, 'last': None, 'maximum': None}
                  for key in ('east', 'north', 'vertical')}
    epochs = set()
    count = 0
    maximum = None
    # 性能优化：原先为每个方向重复过滤/排序全日志，现为O(n)聚合；乱序日志也适用。
    for row in _csv_rows(path, ('direction', 'time', 'threshold_mm', 'exceedance_mm', 'displacement_mm')):
        if row['direction'] not in directions:
            raise ValueError(f'告警日志 {path} 包含未知方向。')
        for field in ('threshold_mm', 'exceedance_mm', 'displacement_mm'):
            _number(row[field])
        excess = float(row['exceedance_mm'])
        group = directions[row['direction']]
        moment = row['time']
        group['count'] += 1
        group['first'] = moment if group['first'] is None else min(group['first'], moment)
        group['last'] = moment if group['last'] is None else max(group['last'], moment)
        group['maximum'] = excess if group['maximum'] is None else max(group['maximum'], excess)
        epochs.add(moment)
        count += 1
        maximum = excess if maximum is None else max(maximum, excess)
    return {'count': count, 'epoch_count': len(epochs), 'maximum': maximum, 'directions': directions}


def _protected_paths(batch):
    paths = [Path(config.PROJECT_DIR) / 'FILTER_COMPARISON.txt']
    for key in ('batch_report_path', 'error_log_path', 'summary_total_path', 'log_path'):
        if batch.get(key):
            paths.append(Path(batch[key]))
    for item in [*batch.get('results', []), *batch.get('errors', [])]:
        for key, value in item.items():
            if value and (key == 'source_file' or key.endswith('_path')):
                paths.append(Path(value))
        for detail in item.get('results', []):
            for key, value in detail.items():
                if value and (key == 'source_file' or key.endswith('_path')):
                    paths.append(Path(value))
            paths.extend(Path(value) for value in detail.get('plots', []))
    return paths


def _is_redirecting_link(path):
    """检查实际链接属性，不把 Windows 8.3 名称展开误判为路径跳转。

    Python 3.10 尚无 Path.is_junction；lstat 的 reparse tag 可识别目录联接。
    """
    try:
        details = path.lstat()
    except FileNotFoundError:
        return False
    tag = getattr(details, 'st_reparse_tag', 0)
    return (stat.S_ISLNK(details.st_mode)
            or tag in (getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003),
                       getattr(stat, 'IO_REPARSE_TAG_SYMLINK', 0xA000000C)))


def _check_target(target, batch, explicit_directory):
    directory = target.parent
    # 报告目录可以显式指定；任何目录符号链接/联接跳转均不接受。
    absolute_directory = Path(os.path.abspath(directory))
    if any(_is_redirecting_link(part)
           for part in (absolute_directory, *absolute_directory.parents)):
        raise ValueError(f'报告目录不能经符号链接或目录联接跳转：{directory}')
    if not explicit_directory and directory.resolve().parent != Path(batch['output_dir']).resolve():
        raise ValueError('报告目录必须直接位于批次输出文件夹内。')
    if _is_redirecting_link(target) or target.resolve().parent != directory.resolve():
        raise ValueError(f'报告文件链接指向其他位置：{target}')
    resolved = target.resolve()
    for source in _protected_paths(batch):
        if resolved == source.resolve() or (target.exists() and source.exists() and target.samefile(source)):
            raise ValueError(f'报告路径或链接与原始输入、统计表或项目说明冲突：{target}')


def _load_records(batch):
    records = []
    for item in batch.get('results', []):
        details = item.get('results', [])
        if len(details) != 1:
            raise ValueError('监测报告要求每个成功结果对应一个原始数据文件。')
        detail = details[0]
        source = Path(item.get('source_file') or detail['source_file'])
        plots = [Path(path) for path in detail.get('plots', [])]
        if len(plots) != 3:
            raise ValueError(f'{source.name} 缺少三方向位移时序图。')
        for plot in plots:
            if not plot.is_file():
                raise ValueError(f'位移时序图不存在：{plot}')
        original = _statistics(item['summary_path'])
        selected = _statistics(item['selected_summary_path'])
        alarms = _alarm_summary(item['alarm_log_path'])
        thresholds = item.get('parameters', {}).get('alarm_thresholds_mm', {})
        for key in ('raw_count', 'invalid_count', 'quality_count', 'outlier_count', 'cleaned_count'):
            _count(detail[key])
        if alarms['count'] != _count(item.get('alarm_count', detail.get('alarm_count', alarms['count']))):
            raise ValueError(f'{source.name} 告警日志与本批次告警计数不一致。')
        simulated = False
        if source.is_file():
            digest = hashlib.sha256()
            with source.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            simulated = digest.hexdigest() in SAMPLE_DIGESTS
        records.append({'item': item, 'detail': detail, 'name': source.name,
                        'original': original, 'selected': selected, 'alarms': alarms,
                        'thresholds': thresholds, 'plots': plots, 'simulated': simulated})
    # 性能优化：一次计数替代每个文件扫描全部文件名，重复主干检查由O(n²)降为O(n)。
    names = Counter(record['name'].casefold() for record in records)
    for index, record in enumerate(records, 1):
        if names[record['name'].casefold()] > 1:
            record['name'] = f"{record['item'].get('index', index)}  {record['name']}"
            record['show_source_path'] = True
    return records


def generate_monitoring_report(batch_report, output_dir=None):
    """生成监测分析报告并返回 Path。

    output_dir 为完整报告目录；省略时使用本批输出目录下的配置报告子目录。
    报告子目录与文件名由 config.REPORT_SUBDIR / REPORT_FILENAME 配置。
    输入必须是已经完成的 run_batch 返回值。源表或图件损坏时抛 ValueError/OSError，
    不替换已有报告；缺少 python-docx 时抛带安装说明的 ImportError。
    """
    try:
        from docx import Document
        from docx.enum.section import WD_ORIENT
        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor
    except ImportError as exc:
        raise ImportError('生成 Word 报告需要 python-docx，请运行 python -m pip install -r requirements.txt（或 python -m pip install python-docx）。') from exc

    if not isinstance(batch_report, dict) or batch_report.get('status') not in ('success', 'partial', 'failed', 'empty'):
        raise ValueError('只能为已经完成的批次生成报告。')
    batch = batch_report
    try:
        # 即使显式指定完整目录，也先校验配置文件名与报告子目录。
        configured_target = config.report_location(batch['output_dir'])
        directory = Path(output_dir) if output_dir is not None else configured_target.parent
        directory = Path(os.path.abspath(directory))
        target = directory / configured_target.name
        _check_target(target, batch, output_dir is not None)
        records = _load_records(batch)
        total = _count(batch['total_files'])
        success = _count(batch['success_count'])
        failed = _count(batch['failed_count'])
        if success != len(records) or failed != len(batch.get('errors', [])) or total != success + failed:
            raise ValueError('批次文件计数与成功、失败清单不一致。')
    except (KeyError, TypeError) as exc:
        raise ValueError(f'批次报告缺少必要数据或格式不正确：{exc}') from exc

    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21)
    section.top_margin = section.bottom_margin = Cm(1.45)
    section.left_margin = section.right_margin = Cm(1.5)
    section.header_distance = section.footer_distance = Cm(0.65)
    for style_name in ('Normal', 'Title', 'Subtitle', 'Heading 1', 'Heading 2', 'Heading 3', 'Caption'):
        style = doc.styles[style_name]
        style.font.name = 'SimSun'
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.element.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),
            '黑体' if style_name in ('Title', 'Heading 1', 'Heading 2', 'Heading 3') else '宋体')
        style.paragraph_format.space_after = Pt(6)
    # 去除默认模板中可能附于 Title/Subtitle 的装饰横线，保留纯黑标题。
    for style in doc.styles:
        for border in style.element.xpath('./w:pPr/w:pBdr'):
            border.getparent().remove(border)
    doc.styles['Normal'].font.size = Pt(11)
    doc.styles['Normal'].paragraph_format.line_spacing = 1.15
    doc.styles['Title'].font.size = Pt(22)
    doc.styles['Title'].paragraph_format.space_after = Pt(9)
    doc.styles['Heading 1'].font.size = Pt(15)
    doc.styles['Heading 1'].paragraph_format.space_before = Pt(10)
    doc.styles['Heading 2'].font.size = Pt(12)
    doc.styles['Caption'].font.size = Pt(10)
    doc.styles['Caption'].font.italic = False
    for name in ('Heading 1', 'Heading 2', 'Caption'):
        doc.styles[name].paragraph_format.keep_with_next = True
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run('公路边坡 GNSS 监测分析报告  |  ')
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), 'PAGE')
    footer._p.append(field)
    for run in footer.runs:
        run.font.size = Pt(9)
    doc.core_properties.title = '公路边坡 GNSS 监测分析报告'
    doc.core_properties.subject = '当前批次监测数据处理、位移统计与阈值超限情况'
    doc.core_properties.author = 'GNSS 监测数据处理程序'

    def paragraph(text):
        return doc.add_paragraph(text)

    def table(headers, rows, widths):
        result = doc.add_table(rows=1, cols=len(headers))
        result.autofit = False
        for column, width in zip(result.columns, widths):
            column.width = Cm(width)
        for cell, value in zip(result.rows[0].cells, headers):
            cell.text = str(value)
        for values in rows:
            for cell, value in zip(result.add_row().cells, values):
                cell.text = str(value)
        properties = result._tbl.tblPr
        borders = OxmlElement('w:tblBorders')
        for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
            element = OxmlElement('w:' + edge)
            for key, value in (('val', 'single'), ('sz', '4'), ('color', 'D9D9D9')):
                element.set(qn('w:' + key), value)
            borders.append(element)
        properties.append(borders)
        margins = OxmlElement('w:tblCellMar')
        for edge, value in (('top', '65'), ('bottom', '65'), ('left', '100'), ('right', '100')):
            node = OxmlElement('w:' + edge)
            node.set(qn('w:w'), value)
            node.set(qn('w:type'), 'dxa')
            margins.append(node)
        properties.append(margins)
        for index, row in enumerate(result.rows):
            trpr = row._tr.get_or_add_trPr()
            trpr.append(OxmlElement('w:cantSplit'))
            if index == 0:
                trpr.append(OxmlElement('w:tblHeader'))
            for col, (cell, width) in enumerate(zip(row.cells, widths)):
                cell.width = Cm(width)
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                if index == 0:
                    shading = OxmlElement('w:shd')
                    shading.set(qn('w:fill'), 'E8EDF2')
                    cell._tc.get_or_add_tcPr().append(shading)
                for para in cell.paragraphs:
                    para.paragraph_format.space_after = Pt(0)
                    para.paragraph_format.line_spacing = 1.05
                    if index == 0:
                        para.paragraph_format.keep_with_next = True
                    para.alignment = WD_ALIGN_PARAGRAPH.LEFT if col == 0 else WD_ALIGN_PARAGRAPH.CENTER
                    for run in para.runs:
                        run.font.size = Pt(10)
                        run.bold = index == 0
        doc.add_paragraph().paragraph_format.space_after = Pt(0)
        return result

    doc.add_paragraph('公路边坡 GNSS 监测分析报告', 'Title')
    paragraph(f"批次完成时间：{_completed_time(batch.get('finished_at'))}    正式输出模式：{MODES.get(batch.get('filter_mode'), batch.get('filter_mode', '未提供'))}")
    if records:
        event_total = sum(record['alarms']['count'] for record in records)
        paragraph(f'本报告汇总本批次 {success} 份处理成功的数据文件，形成监测统计、位移时序及告警核查资料。'
                  f'共记录 {event_total} 条逐方向超限事件；相关结果用于识别需复核的观测时段和方向，'
                  '工程判断应结合基准点稳定性、现场巡查及项目监测控制要求。')
    else:
        paragraph('本批次无有效监测数据，未形成可供工程判读的位移统计、时序图或告警结论。'
                  '应完成数据补充或格式修复后重新处理。')
    if records and all(record['simulated'] for record in records):
        paragraph('数据属性说明：本批次成功文件均与项目内置模拟样例的内容摘要一致。'
                  '本报告用于程序功能验证，不作为实际边坡工程监测结论。')
    elif any(record['simulated'] for record in records):
        paragraph('数据属性说明：本批次包含与项目内置模拟样例内容一致的文件，已在数据概况中标识；'
                  '模拟资料不得用于实际工程监测结论。')

    doc.add_heading('一 数据概况', level=1)
    paragraph(f'本批次纳入 {total} 个 CSV 文件，成功 {success} 个，失败或跳过 {failed} 个。'
              '本报告仅引用本批次成功清单中的结果，失败文件不参与监测统计及工程分析。')
    if records:
        totals = {key: sum(_count(record['detail'][key]) for record in records) for key in
                  ('raw_count', 'invalid_count', 'quality_count', 'outlier_count', 'cleaned_count')}
        paragraph(f"成功文件合计读取 {totals['raw_count']} 条记录，非法记录剔除 {totals['invalid_count']} 条，"
                  f"质量筛选剔除 {totals['quality_count']} 条，粗差剔除 {totals['outlier_count']} 条，"
                  f"保留 {totals['cleaned_count']} 个有效观测历元。上述计数不含处理失败文件。")
        table(['数据文件', '原始记录', '非法记录', '质量剔除', '粗差剔除', '有效历元', '有效观测时段'],
              [[record['name'], *[record['detail'][key] for key in ('raw_count', 'invalid_count', 'quality_count', 'outlier_count', 'cleaned_count')],
                record['original']['east']['start_time'] + '\n至 ' + record['original']['east']['end_time']]
               for record in records], [5.4, 2.0, 2.0, 2.0, 2.0, 2.0, 11.3])
        for record in records:
            if record.get('show_source_path'):
                paragraph(f"{record['name']} 来源：{record['item'].get('source_file', record['detail']['source_file'])}。"
                          f"结果目录：{record['item'].get('output_dir', '未提供')}。")
            metadata = record['detail'].get('metadata', {})
            xyz = ', '.join(_fmt(metadata.get('reference_' + axis + '_m'), 6) for axis in 'xyz')
            reference = ('清洗后首个有效历元' if metadata.get('reference_mode') == 'first_valid' else '指定固定基准')
            paragraph(f"{record['name']}：采用{reference}；基准 ECEF 坐标 X、Y、Z 为（{xyz}）m。"
                      f"基准历元：{metadata.get('reference_time') or '不适用（指定基准）'}。"
                      + ('已核验为项目内置模拟样例。' if record['simulated'] else ''))
        paragraph('坐标按 WGS84 ECEF 米制数据转换为局部 ENU 位移，统计单位为毫米；'
                  '东向、北向分别以向东、向北为正，沉降以向下为正。不同文件的局部基准可能不同，'
                  '各文件统计独立解释，不将位移值跨文件直接相加。观测时间沿用输入文件统一时间标准。')
    if batch.get('errors'):
        table(['失败或跳过的数据文件', '原因'],
              [[Path(error.get('source_file', '')).name,
                f"{error.get('error_type', '错误')}：{error.get('message', '未提供说明')}"]
               for error in batch['errors']], [6.0, 20.7])

    doc.add_heading('二 监测统计汇总', level=1)
    paragraph('原始统计采用质量筛选及粗差剔除后的未滤波位移，汇总范围为各文件全时段 overall。'
              '标准差为样本标准差，包含位移趋势；OLS 速率为位移对实际经过天数的最小二乘直线斜率，'
              '不等同于瞬时速度或加速度。仅一个历元时无法计算的标准差与速率以“—”表示。')
    headers = ['数据文件', '方向', '均值 mm', '标准差 mm', '最大绝对位移 mm', 'OLS速率 mm/d']
    def statistic_rows(series):
        return [[record['name'], LABELS[direction], *[_fmt(record[series][direction][metric]) for metric in
                 ('mean_mm', 'std_mm', 'max_abs_mm', 'rate_mm_per_day')]]
                for record in records for direction in DIRECTIONS]
    if records:
        doc.add_heading('原始未滤波位移统计', level=2)
        table(headers, statistic_rows('original'), [6.7, 2.2, 4.0, 4.0, 5.0, 4.8])
        doc.add_heading('所选输出序列统计', level=2)
        modes = '；'.join(f"{record['name']}：{MODES.get(record['item']['parameters'].get('selected_series'), '未提供')}"
                         for record in records)
        paragraph(modes + '。所选模式为不滤波时，本表与原始表一致；滤波后的统计仅作为趋势展示与对照。')
        table(headers, statistic_rows('selected'), [6.7, 2.2, 4.0, 4.0, 5.0, 4.8])
    else:
        paragraph('本批次无有效监测数据，统计汇总表不填列数值。')

    doc.add_heading('三 告警汇总', level=1)
    paragraph('告警按清洗后未滤波位移的绝对值严格大于对应阈值判定，等于阈值不计超限。'
              '同一历元多个方向超限分别计为多条事件；超限历元数按每个文件内的观测时间去重，'
              '跨文件汇总采用各文件历元数之和。未设置阈值的方向未开展超限判别，不能据此判定安全。')
    if records:
        alarm_rows = []
        for record in records:
            for direction in ('east', 'north', 'vertical'):
                events = record['alarms']['directions'][direction]
                threshold = record['thresholds'].get(direction)
                alarm_rows.append([record['name'], LABELS[direction],
                                   '未启用' if threshold is None else _fmt(threshold), str(events['count']),
                                   events['first'] or '—', events['last'] or '—', _fmt(events['maximum'])])
        table(['数据文件', '方向', '阈值 mm', '事件数', '首次超限时间', '末次超限时间', '最大超限差 mm'],
              alarm_rows, [5.0, 1.7, 2.3, 1.8, 6.1, 6.1, 3.7])
        epochs = sum(record['alarms']['epoch_count'] for record in records)
        paragraph(f'本批次合计 {event_total} 条超限事件，涉及 {epochs} 个文件内去重后的超限历元。'
                  '最大超限差指绝对位移减阈值，不是最大绝对位移；本节各方向均按原始未滤波位移判别。')
    else:
        paragraph('无有效监测数据可供阈值复核；本批次未形成告警结果，不能视为未发生超限。')

    doc.add_heading('四 简要工程分析', level=1)
    if records:
        for record in records:
            metrics = []
            for direction in DIRECTIONS:
                row = record['original'][direction]
                rate = _number(row['rate_mm_per_day'], optional=True)
                trend = ('OLS 速率无法计算' if rate is None else f'OLS 速率 {_fmt(rate)} mm/d')
                metrics.append(f"{LABELS[direction]}最大绝对位移 {_fmt(row['max_abs_mm'])} mm，{trend}")
            paragraph(record['name'] + '：' + '；'.join(metrics) + '。'
                      '上述峰值和斜率反映本观测期相对基准的位移幅值与线性变化特征，'
                      '应结合时序曲线核查局部跳变、数据间断及基准变化。')
            events = record['alarms']
            if events['count']:
                maximum = events['maximum']
                paragraph(f"该文件记录 {events['count']} 条超限事件，涉及 {events['epoch_count']} 个历元，"
                          f'最大超限差 {_fmt(maximum)} mm。建议优先复核超限时段原始观测、天线与基准点状态，'
                          '并与现场裂缝、排水及降雨记录对照，按项目监测处置程序开展复测与巡查。')
            elif any(value is not None for value in record['thresholds'].values()):
                paragraph('该文件在已启用阈值的方向未记录超限事件；该结论仅适用于本观测期及所设阈值，'
                          '不能替代边坡稳定性评价。未启用阈值的方向需依据项目控制要求补充判别条件。')
            else:
                paragraph('该文件各方向阈值均未启用，仅形成位移变化与统计结果；'
                          '应依据项目设计及经确认的监测方案配置控制阈值后开展超限复核。')
        paragraph('滑动平均与卡尔曼结果用于辅助识别变化趋势，滤波可能改变峰值幅度并产生响应滞后，'
                  '工程告警仍以清洗后未滤波数据为依据。现有统计未包含真实位移标签、完整地质工况及现场核查结果，'
                  '不据此评价滤波精度优劣、推断变形加速度或给出边坡安全等级。')
        if failed:
            paragraph(f'本批次另有 {failed} 个文件未完成处理，相关监测范围存在资料缺项。'
                      '应先修复或补充数据，再开展完整的跨期对照与监测评价。')
    else:
        paragraph('本批次无有效监测数据，无法评价边坡位移幅值、变化趋势及超限情况。'
                  '建议核查数据采集链路、文件字段及时间和坐标格式，补齐有效数据后重新出具分析结果。')

    # 每页最多两张全宽三栏图；每张图的标题与图像置于相邻且不拆分的段落。
    if records:
        figure_index = 0
        for record in records:
            for direction, plot in zip(DIRECTIONS, record['plots']):
                if figure_index % 2 == 0:
                    doc.add_page_break()
                    doc.add_heading('五 位移时序图' if figure_index == 0 else '五 位移时序图 续', level=1)
                caption = doc.add_paragraph(f'图 {figure_index + 1}  {record["name"]}  {LABELS[direction]}位移时序', 'Caption')
                caption.paragraph_format.space_after = Pt(2)
                drawing = doc.add_paragraph()
                drawing.alignment = WD_ALIGN_PARAGRAPH.CENTER
                drawing.paragraph_format.space_after = Pt(2)
                drawing.paragraph_format.line_spacing = 1
                drawing.paragraph_format.keep_together = True
                try:
                    picture = drawing.add_run().add_picture(str(plot), width=Cm(26.5))
                    # 自定义绘图比例时等比缩放，保证双图页高度；默认三栏图保持原宽。
                    max_height = Cm(7.25)
                    if picture.height > max_height:
                        picture.width = round(picture.width * max_height / picture.height)
                        picture.height = max_height
                except (UnrecognizedImageError, UnexpectedEndOfFileError, InvalidImageStreamError,
                        ValueError, KeyError, TypeError) as exc:
                    raise ValueError(f'位移时序图无法嵌入 Word 报告：{plot}；{exc}') from exc
                figure_index += 1
    else:
        doc.add_heading('五 位移时序图', level=1)
        paragraph('无可用的本批次位移时序图，不引用既有输出目录内的历史图件。')

    for border in doc.element.xpath('//w:pPr/w:pBdr'):
        border.getparent().remove(border)
    directory.mkdir(parents=True, exist_ok=True)
    _check_target(target, batch, output_dir is not None)
    temporary = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(prefix='.monitoring_report_', suffix='.docx', dir=directory)
        os.close(descriptor)
        temporary = Path(temporary_name)
        doc.save(str(temporary))
        _check_target(target, batch, output_dir is not None)
        os.replace(temporary, target)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return target
