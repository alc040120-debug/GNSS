"""独立测试入口：python test_case.py；所有临时结果自动清理。"""

from pathlib import Path
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from alarm import detect_alarms, validate_thresholds
from coord_transform import (
    ecef_to_enu_rotation, ecef_to_geodetic, geodetic_to_ecef,
    transform_displacements,
)
from data_clean import DataValidationError, filter_quality, read_gnss_csv, sigma_clip
from displacement_filter import kalman_filter, moving_average, validate_kalman_parameters
from generate_samples import generate_samples
from main import main as cli_main, resolve_filter_mode, run_batch, run_pipeline
from plot_draw import plot_displacements
from stats_calc import calculate_statistics


BASE_DIR = Path(__file__).resolve().parent


def observation_frame(count=24):
    """构造无粗差原始观测；每个测试可独立修改自己的副本。"""
    return pd.DataFrame({
        "time": pd.date_range("2026-01-01", periods=count, freq="h"),
        "x": np.full(count, 6378137.0),
        "y": np.zeros(count), "z": np.zeros(count),
        "satellites": np.full(count, 16), "pdop": np.full(count, 1.2),
        "source_row": np.arange(2, count + 2),
    })


def displacement_frame():
    """非等间隔且跨日的手算位移，索引和附加列用于检验数据保留。"""
    data = pd.DataFrame({
        "time": pd.to_datetime(["2026-01-01 23:00", "2026-01-01 23:10",
                                "2026-01-02 00:05", "2026-01-02 06:00",
                                "2026-01-03 07:00"]),
        "east_mm": [0.0, 6.0, 0.0, 12.0, -3.0],
        "north_mm": [0.0, 0.0, 8.0, 0.0, 0.0],
        "up_mm": [0.0, -3.0, -6.0, -9.0, -12.0],
        "settlement_mm": [0.0, 3.0, 6.0, 9.0, 12.0],
        "source_row": [2, 4, 7, 8, 10],
    }, index=[10, 20, 30, 40, 50])
    data["horizontal_mm"] = np.hypot(data["east_mm"], data["north_mm"])
    data["displacement_3d_mm"] = np.hypot(data["horizontal_mm"], data["up_mm"])
    return data


def tiny_plot_displacements(data, output_dir, prefix="gnss", **_options):
    """报告集成测试用有效小 PNG 替代昂贵绘图；不同文件及方向保留不同图像内容。"""
    from PIL import Image
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for direction in ["east", "north", "settlement"]:
        target = output_dir / f"{prefix}_{direction}.png"
        color = tuple(hashlib.sha256(f"{prefix}/{direction}".encode("utf-8")).digest()[:3])
        Image.new("RGB", (64, 32), color=color).save(target)
        paths.append(target)
    return paths


def document_text(document):
    """提取正文及表格内容，供报告事实验证，不绑定分页与字体等排版细节。"""
    return "\n".join([*(paragraph.text for paragraph in document.paragraphs),
                       *(cell.text for table in document.tables for row in table.rows for cell in row.cells)])


ALARM_LOG_COLUMNS = [
    "source_file", "source_row", "time", "x", "y", "z", "direction",
    "east_mm", "north_mm", "settlement_mm", "displacement_mm",
    "threshold_mm", "exceedance_mm",
]


def alarm_frame():
    """赤道坐标及已知三向位移：阈值相等点、正负超限和连续超限。"""
    data = observation_frame(6)
    data["east_mm"] = [0.0, 5.0, -6.0, 7.0, 8.0, 5.0]
    data["north_mm"] = [0.0, 3.0, -4.0, 4.0, -5.0, 3.0]
    data["settlement_mm"] = [0.0, 2.0, -3.0, 3.0, -4.0, 2.0]
    data["up_mm"] = -data["settlement_mm"]
    data["x"] -= data["settlement_mm"] / 1000.0
    data["y"] = data["east_mm"] / 1000.0
    data["z"] = data["north_mm"] / 1000.0
    return data


class GNSSTests(unittest.TestCase):
    """覆盖数据读取、剔除、坐标、统计、绘图和完整流水线。"""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="gnss_test_")
        self.directory = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def write_csv(self, data, name="input.csv"):
        path = self.directory / name
        data.drop(columns=["source_row"], errors="ignore").to_csv(
            path, index=False, encoding="utf-8-sig")
        return path

    def test_01_read_english_and_chinese_headers(self):
        """英文和中文字段均能读取，来源行号与时间排序正确。"""
        original = observation_frame(6).iloc[::-1]
        path = self.write_csv(original)
        data, rejected = read_gnss_csv(path)
        self.assertEqual(len(data), 6)
        self.assertTrue(rejected.empty)
        self.assertTrue(data["time"].is_monotonic_increasing)
        self.assertEqual(int(data.iloc[0]["source_row"]), 7)
        mapping = {"time": "时间", "x": "X坐标", "y": "Y坐标", "z": "Z坐标",
                   "satellites": "卫星数", "pdop": "PDOP值"}
        chinese, _ = read_gnss_csv(self.write_csv(original.rename(columns=mapping), "chinese.csv"))
        pd.testing.assert_frame_equal(data, chinese)

    def test_02_missing_file_and_empty_file(self):
        """缺失文件、零字节文件和只有表头的文件会明确报错。"""
        with self.assertRaises(FileNotFoundError):
            read_gnss_csv(self.directory / "does_not_exist.csv")
        empty = self.directory / "empty.csv"
        empty.write_text("", encoding="utf-8")
        with self.assertRaises((DataValidationError, ValueError)):
            read_gnss_csv(empty)
        with self.assertRaises((DataValidationError, ValueError)):
            read_gnss_csv(self.write_csv(observation_frame(0), "header_only.csv"))

    def test_03_missing_required_column(self):
        """必要字段缺失应停止处理，而不是默默补零。"""
        with self.assertRaises(DataValidationError):
            read_gnss_csv(self.write_csv(observation_frame().drop(columns="z")))

    def test_04_invalid_values_raise_and_drop(self):
        """空值、非法字符、无穷值、无效日期和质量字段均被检测。"""
        cases = [("x", np.nan), ("y", "abc"), ("z", np.inf),
                 ("time", "not-a-date"), ("satellites", -1),
                 ("satellites", 5.5), ("pdop", -0.1)]
        for column, value in cases:
            with self.subTest(column=column, value=value):
                frame = observation_frame(5)
                frame[column] = frame[column].astype(object)
                frame.loc[2, column] = value
                path = self.write_csv(frame)
                with self.assertRaises(DataValidationError):
                    read_gnss_csv(path)
                valid, rejected = read_gnss_csv(path, on_invalid="drop")
                self.assertEqual(len(valid), 4)
                self.assertEqual(len(rejected), 1)
                self.assertEqual(int(rejected.iloc[0]["source_row"]), 4)
                self.assertTrue(str(rejected.iloc[0]["reason"]))

    def test_05_duplicate_and_timezone_time(self):
        """重复时间和带时区时间会被拒绝，防止时序统计歧义。"""
        data = observation_frame(5)
        data.loc[2, "time"] = data.loc[1, "time"]
        path = self.write_csv(data)
        with self.assertRaises(DataValidationError):
            read_gnss_csv(path)
        clean, rejected = read_gnss_csv(path, on_invalid="drop")
        self.assertFalse(clean["time"].duplicated().any())
        self.assertGreaterEqual(len(rejected), 1)
        data = observation_frame(5)
        data["time"] = data["time"].dt.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        with self.assertRaises(DataValidationError):
            read_gnss_csv(self.write_csv(data))

    def test_06_all_rows_invalid(self):
        """drop 模式没有剩余有效数据时仍应报错。"""
        data = observation_frame(5)
        data["x"] = np.nan
        with self.assertRaises(DataValidationError):
            read_gnss_csv(self.write_csv(data), on_invalid="drop")

    def test_07_three_sigma_and_source_rows(self):
        """按任一坐标轴超过 3σ 剔除整点，并保留原始行号。"""
        data = observation_frame(30)
        data.loc[10, "y"] = 100.0
        before = data.copy(deep=True)
        clean, rejected = sigma_clip(data)
        self.assertEqual(len(clean), 29)
        self.assertEqual(len(rejected), 1)
        self.assertEqual(int(rejected.iloc[0]["source_row"]), 12)
        self.assertIn("reason", rejected.columns)
        pd.testing.assert_frame_equal(data, before)

    def test_08_zero_variance_and_short_samples(self):
        """零方差与少于三个观测的边界情况不产生错误剔除。"""
        for count in (1, 2, 30):
            with self.subTest(count=count):
                frame = observation_frame(count)
                clean, rejected = sigma_clip(frame)
                self.assertEqual(len(clean), count)
                self.assertTrue(rejected.empty)

    def test_09_quality_filters(self):
        """卫星数与 PDOP 筛选可独立使用，输入数据不被修改。"""
        data = observation_frame(8)
        data.loc[1, "satellites"] = 4
        data.loc[3, "pdop"] = 8.0
        original = data.copy(deep=True)
        clean, rejected = filter_quality(data, min_satellites=8, max_pdop=3.0)
        self.assertEqual(len(clean), 6)
        self.assertEqual(len(rejected), 2)
        pd.testing.assert_frame_equal(data, original)

    def test_10_equator_axis_and_settlement_sign(self):
        """独立解析真值：赤道 E=Y，N=Z，沉降=-X 差值。"""
        data = observation_frame(3)
        data.loc[1, ["x", "y", "z"]] = [6378136.997, 0.001, 0.002]
        transformed, metadata = transform_displacements(data, [6378137.0, 0.0, 0.0])
        np.testing.assert_allclose(transformed.loc[1, ["east_mm", "north_mm", "settlement_mm"]].to_numpy(dtype=float),
                                   [1.0, 2.0, 3.0], atol=1e-5)
        np.testing.assert_allclose(transformed["settlement_mm"], -transformed["up_mm"], atol=1e-12)
        self.assertIsInstance(metadata, dict)

    def test_11_known_non_equator_reference(self):
        """45°N、45°E 的独立坐标值检验旋转矩阵与沉降方向。"""
        reference = np.array([3194419.1450605746, 3194419.1450605746, 4487348.408865919])
        data = observation_frame(2)
        data.loc[:, ["x", "y", "z"]] = reference
        data.loc[1, "x"] += 0.125
        transformed, _ = transform_displacements(data, reference)
        actual = transformed.loc[1, ["east_mm", "north_mm", "settlement_mm"]].to_numpy(dtype=float)
        np.testing.assert_allclose(actual, [-88.3883476483, -62.5, -62.5], atol=1e-5)
        lat, lon, height = ecef_to_geodetic(*reference)
        np.testing.assert_allclose([lat, lon, height], [45.0, 45.0, 0.0], atol=1e-5)

    def test_12_geodetic_roundtrip_and_rotation(self):
        """典型纬度和南北极坐标转换可往返，旋转矩阵正交。"""
        for lat, lon, height in [(0.0, 0.0, 0.0), (30.0, 114.0, 50.0),
                                 (-32.5, -70.0, 1000.0), (90.0, 0.0, 0.0), (-90.0, 0.0, 50.0)]:
            with self.subTest(lat=lat, lon=lon):
                xyz = geodetic_to_ecef(lat, lon, height)
                actual = ecef_to_geodetic(*xyz)
                np.testing.assert_allclose(actual, [lat, lon, height], atol=1e-5)
                rotation = ecef_to_enu_rotation(lat, lon)
                np.testing.assert_allclose(rotation @ rotation.T, np.eye(3), atol=1e-12)

    def test_13_irregular_time_rate_and_sample_std(self):
        """非等间隔时间使用真实天数回归，明确区分 OLS 和端点速率。"""
        data = pd.DataFrame({
            "time": pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-04"]),
            "east_mm": [0.0, 2.0, 3.0], "north_mm": [0.0, -2.0, -3.0],
            "settlement_mm": [0.0, 4.0, 6.0],
        })
        result = calculate_statistics(data, segment="all")
        self.assertEqual(len(result), 3)
        east = result[result["direction"] == "east"].iloc[0]
        self.assertAlmostEqual(float(east["mean_mm"]), 5.0 / 3.0)
        self.assertAlmostEqual(float(east["std_mm"]), np.sqrt(7.0 / 3.0))
        self.assertAlmostEqual(float(east["rate_mm_per_day"]), 13.0 / 14.0)
        self.assertAlmostEqual(float(east["endpoint_rate_mm_per_day"]), 1.0)
        self.assertEqual(float(east["max_abs_mm"]), 3.0)
        self.assertEqual(float(east["net_change_mm"]), 3.0)
        self.assertEqual(int(east["count"]), 3)

    def test_14_daily_segments_and_single_point(self):
        """日分段只输出有观测的区间，单点标准差和速率为 NaN。"""
        data = pd.DataFrame({
            "time": pd.to_datetime(["2026-01-01 01:00:00", "2026-01-01 02:00:00", "2026-01-03 01:00:00"]),
            "east_mm": [0.0, 1.0, 2.0], "north_mm": [0.0, -1.0, -2.0],
            "settlement_mm": [0.0, 2.0, 4.0],
        })
        result = calculate_statistics(data, segment="1D")
        self.assertEqual(len(result), 9)
        self.assertEqual(len(result[result["segment"] == "1D"]), 6)
        singleton = result[result["count"] == 1]
        self.assertEqual(len(singleton), 3)
        self.assertTrue(singleton["std_mm"].isna().all())
        self.assertTrue(singleton["rate_mm_per_day"].isna().all())

    def test_15_plot_png_outputs(self):
        """三个时序图均写入 PNG 文件且具有正确文件头。"""
        data, _ = transform_displacements(observation_frame(6))
        paths = plot_displacements(kalman_filter(moving_average(data)), self.directory / "figures")
        self.assertEqual(len(paths), 3)
        for path in paths:
            path = Path(path)
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertGreater(path.stat().st_size, 1000)

    def test_16_two_samples_end_to_end(self):
        """两组样例完整运行并检查粗差数、速率、明细和汇总落盘。"""
        sample1, sample2 = generate_samples(self.directory / "samples")
        output = self.directory / "result"
        result = run_pipeline([sample1, sample2], output, segment="all")
        self.assertTrue(Path(result["summary_path"]).is_file())
        records = result["results"]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["cleaned_count"], 72)
        self.assertEqual(records[0]["outlier_count"], 0)
        self.assertEqual(records[1]["cleaned_count"], 117)
        self.assertEqual(records[1]["outlier_count"], 3)
        for record in records:
            self.assertEqual(record["invalid_count"], 0)
            self.assertEqual(record["quality_count"], 0)
            self.assertEqual(len(record["plots"]), 3)
            self.assertTrue(Path(record["displacements_path"]).is_file())
            self.assertTrue(Path(record["rejected_path"]).is_file())
            for png in record["plots"]:
                self.assertEqual(Path(png).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        summary = pd.read_csv(result["summary_path"])
        self.assertEqual(len(summary), 6)
        ideal, _ = read_gnss_csv(sample1)
        transformed, _ = transform_displacements(ideal)
        rates = calculate_statistics(transformed, segment="all").set_index("direction")
        for direction, expected in {"east": 2.0, "north": -1.0, "settlement": 0.5}.items():
            self.assertAlmostEqual(float(rates.loc[direction, "rate_mm_per_day"]), expected, places=5)
        rejected2 = pd.read_csv(records[1]["rejected_path"])
        self.assertEqual(set(rejected2["source_row"].astype(int)), {22, 62, 102})

    def test_17_sample_generation_reproducibility(self):
        """固定种子使两次生成的观测与元数据完全一致。"""
        first = generate_samples(self.directory / "first")
        second = generate_samples(self.directory / "second")
        for path1, path2 in zip(first, second):
            self.assertEqual(path1.read_bytes(), path2.read_bytes())
        metadata = json.loads((first[0].parent / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["sample_2.csv"]["expected_outliers"], 3)

    def test_18_cli_missing_file_nonzero_exit(self):
        """命令行遇到缺失文件返回非零状态并给出可读错误。"""
        completed = subprocess.run(
            [sys.executable, str(BASE_DIR / "main.py"), str(self.directory / "absent.csv"),
             "--output", str(self.directory / "cli_result")],
            cwd=str(BASE_DIR), capture_output=True, timeout=60,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(b"absent.csv", completed.stdout + completed.stderr)


    def test_19_sigma_uses_sample_standard_deviation(self):
        """以能区分样本/总体标准差的边界数据确认使用 ddof=1。"""
        frame = observation_frame(12)
        values = np.array([9.5] + [1.0, -1.0] * 5 + [1.0])
        frame["y"] = values
        # 第一观测超过总体标准差的 3 倍，但不超过样本标准差的 3 倍。
        self.assertGreater(abs(values[0] - values.mean()), 3 * values.std(ddof=0))
        self.assertLess(abs(values[0] - values.mean()), 3 * values.std(ddof=1))
        clean, rejected = sigma_clip(frame)
        self.assertEqual(len(clean), 12)
        self.assertTrue(rejected.empty)

    def test_20_extra_csv_field_rejected(self):
        """字段数多于标题的 CSV 不能被 pandas 静默错位解析。"""
        path = self.directory / "malformed.csv"
        path.write_text("time,x,y,z,satellites,pdop\nUNEXPECTED,2026-01-01T00:00:00,6378137,0,0,10,1.2\n", encoding="utf-8")
        with self.assertRaises(DataValidationError):
            read_gnss_csv(path)

    def test_21_short_timezone_suffix_rejected(self):
        """+08 短时区后缀也不得被当作无时区的本地时间。"""
        frame = observation_frame(5)
        frame["time"] = frame["time"].dt.strftime("%Y-%m-%dT%H:%M:%S+08")
        with self.assertRaises(DataValidationError):
            read_gnss_csv(self.write_csv(frame))

    def test_22_mixed_timezone_drop_preserves_local_records(self):
        """混入短时区记录时，drop 模式只剔除该条并保留正常记录。"""
        frame = observation_frame(5)
        frame["time"] = frame["time"].dt.strftime("%Y-%m-%dT%H:%M:%S")
        frame.loc[2, "time"] += "+08"
        clean, rejected = read_gnss_csv(self.write_csv(frame), on_invalid="drop")
        self.assertEqual(len(clean), 4)
        self.assertEqual(len(rejected), 1)
        self.assertEqual(int(rejected.iloc[0]["source_row"]), 4)
        self.assertEqual(list(clean["source_row"].astype(int)), [2, 3, 5, 6])
        self.assertIsNone(clean["time"].dt.tz)

    def test_23_hardlinked_output_must_not_overwrite_input(self):
        """明细/对比/报警日志与输入路径或硬链接冲突均在写入前拒绝。"""
        source = self.write_csv(observation_frame(24))
        before = source.read_bytes()
        for filename, options in [("input_displacements.csv", {}),
                                  ("filter_comparison.csv", {"enable_filter": True}),
                                  ("alarm_log.csv", {}), ("selected_summary.csv", {}),
                                  ("filter_comparison.txt", {})]:
            with self.subTest(filename=filename):
                output = self.directory / f"linked_{filename}"
                output.mkdir()
                linked = output / filename
                try:
                    os.link(source, linked)
                except (OSError, NotImplementedError) as exc:
                    self.skipTest(f"当前文件系统无法创建硬链接：{exc}")
                try:
                    with self.assertRaises((DataValidationError, ValueError)):
                        run_pipeline([source], output, segment="all", **options)
                finally:
                    self.assertEqual(source.read_bytes(), before)
                self.assertEqual(list(output.iterdir()), [linked])
        collision = self.write_csv(observation_frame(8), "filter_comparison.csv")
        collision_before = collision.read_bytes()
        with self.assertRaises(ValueError):
            run_pipeline([collision], self.directory, enable_filter=True)
        self.assertEqual(collision.read_bytes(), collision_before)
        self.assertFalse((self.directory / "summary.csv").exists())

    def test_24_moving_average_hand_calculation_and_preserved_input(self):
        """手算三点窗口：尾随等权平均、跨日连续、原始列和索引不变。"""
        source = displacement_frame()
        before = source.copy(deep=True)
        result = moving_average(source, window_size=3)
        expected_east = np.array([0.0, 3.0, 2.0, 6.0, 3.0])
        expected_north = np.array([0.0, 0.0, 8.0 / 3, 8.0 / 3, 8.0 / 3])
        expected_up = np.array([0.0, -1.5, -3.0, -6.0, -9.0])
        np.testing.assert_allclose(result["east_filtered_mm"], expected_east)
        np.testing.assert_allclose(result["north_filtered_mm"], expected_north)
        np.testing.assert_allclose(result["up_filtered_mm"], expected_up)
        np.testing.assert_allclose(result["settlement_filtered_mm"], -expected_up)
        horizontal = np.hypot(expected_east, expected_north)
        np.testing.assert_allclose(result["horizontal_filtered_mm"], horizontal)
        np.testing.assert_allclose(result["displacement_3d_filtered_mm"],
                                   np.hypot(horizontal, expected_up))
        # 第三个点的模长应由平均分量重算，不等于原始模长 (0+6+8)/3。
        self.assertNotAlmostEqual(float(result.iloc[2]["horizontal_filtered_mm"]), 14.0 / 3)
        self.assertEqual(len(result), len(source))
        self.assertIsNot(result, source)
        pd.testing.assert_frame_equal(source, before)
        pd.testing.assert_frame_equal(result[source.columns], before)

    def test_25_moving_average_window_boundaries(self):
        """窗口为一、超过总点数、单点序列均保留所有有效观测。"""
        source = displacement_frame()
        unchanged = moving_average(source, window_size=1)
        columns = ["east", "north", "up", "settlement", "horizontal", "displacement_3d"]
        for direction in columns:
            np.testing.assert_allclose(unchanged[f"{direction}_filtered_mm"],
                                       source[f"{direction}_mm"])
        large = moving_average(source, window_size=20)
        np.testing.assert_allclose(large["east_filtered_mm"], [0.0, 3.0, 2.0, 4.5, 3.0])
        np.testing.assert_allclose(large["north_filtered_mm"], [0.0, 0.0, 8.0 / 3, 2.0, 1.6])
        self.assertFalse(large.filter(like="_filtered_mm").isna().any().any())
        single = moving_average(source.iloc[[3]], window_size=5)
        for direction in columns:
            self.assertAlmostEqual(float(single.iloc[0][f"{direction}_filtered_mm"]),
                                   float(source.iloc[3][f"{direction}_mm"]))

    def test_26_moving_average_invalid_inputs(self):
        """非法窗口、缺列、非有限值及未清洗时序均明确报错。"""
        source = displacement_frame()
        for window in [0, -1, 2.5, 3.0, True, np.bool_(False), "3", None]:
            with self.subTest(window=window), self.assertRaises(ValueError):
                moving_average(source, window_size=window)
        invalid_frames = [source.iloc[:0], source.drop(columns="up_mm"), source.iloc[::-1]]
        duplicate = source.copy()
        duplicate.loc[20, "time"] = duplicate.loc[10, "time"]
        invalid_frames.append(duplicate)
        for value in [np.nan, np.inf]:
            invalid = source.copy()
            invalid.loc[30, "east_mm"] = value
            invalid_frames.append(invalid)
        for index, invalid in enumerate(invalid_frames):
            with self.subTest(invalid=index), self.assertRaises(ValueError):
                moving_average(invalid, window_size=3)

    def test_27_filtered_plot_overlay_and_legend(self):
        """每方向三栏并排、坐标范围一致，三种序列正确且沉降向下。"""
        from matplotlib.figure import Figure
        data = kalman_filter(moving_average(displacement_frame(), 3))
        captured = []
        with patch.object(Figure, "savefig", autospec=True,
                          side_effect=lambda fig, *_a, **_k: captured.append(fig.axes)):
            paths = plot_displacements(data, self.directory / "comparison", filter_mode="kalman")
        self.assertEqual(len(paths), 3)
        for direction, axes in zip(["east", "north", "settlement"], captured):
            self.assertEqual(len(axes), 3)
            for axis, suffix in zip(axes, ["", "_moving_average", "_kalman"]):
                handles, labels = axis.get_legend_handles_labels()
                expected = data[f"{direction}{suffix}_mm"].to_numpy()
                self.assertTrue(any(np.allclose(h.get_ydata(), expected) for h in handles))
                self.assertIsNotNone(axis.get_legend())
                self.assertEqual(len(labels), len(set(labels)))
                self.assertEqual(axis.yaxis_inverted(), direction == "settlement")
                np.testing.assert_allclose(axis.get_xlim(), axes[0].get_xlim())
                np.testing.assert_allclose(axis.get_ylim(), axes[0].get_ylim())
            self.assertEqual([ax.get_subplotspec().colspan.start for ax in axes], [0, 1, 2])
            self.assertTrue(all(ax.get_subplotspec().rowspan.start == 0 for ax in axes))
            self.assertTrue("当前输出" in axes[2].get_title(loc="left")
                            or "Selected output" in axes[2].get_title(loc="left"))
        for invalid in [data.drop(columns="north_moving_average_mm"),
                        data.drop(columns="east_kalman_mm"), displacement_frame()]:
            with self.assertRaises(ValueError):
                plot_displacements(invalid, self.directory / "partial")
        with self.assertRaises(ValueError):
            plot_displacements(data, self.directory / "bad_mode", filter_mode="invalid")

    def test_28_samples_filter_statistics_comparison(self):
        """两样例三组统计使用相同历元和分段，独立复算均值、标准差、峰值及速率。"""
        samples = generate_samples(self.directory / "samples")
        report = run_pipeline(samples, self.directory / "filtered", segment="1D",
                              filter_mode="moving_average", filter_window=5)
        comparison = pd.read_csv(report["filter_comparison_path"])
        summary = pd.read_csv(report["summary_path"])
        self.assertEqual(set(comparison["series"]), {"original", "moving_average", "kalman"})
        self.assertEqual(len(comparison), 3 * len(summary))
        original = comparison[comparison["series"] == "original"].drop(columns="series").reset_index(drop=True)
        pd.testing.assert_frame_equal(original[summary.columns], summary)
        keys = ["source_file", "segment", "window_start", "window_end", "direction", "count"]
        for series in ["moving_average", "kalman"]:
            filtered = comparison[comparison["series"] == series].reset_index(drop=True)
            pd.testing.assert_frame_equal(original[keys], filtered[keys])
            for record in report["results"]:
                data = pd.read_csv(record["displacements_path"], parse_dates=["time"])
                self.assertEqual(len(data), record["cleaned_count"])
                self.assertEqual(len(record["plots"]), 3)
                for direction in ["east", "north", "up", "settlement", "horizontal", "displacement_3d"]:
                    self.assertTrue(np.isfinite(data[f"{direction}_{series}_mm"]).all())
                days = (data["time"] - data["time"].iloc[0]).dt.total_seconds().to_numpy() / 86400
                centered = days - days.mean()
                for direction in ["east", "north", "settlement"]:
                    values = data[f"{direction}_{series}_mm"].to_numpy()
                    row = filtered[(filtered["source_file"] == Path(record["source_file"]).name)
                                   & (filtered["segment"] == "overall")
                                   & (filtered["direction"] == direction)].iloc[0]
                    self.assertAlmostEqual(float(row["mean_mm"]), values.mean(), places=7)
                    self.assertAlmostEqual(float(row["std_mm"]), values.std(ddof=1), places=7)
                    self.assertAlmostEqual(float(row["max_abs_mm"]), np.abs(values).max(), places=7)
                    rate = np.dot(centered, values - values.mean()) / np.dot(centered, centered)
                    self.assertAlmostEqual(float(row["rate_mm_per_day"]), rate, places=7)
        selected = comparison[comparison["series"] == "moving_average"].reset_index(drop=True)
        pd.testing.assert_frame_equal(pd.read_csv(report["selected_summary_path"]), selected)
        explanation = Path(report["filter_explanation_path"]).read_text(encoding="utf-8")
        for word in ["卡尔曼", "滑动平均", "本次运行", "moving_average", "sample_1.csv", "sample_2.csv"]:
            self.assertIn(word, explanation)
        self.assertEqual(report["parameters"]["filter_method"], "trailing_moving_average")
        overall = comparison[comparison["segment"] == "overall"]
        metrics = ["mean_mm", "std_mm", "max_abs_mm", "rate_mm_per_day"]
        print("\n样例三组整体统计（std 包含趋势，不代表精度）：")
        print(overall[["source_file", "direction", "series", *metrics]].to_string(
            index=False, float_format=lambda v: f"{v:.6f}"))

    def test_29_pipeline_filter_switch_and_validation(self):
        """旧开关兼容；none 无选中滤波别名，但三组比较始终生成。"""
        source = self.write_csv(observation_frame(12))
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            for enable in [None, False, True]:
                output = self.directory / f"api_{enable}"
                options = {} if enable is None else {"enable_filter": enable, "filter_window": 1}
                report = run_pipeline([source], output, segment="all", **options)
                data = pd.read_csv(report["results"][0]["displacements_path"])
                enabled = enable is True
                self.assertEqual(report["parameters"]["enable_filter"], enabled)
                self.assertEqual(bool(data.filter(like="_filtered_mm").shape[1]), enabled)
                self.assertTrue(Path(report["filter_comparison_path"]).is_file())
                self.assertEqual(report["parameters"]["filter_mode"], "moving_average" if enabled else "none")
                if enabled:
                    np.testing.assert_allclose(data["east_filtered_mm"], data["east_mm"])
        for window in [0, -2, 1.5, True]:
            with self.subTest(window=window), self.assertRaises(ValueError):
                run_pipeline([source], self.directory / "invalid_api", filter_window=window)
        self.assertFalse((self.directory / "invalid_api").exists())

    def test_30_cli_filter_enable_and_disable(self):
        """命令行启闭开关和窗口配置传入流水线并记录到报告。"""
        source = self.write_csv(observation_frame(12))
        for flag, enabled in [("--enable-filter", True), ("--disable-filter", False)]:
            with self.subTest(flag=flag):
                output = self.directory / flag.removeprefix("--")
                completed = subprocess.run(
                    [sys.executable, str(BASE_DIR / "main.py"), str(source), "--output", str(output),
                     "--segment", "all", flag, "--filter-window", "3"],
                    cwd=str(BASE_DIR), capture_output=True, timeout=60,
                )
                self.assertEqual(completed.returncode, 0, (completed.stdout + completed.stderr).decode("utf-8", errors="replace"))
                batch = json.loads((output / "batch_report.json").read_text(encoding="utf-8"))
                report = batch["results"][0]
                self.assertEqual(report["parameters"]["enable_filter"], enabled)
                self.assertEqual(report["parameters"]["filter_window"], 3)
                self.assertTrue(Path(report["filter_comparison_path"]).is_file())

    def test_31_cli_filter_invalid_arguments(self):
        """命令行拒绝零/非整数窗口及互斥开关，并且不创建输出。"""
        source = self.write_csv(observation_frame(12))
        for flags in [["--enable-filter", "--filter-window", "0"],
                      ["--filter-window", "2.5"], ["--enable-filter", "--disable-filter"]]:
            with self.subTest(flags=flags):
                output = self.directory / "invalid_cli"
                completed = subprocess.run(
                    [sys.executable, str(BASE_DIR / "main.py"), str(source), "--output", str(output), *flags],
                    cwd=str(BASE_DIR), capture_output=True, timeout=60,
                )
                self.assertNotEqual(completed.returncode, 0)
                self.assertFalse(output.exists())


    def test_32_alarm_hand_calculation_and_event_records(self):
        """绝对位移严格超阈值才报警，正负和连续多方向超限均完整记录。"""
        source = alarm_frame()
        before = source.copy(deep=True)
        alarms = detect_alarms(source, east_threshold=5, north_threshold=3,
                               vertical_threshold=2, source_file="station.csv")
        self.assertEqual(list(alarms.columns), ALARM_LOG_COLUMNS)
        self.assertEqual(len(alarms), 9)
        self.assertEqual(alarms["source_row"].tolist(), [4, 4, 4, 5, 5, 5, 6, 6, 6])
        self.assertEqual(alarms["direction"].tolist(), ["east", "north", "vertical"] * 3)
        self.assertEqual(alarms["source_file"].tolist(), ["station.csv"] * 9)
        np.testing.assert_allclose(alarms["displacement_mm"], [-6, -4, -3, 7, 4, 3, 8, -5, -4])
        np.testing.assert_allclose(alarms["threshold_mm"], [5, 3, 2] * 3)
        np.testing.assert_allclose(alarms["exceedance_mm"], [1, 1, 1, 2, 1, 1, 3, 2, 2])
        self.assertTrue(alarms["time"].is_monotonic_increasing)
        for _, alarm in alarms.iterrows():
            point = source[source["source_row"] == alarm["source_row"]].iloc[0]
            self.assertEqual(alarm["time"], point["time"])
            coordinates = ["x", "y", "z", "east_mm", "north_mm", "settlement_mm"]
            np.testing.assert_allclose(alarm[coordinates].to_numpy(dtype=float),
                                       point[coordinates].to_numpy(dtype=float), rtol=0, atol=0)
        pd.testing.assert_frame_equal(source, before)

    def test_33_alarm_optional_directions_and_empty_logs(self):
        """阈值按方向独立启用，禁用/未超限/空输入返回一致表头。"""
        source = alarm_frame()
        for direction in ["east", "north", "vertical"]:
            with self.subTest(direction=direction):
                threshold = {"east": 5, "north": 3, "vertical": 2}[direction]
                result = detect_alarms(source, **{f"{direction}_threshold": threshold})
                self.assertEqual(set(result["direction"]), {direction})
                self.assertEqual(result["source_row"].tolist(), [4, 5, 6])
        for result in [detect_alarms(source), detect_alarms(source, east_threshold=100),
                       detect_alarms(pd.DataFrame(), east_threshold=5)]:
            self.assertTrue(result.empty)
            self.assertEqual(list(result.columns), ALARM_LOG_COLUMNS)
        missing_row = detect_alarms(source.drop(columns="source_row"), east_threshold=5)
        self.assertEqual(len(missing_row), 3)
        self.assertTrue(missing_row["source_row"].isna().all())
        self.assertEqual(validate_thresholds(), {"east": None, "north": None, "vertical": None})
        self.assertEqual(validate_thresholds("2.5", np.float64(3), 4),
                         {"east": 2.5, "north": 3.0, "vertical": 4.0})

    def test_34_alarm_invalid_thresholds_and_data(self):
        """阈值拒绝非正/非有限/布尔/数组，报警输入缺列和非法值不能被忽略。"""
        invalid_values = [0, -1, np.nan, np.inf, -np.inf, True, np.bool_(False),
                          "abc", "", [1], np.array([1.0]), {"value": 1}]
        for direction in ["east", "north", "vertical"]:
            for value in invalid_values:
                with self.subTest(direction=direction, value=repr(value)):
                    with self.assertRaises(ValueError) as error:
                        validate_thresholds(**{f"{direction}_threshold": value})
                    self.assertIn("阈值", str(error.exception))
        source = alarm_frame()
        invalid_frames = [source.drop(columns="x"), source.drop(columns="settlement_mm")]
        for column, value in [("x", np.inf), ("north_mm", np.nan), ("time", "invalid-time")]:
            invalid = source.copy()
            invalid[column] = invalid[column].astype(object)
            invalid.loc[2, column] = value
            invalid_frames.append(invalid)
        for index, invalid in enumerate(invalid_frames):
            with self.subTest(frame=index), self.assertRaises(ValueError):
                detect_alarms(invalid, east_threshold=5)
        output = self.directory / "invalid_threshold"
        with self.assertRaises(ValueError):
            run_pipeline([self.directory / "not_needed.csv"], output, east_threshold="invalid")
        self.assertFalse(output.exists())

    def test_35_samples_alarms_use_unfiltered_displacements(self):
        """两样例开启滤波前后报警完全一致，坐标、方向和事件/历元计数正确。"""
        samples = generate_samples(self.directory / "samples")
        thresholds = {"east_threshold": 2.1, "north_threshold": 1.1, "vertical_threshold": 0.55}
        reports = []
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            for enabled in [False, True]:
                reports.append(run_pipeline(samples, self.directory / f"alarm_filter_{enabled}",
                                            segment="all", enable_filter=enabled,
                                            filter_window=5, **thresholds))
        original_log, filtered_log = [pd.read_csv(report["alarm_log_path"], parse_dates=["time"])
                                      for report in reports]
        pd.testing.assert_frame_equal(original_log, filtered_log)
        self.assertGreater(len(original_log), 0)
        self.assertEqual(list(original_log.columns), ALARM_LOG_COLUMNS)
        self.assertEqual(reports[0]["alarm_count"], len(original_log))
        self.assertEqual(reports[1]["alarm_count"], len(original_log))
        pd.testing.assert_frame_equal(pd.read_csv(reports[0]["summary_path"]),
                                      pd.read_csv(reports[1]["summary_path"]))
        expected_events = set()
        for record in reports[1]["results"]:
            filename = Path(record["source_file"]).name
            events = original_log[original_log["source_file"] == filename]
            self.assertEqual(record["alarm_count"], len(events))
            self.assertEqual(record["alarm_point_count"], events["time"].nunique())
            displacement = pd.read_csv(record["displacements_path"], parse_dates=["time"])
            source_by_row = displacement.set_index("source_row")
            for direction, column in [("east", "east_mm"), ("north", "north_mm"),
                                      ("vertical", "settlement_mm")]:
                threshold = thresholds[f"{direction}_threshold"]
                rows = displacement.loc[displacement[column].abs() > threshold, "source_row"]
                expected_events.update((filename, int(row), direction) for row in rows)
            for _, alarm in events.iterrows():
                point = source_by_row.loc[alarm["source_row"]]
                np.testing.assert_allclose(alarm[["x", "y", "z"]].to_numpy(dtype=float),
                                           point[["x", "y", "z"]].to_numpy(dtype=float),
                                           rtol=0, atol=2e-9)
                self.assertEqual(alarm["time"], point["time"])
                self.assertGreater(float(alarm["exceedance_mm"]), 0)
            if filename == "sample_2.csv":
                self.assertTrue(set(events["source_row"]).isdisjoint({22, 62, 102}))
        actual_events = set(zip(original_log["source_file"], original_log["source_row"].astype(int),
                                original_log["direction"]))
        self.assertEqual(actual_events, expected_events)
        parameters = reports[1]["parameters"]
        self.assertEqual(parameters["alarm_thresholds_mm"], {"east": 2.1, "north": 1.1, "vertical": 0.55})
        self.assertEqual(parameters["alarm_basis"], "cleaned_unfiltered_displacement")
        self.assertEqual(parameters["alarm_rule"], "abs(displacement_mm) > threshold_mm")

    def test_36_alarm_empty_output_replaces_stale_log(self):
        """每次均写报警日志，关闭或未超限时用空表覆盖旧报警，保护同名输入。"""
        data = observation_frame(12)
        data["y"] = np.arange(12, dtype=float) / 1000.0
        source = self.write_csv(data)
        output = self.directory / "alarm_reuse"
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            first = run_pipeline([source], output, east_threshold=5.5)
            self.assertEqual(first["alarm_count"], 6)
            for threshold in [None, 100.0]:
                report = run_pipeline([source], output, east_threshold=threshold)
                log = pd.read_csv(report["alarm_log_path"])
                self.assertTrue(log.empty)
                self.assertEqual(list(log.columns), ALARM_LOG_COLUMNS)
                self.assertEqual(report["alarm_count"], 0)
                self.assertEqual(report["results"][0]["alarm_count"], 0)
                self.assertEqual(report["results"][0]["alarm_point_count"], 0)
        collision = self.write_csv(observation_frame(12), "alarm_log.csv")
        before = collision.read_bytes()
        with self.assertRaises(ValueError):
            run_pipeline([collision], self.directory)
        self.assertEqual(collision.read_bytes(), before)
        self.assertFalse((self.directory / "summary.csv").exists())

    def test_37_alarm_plot_red_triangles_at_raw_points(self):
        """仅原始面板显示正确的超限红三角，滤波面板不混淆告警依据。"""
        from matplotlib import dates as mdates
        from matplotlib.figure import Figure
        from matplotlib.markers import MarkerStyle
        source = alarm_frame()
        data = kalman_filter(moving_average(source, 3))
        alarms = detect_alarms(source, east_threshold=5, north_threshold=3, vertical_threshold=2)
        captured = []
        with patch.object(Figure, "savefig", autospec=True,
                          side_effect=lambda fig, *_a, **_k: captured.append(fig.axes)):
            paths = plot_displacements(data, self.directory / "alarm_plot", alarms=alarms, filter_mode="kalman")
        self.assertEqual(len(paths), 3)
        triangle = MarkerStyle("^")
        shape = triangle.get_path().transformed(triangle.get_transform())
        for axes, direction in zip(captured, ["east", "north", "vertical"]):
            events = alarms[alarms["direction"] == direction]
            self.assertEqual(len(axes[0].collections), 1)
            markers = axes[0].collections[0]
            offsets = np.asarray(markers.get_offsets(), dtype=float)
            np.testing.assert_allclose(offsets[:, 0], mdates.date2num(events["time"]))
            np.testing.assert_allclose(offsets[:, 1], events["displacement_mm"])
            np.testing.assert_allclose(markers.get_paths()[0].vertices, shape.vertices)
            colors = markers.get_facecolors()
            self.assertTrue(np.all(colors[:, 0] > 0.65))
            self.assertTrue(np.all(colors[:, 1:3] < 0.35))
            self.assertEqual(len(axes[0].get_legend_handles_labels()[0]), 2)
            self.assertTrue(all(len(ax.collections) == 0 for ax in axes[1:]))
            self.assertTrue(all(ax.yaxis_inverted() == (direction == "vertical") for ax in axes))
        captured.clear()
        with patch.object(Figure, "savefig", autospec=True,
                          side_effect=lambda fig, *_a, **_k: captured.append(fig.axes)):
            plot_displacements(data, self.directory / "quiet_plot", alarms=detect_alarms(source))
        self.assertTrue(all(len(ax.collections) == 0 for axes in captured for ax in axes))

    def test_38_cli_alarm_thresholds_and_counts(self):
        """命令行三向阈值正确传入，滤波开启时仍记录全部原始超限历元。"""
        data = observation_frame(12)
        values = np.arange(12, dtype=float)
        data["y"] = values / 1000.0
        data["z"] = -values / 2000.0
        data["x"] -= values / 4000.0
        source = self.write_csv(data)
        output = self.directory / "cli_alarms"
        completed = subprocess.run(
            [sys.executable, str(BASE_DIR / "main.py"), str(source), "--output", str(output),
             "--east-threshold", "5.5", "--north-threshold", "2.75", "--vertical-threshold", "1.375",
             "--enable-filter", "--filter-window", "3"],
            cwd=str(BASE_DIR), capture_output=True, timeout=60,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(completed.returncode, 0, (completed.stdout + completed.stderr).decode("utf-8", errors="replace"))
        batch = json.loads((output / "batch_report.json").read_text(encoding="utf-8"))
        report = batch["results"][0]
        self.assertEqual(report["parameters"]["alarm_thresholds_mm"],
                         {"east": 5.5, "north": 2.75, "vertical": 1.375})
        self.assertEqual(report["alarm_count"], 18)
        self.assertEqual(report["results"][0]["alarm_point_count"], 6)
        log = pd.read_csv(report["alarm_log_path"])
        self.assertEqual(len(log), 18)
        self.assertEqual(set(log["source_row"].astype(int)), set(range(8, 14)))

    def test_39_cli_alarm_invalid_threshold_messages(self):
        """非法命令行阈值用中文友好错误返回非零状态，无追踪栈且不落盘。"""
        source = self.write_csv(observation_frame(12))
        flags = [("--east-threshold", "0"), ("--north-threshold", "-1"),
                 ("--vertical-threshold", "NaN"), ("--east-threshold", "inf"),
                 ("--north-threshold", "abc"), ("--vertical-threshold", ""),
                 ("--east-threshold", "-inf"), ("--north-threshold", "-1e3"),
                 ("--vertical-threshold", "-1e-3")]
        for option, value in flags:
            with self.subTest(option=option, value=value):
                output = self.directory / "bad_threshold_cli"
                completed = subprocess.run(
                    [sys.executable, str(BASE_DIR / "main.py"), str(source), "--output", str(output), option, value],
                    cwd=str(BASE_DIR), capture_output=True, timeout=60,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                )
                message = (completed.stdout + completed.stderr).decode("utf-8", errors="replace")
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn("[错误]", message)
                self.assertIn("阈值", message)
                self.assertNotIn("Traceback", message)
                self.assertFalse(output.exists())


    def test_40_kalman_independent_hand_calculation(self):
        """用独立分数真值验证状态递推、Q 离散化、不等间隔及沉降符号。"""
        source = displacement_frame().iloc[:3].copy()
        source["time"] = pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-04"])
        source["east_mm"] = [0.0, 2.0, 6.0]
        source["north_mm"] = -2 * source["east_mm"]
        source["up_mm"] = -source["east_mm"] / 2
        source["settlement_mm"] = -source["up_mm"]
        before = source.copy(deep=True)
        result = kalman_filter(source, process_noise=0, measurement_noise=1, initial_velocity_variance=1)
        # t=1增益[2/3,1/3]；t=3增益[14/17,5/17]，来自手算协方差。
        expected = np.array([0.0, 4 / 3, 92 / 17])
        np.testing.assert_allclose(result["east_kalman_mm"], expected, rtol=0, atol=1e-12)
        np.testing.assert_allclose(result["north_kalman_mm"], -2 * expected)
        np.testing.assert_allclose(result["up_kalman_mm"], -expected / 2)
        np.testing.assert_allclose(result["settlement_kalman_mm"], expected / 2)
        np.testing.assert_allclose(result["horizontal_kalman_mm"], np.sqrt(5) * expected)
        np.testing.assert_allclose(result["displacement_3d_kalman_mm"], np.sqrt(5.25) * expected)
        pd.testing.assert_frame_equal(source, before)
        pd.testing.assert_frame_equal(result[source.columns], before)
        second = source.iloc[:2].copy()
        second["time"] = pd.to_datetime(["2026-01-01", "2026-01-03"])
        second["east_mm"] = [0.0, 7.0]
        # dt=2、q=3、R=2、初速方差4 => P^-00=2+16+8=26，K=26/28。
        answer = kalman_filter(second, process_noise=3, measurement_noise=2, initial_velocity_variance=4)
        self.assertAlmostEqual(answer["east_kalman_mm"].iloc[1], 6.5, places=12)

    def test_41_kalman_single_constant_causality_and_gaps(self):
        """首点不重复更新，常值保持，未来数据不改历史，实际时间间隔影响增益。"""
        source = displacement_frame()
        single = kalman_filter(source.iloc[:1])
        for direction in ["east", "north", "up", "settlement"]:
            self.assertEqual(single[f"{direction}_kalman_mm"].iloc[0], source[f"{direction}_mm"].iloc[0])
        constant = source.copy()
        for column, value in [("east_mm", 4.0), ("north_mm", -2.0), ("up_mm", -3.0), ("settlement_mm", 3.0)]:
            constant[column] = value
        result = kalman_filter(constant)
        for direction in ["east", "north", "up", "settlement"]:
            np.testing.assert_allclose(result[f"{direction}_kalman_mm"], constant[f"{direction}_mm"])
        whole, prefix = kalman_filter(source), kalman_filter(source.iloc[:3])
        pd.testing.assert_frame_equal(whole.filter(like="_kalman_mm").iloc[:3], prefix.filter(like="_kalman_mm"))
        pair = source.iloc[:2].copy()
        pair["time"] = pd.to_datetime(["2026-01-01 00:00", "2026-01-01 01:00"])
        short = kalman_filter(pair, process_noise=0)
        pair["time"] = pd.to_datetime(["2026-01-01", "2026-01-03"])
        long = kalman_filter(pair, process_noise=0)
        self.assertGreater(long["east_kalman_mm"].iloc[1], short["east_kalman_mm"].iloc[1])
        for unit in ["s", "ms", "us", "ns"]:
            converted = pair.copy()
            converted["time"] = converted["time"].astype(f"datetime64[{unit}]")
            np.testing.assert_allclose(kalman_filter(converted)["east_kalman_mm"],
                                       kalman_filter(pair)["east_kalman_mm"])

    def test_42_kalman_invalid_parameters_and_inputs(self):
        """噪声和初始方差拒绝非法值，时序和位移输入错误清楚报错。"""
        for parameter in ["process_noise", "measurement_noise", "initial_velocity_variance"]:
            bad = [-1, np.nan, np.inf, -np.inf, True, np.bool_(False), "1", None, [1]]
            if parameter != "process_noise":
                bad.append(0)
            for value in bad:
                with self.subTest(parameter=parameter, value=repr(value)), self.assertRaises(ValueError):
                    kalman_filter(displacement_frame(), **{parameter: value})
        self.assertEqual(validate_kalman_parameters(0, 2, 3), (0.0, 2.0, 3.0))
        source = displacement_frame()
        duplicate = source.copy()
        duplicate.loc[20, "time"] = duplicate.loc[10, "time"]
        timezone = source.copy()
        timezone["time"] = timezone["time"].dt.tz_localize("UTC")
        nonfinite = source.copy()
        nonfinite.loc[30, "up_mm"] = np.inf
        for invalid in [source.iloc[:0], source.iloc[::-1], duplicate, timezone,
                        source.drop(columns="north_mm"), nonfinite, None]:
            with self.assertRaises(ValueError):
                kalman_filter(invalid)

    def test_43_seeded_known_trend_rmse_comparison(self):
        """固定种子的线性真值试验比较RMSE，不据此宣称实际监测必然改善。"""
        rng = np.random.default_rng(20261124)
        days = np.r_[0.0, np.cumsum(rng.uniform(0.5, 1.5, 239)) / 24]
        source = pd.DataFrame({"time": pd.Timestamp("2026-01-01") + pd.to_timedelta(days, unit="D")})
        truth = {}
        for direction, rate in [("east", 1.5), ("north", -0.8), ("up", -0.4)]:
            truth[direction] = rate * days
            noise = rng.normal(0, 0.2, len(days))
            noise[0] = 0.0
            source[f"{direction}_mm"] = truth[direction] + noise
        source["settlement_mm"] = -source["up_mm"]
        data = kalman_filter(moving_average(source, 5), process_noise=0.01, measurement_noise=0.04)
        print("\n已知线性真值 RMSE（mm，排除前20个初始化历元）：")
        for direction in ["east", "north", "up"]:
            scores = {}
            for series, suffix in [("original", ""), ("moving_average", "_moving_average"), ("kalman", "_kalman")]:
                errors = data[f"{direction}{suffix}_mm"].to_numpy()[20:] - truth[direction][20:]
                scores[series] = float(np.sqrt(np.mean(errors ** 2)))
            print(f"  {direction}: {scores}")
            self.assertLess(scores["moving_average"], scores["original"])
            self.assertLess(scores["kalman"], scores["original"])

    def test_44_three_modes_selected_results_and_identical_alarms(self):
        """三模式只改变选定结果；三组比较、原始统计和告警保持一致。"""
        data = observation_frame(12)
        data["y"] = np.arange(12) / 1000
        source = self.write_csv(data)
        logs, summaries, comparisons = [], [], []
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            for mode in ["none", "moving_average", "kalman"]:
                report = run_pipeline([source], self.directory / mode, filter_mode=mode,
                                      east_threshold=5.5, kalman_process_noise=0.03,
                                      kalman_measurement_noise=0.1, kalman_initial_velocity_variance=2)
                logs.append(pd.read_csv(report["alarm_log_path"]))
                summaries.append(pd.read_csv(report["summary_path"]))
                comp = pd.read_csv(report["filter_comparison_path"])
                comparisons.append(comp)
                selected = pd.read_csv(report["selected_summary_path"])
                series = "original" if mode == "none" else mode
                pd.testing.assert_frame_equal(selected, comp[comp["series"] == series].reset_index(drop=True))
                detail = pd.read_csv(report["results"][0]["displacements_path"])
                for direction in ["east", "north", "up", "settlement", "horizontal", "displacement_3d"]:
                    self.assertIn(f"{direction}_moving_average_mm", detail)
                    self.assertIn(f"{direction}_kalman_mm", detail)
                    if mode == "none":
                        self.assertNotIn(f"{direction}_filtered_mm", detail)
                    else:
                        np.testing.assert_array_equal(detail[f"{direction}_filtered_mm"], detail[f"{direction}_{mode}_mm"])
                self.assertEqual(report["parameters"]["filter_mode"], mode)
                self.assertEqual(report["parameters"]["kalman_process_noise"], 0.03)
                self.assertEqual(report["parameters"]["kalman_measurement_noise"], 0.1)
                self.assertEqual(report["parameters"]["kalman_initial_velocity_variance"], 2)
                self.assertEqual(report["alarm_count"], 6)
        for index in [1, 2]:
            pd.testing.assert_frame_equal(logs[0], logs[index])
            pd.testing.assert_frame_equal(summaries[0], summaries[index])
            pd.testing.assert_frame_equal(comparisons[0], comparisons[index])
        self.assertEqual(resolve_filter_mode(), "none")
        self.assertEqual(resolve_filter_mode(enable_filter=True), "moving_average")

    def test_45_cli_three_modes_and_kalman_parameters(self):
        """命令行三模式均可运行，保存卡尔曼参数与对应正式统计。"""
        source = self.write_csv(observation_frame(12))
        for mode in ["none", "moving_average", "kalman"]:
            output = self.directory / f"cli_{mode}"
            completed = subprocess.run(
                [sys.executable, "-X", "utf8", str(BASE_DIR / "main.py"), str(source), "--output", str(output),
                 "--filter-mode", mode, "--kalman-process-noise", "0", "--kalman-measurement-noise", "0.25",
                 "--kalman-initial-velocity-variance", "2"], cwd=str(BASE_DIR), capture_output=True, timeout=60)
            self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", errors="replace"))
            batch = json.loads((output / "batch_report.json").read_text(encoding="utf-8"))
            report = batch["results"][0]
            self.assertEqual(report["parameters"]["filter_mode"], mode)
            self.assertEqual(report["parameters"]["kalman_process_noise"], 0)
            self.assertEqual(report["parameters"]["kalman_measurement_noise"], 0.25)
            self.assertEqual(report["parameters"]["kalman_initial_velocity_variance"], 2)
            selected = pd.read_csv(report["selected_summary_path"])
            self.assertEqual(set(selected["series"]), {"original" if mode == "none" else mode})
            self.assertTrue(Path(report["filter_explanation_path"]).is_file())

    def test_46_invalid_modes_and_noise_create_no_output(self):
        """非法模式、互斥旧开关和噪声参数友好失败，不产生输出。"""
        source = self.write_csv(observation_frame(12))
        output = self.directory / "invalid_modes"
        for options in [{"filter_mode": "unknown"}, {"filter_mode": True},
                        {"filter_mode": "kalman", "enable_filter": True},
                        {"filter_mode": "moving_average", "enable_filter": False},
                        {"enable_filter": 1}, {"kalman_process_noise": -1},
                        {"kalman_measurement_noise": 0}, {"kalman_initial_velocity_variance": np.inf}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                run_pipeline([source], output, **options)
            self.assertFalse(output.exists())
        for flags in [["--filter-mode", "bad"], ["--filter-mode", "kalman", "--enable-filter"],
                      ["--kalman-process-noise", "-1"], ["--kalman-measurement-noise", "NaN"],
                      ["--kalman-initial-velocity-variance", "0"], ["--kalman-measurement-noise", "abc"]]:
            completed = subprocess.run(
                [sys.executable, "-X", "utf8", str(BASE_DIR / "main.py"), str(source), "--output", str(output), *flags],
                cwd=str(BASE_DIR), capture_output=True, timeout=60)
            self.assertNotEqual(completed.returncode, 0)
            message = (completed.stdout + completed.stderr).decode("utf-8", errors="replace")
            self.assertIn("[错误]", message)
            self.assertNotIn("Traceback", message)
            self.assertFalse(output.exists())


    def test_47_batch_scan_isolation_progress_and_corrupt_csv(self):
        """扫描含大写扩展名的全部直接子层 CSV，坏文件居中不影响三组独立产物。"""
        samples = self.directory / "samples"
        samples.mkdir()
        specifications = [("10_alpha.csv", 1, 6), ("30_beta.CSV", 2, 9), ("40_gamma.csv", 3, 10)]
        sources = {}
        for name, scale, expected_alarms in specifications:
            data = observation_frame(12)
            data["y"] = np.arange(12, dtype=float) * scale / 1000.0
            source = self.write_csv(data, f"samples/{name}")
            sources[name] = (source, source.read_bytes(), scale, expected_alarms)
        broken = samples / "20_broken.csv"
        broken.write_text("time,x,y,z,satellites,pdop\nEXTRA,2026-01-01,6378137,0,0,16,1.2\n", encoding="utf-8")
        (samples / "notes.txt").write_text("not CSV", encoding="utf-8")
        (samples / "nested").mkdir()
        self.write_csv(observation_frame(12), "samples/nested/ignored.csv")
        output = self.directory / "batch_result"
        console = io.StringIO()
        with contextlib.redirect_stdout(console):
            batch = run_batch(input_dir=samples, output_dir=output, segment="all", filter_mode="kalman",
                              east_threshold=5.5)
        self.assertEqual((batch["total_files"], batch["success_count"], batch["failed_count"]), (4, 3, 1))
        self.assertEqual(batch["status"], "partial")
        self.assertEqual(batch["report_status"], "generated")
        self.assertEqual([Path(item["source_file"]).name for item in batch["results"]],
                         [item[0] for item in specifications])
        self.assertEqual([item["index"] for item in batch["results"]], [1, 3, 4])
        for index in range(1, 5):
            self.assertIn(f"[处理 {index}/4]", console.getvalue())
        self.assertEqual(batch["errors"][0]["index"], 2)
        self.assertEqual(Path(batch["errors"][0]["source_file"]), broken.resolve())
        self.assertTrue(batch["errors"][0]["error_type"])
        self.assertTrue(batch["errors"][0]["message"])
        for report in batch["results"]:
            name = Path(report["source_file"]).name
            source, original, scale, alarm_count = sources[name]
            subdir = output / source.stem
            self.assertEqual(Path(report["output_dir"]), subdir.resolve())
            self.assertEqual(report["parameters"]["filter_mode"], "kalman")
            self.assertEqual(len(report["results"]), 1)
            record = report["results"][0]
            self.assertEqual(record["cleaned_count"], 12)
            self.assertEqual(report["alarm_count"], alarm_count)
            self.assertEqual(len(record["plots"]), 3)
            for filename in [report["summary_path"], report["selected_summary_path"],
                             report["filter_comparison_path"], report["filter_explanation_path"],
                             report["alarm_log_path"], report["processing_report_path"],
                             record["displacements_path"], record["rejected_path"], *record["plots"]]:
                target = Path(filename)
                self.assertEqual(target.parent, subdir.resolve())
                self.assertTrue(target.is_file(), filename)
            for png in record["plots"]:
                self.assertEqual(Path(png).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            summary = pd.read_csv(report["summary_path"])
            self.assertEqual(set(summary["source_file"]), {name})
            east = summary.loc[summary["direction"] == "east", "max_abs_mm"].iloc[0]
            self.assertAlmostEqual(east, 11.0 * scale, places=7)
            alarms = pd.read_csv(report["alarm_log_path"])
            self.assertEqual(set(alarms["source_file"]), {name})
            self.assertEqual(len(alarms), alarm_count)
            self.assertEqual(source.read_bytes(), original)
        self.assertFalse((output / "ignored").exists())
        self.assertFalse((output / "summary.csv").exists())
        errors = pd.read_csv(batch["error_log_path"])
        self.assertEqual(len(errors), 1)
        self.assertEqual(Path(errors.iloc[0]["source_file"]), broken.resolve())
        saved = json.loads(Path(batch["batch_report_path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "partial")
        self.assertEqual(saved["total_files"], 4)
        self.assertEqual(saved["results"], batch["results"])
        self.assertEqual(saved["errors"], batch["errors"])

    def test_48_batch_global_configuration_rejected_before_output(self):
        """全局参数错误即使面对空目录也提前报错，不能伪装成逐文件失败。"""
        empty = self.directory / "empty_samples"
        empty.mkdir()
        source = self.write_csv(observation_frame(12))
        invalid_options = [{"filter_mode": "invalid"}, {"filter_window": 0},
                           {"kalman_measurement_noise": 0}, {"east_threshold": -1},
                           {"segment": "not-a-frequency"}, {"on_invalid": "ignore"},
                           {"sigma": 0}, {"max_iterations": 0},
                           {"min_satellites": -1}, {"max_pdop": 0},
                           {"reference_xyz": [0, 0]}, {"encoding": "no-such-codec"},
                           {"encoding": "base64_codec"}]
        for index, options in enumerate(invalid_options):
            for populated in [False, True]:
                with self.subTest(options=options, populated=populated):
                    output = self.directory / f"invalid_batch_{index}_{populated}"
                    with self.assertRaises((ValueError, TypeError, LookupError)):
                        run_batch(input_files=[source] if populated else None,
                                  input_dir=empty, output_dir=output, **options)
                    self.assertFalse(output.exists())

    def test_49_batch_empty_and_all_bad_reports(self):
        """空目录和全部损坏目录分别报告 empty/failed，并保存有表头的错误日志。"""
        for state in ["empty", "failed"]:
            with self.subTest(state=state):
                samples = self.directory / state
                samples.mkdir()
                if state == "failed":
                    (samples / "broken.csv").write_text("time,x\n2026-01-01,1\n", encoding="utf-8")
                    (samples / "zero.csv").write_bytes(b"")
                output = self.directory / f"output_{state}"
                with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
                    batch = run_batch(input_dir=samples, output_dir=output)
                self.assertEqual(batch["status"], state)
                self.assertEqual(batch["report_status"], "generated")
                self.assertEqual(batch["success_count"], 0)
                self.assertEqual(batch["total_files"], 0 if state == "empty" else 2)
                self.assertEqual(batch["failed_count"], batch["total_files"])
                self.assertEqual(batch["results"], [])
                errors = pd.read_csv(batch["error_log_path"])
                self.assertEqual(len(errors), batch["total_files"])
                self.assertTrue({"index", "source_file", "output_dir", "error_type", "message"}.issubset(errors.columns))
                self.assertTrue(Path(batch["batch_report_path"]).is_file())

    def test_50_batch_duplicate_paths_and_same_name_are_stable(self):
        """重复输入只处理一次；不同目录同名文件分目录且重排输入不改变命名。"""
        sources = []
        originals = {}
        for folder, count in [("left", 8), ("right", 13)]:
            (self.directory / folder).mkdir()
            source = self.write_csv(observation_frame(count), f"{folder}/station.csv")
            sources.append(source)
            originals[str(source.resolve())] = source.read_bytes()
        output = self.directory / "same_name"
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            first = run_batch([sources[1], sources[0], sources[0].parent / "." / sources[0].name], output)
            second = run_batch(list(reversed(sources)), output)
        self.assertEqual(first["total_files"], 2)
        self.assertEqual(first["status"], "success")
        self.assertEqual(first["report_status"], "generated")
        self.assertEqual(second["report_status"], "generated")
        initial_names = {item["source_file"]: item["output_dir"] for item in first["results"]}
        repeated_names = {item["source_file"]: item["output_dir"] for item in second["results"]}
        self.assertEqual(initial_names, repeated_names)
        self.assertEqual(len(set(initial_names.values())), 2)
        self.assertEqual([item["source_file"] for item in first["results"]],
                         [item["source_file"] for item in second["results"]])
        self.assertEqual(sorted(item["results"][0]["cleaned_count"] for item in second["results"]), [8, 13])
        for item in second["results"]:
            subdir = Path(item["output_dir"])
            self.assertEqual(subdir.parent, output.resolve())
            self.assertTrue(subdir.name.startswith("station"))
            self.assertTrue(Path(item["summary_path"]).is_file())
            self.assertEqual(Path(item["source_file"]).read_bytes(), originals[item["source_file"]])
        self.assertTrue(pd.read_csv(second["error_log_path"]).empty)

    def test_51_batch_root_reports_cannot_overwrite_input(self):
        """批次错误日志和报告遇到输入硬链接或同一路径时，写入前拒绝并保全源文件。"""
        source = self.write_csv(observation_frame(12))
        original = source.read_bytes()
        for filename in ["batch_errors.csv", "batch_report.json"]:
            with self.subTest(filename=filename):
                output = self.directory / f"protected_{filename}"
                output.mkdir()
                linked = output / filename
                try:
                    os.link(source, linked)
                except (OSError, NotImplementedError) as exc:
                    self.skipTest(f"当前文件系统无法创建硬链接：{exc}")
                with self.assertRaises(ValueError):
                    run_batch([source], output)
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(list(output.iterdir()), [linked])
        collision = self.write_csv(observation_frame(12), "batch_errors.csv")
        original = collision.read_bytes()
        with self.assertRaises(ValueError):
            run_batch([collision], self.directory)
        self.assertEqual(collision.read_bytes(), original)
        self.assertFalse((self.directory / "batch_report.json").exists())

    def test_52_batch_successful_rerun_clears_old_error_records(self):
        """修复坏文件后再次运行，错误日志保留表头并清除上一批错误。"""
        source = self.directory / "repair.csv"
        source.write_text("time,x\n2026-01-01,1\n", encoding="utf-8")
        output = self.directory / "rerun"
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            first = run_batch([source], output)
            self.assertEqual(len(pd.read_csv(first["error_log_path"])), 1)
            self.write_csv(observation_frame(12), "repair.csv")
            second = run_batch([source], output)
        self.assertEqual(second["status"], "success")
        self.assertEqual(second["report_status"], "generated")
        self.assertEqual(second["failed_count"], 0)
        self.assertEqual(second["errors"], [])
        cleared = pd.read_csv(second["error_log_path"])
        self.assertTrue(cleared.empty)
        self.assertTrue({"source_file", "error_type", "message"}.issubset(cleared.columns))
        saved = json.loads(Path(second["batch_report_path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "success")
        self.assertEqual(saved["errors"], [])

    def test_53_batch_file_io_failure_and_missing_input_do_not_stop_later_files(self):
        """单文件 IO 失败和缺失文件均被记录，后续有效文件仍执行。"""
        sources = [self.write_csv(observation_frame(12), name)
                   for name in ["10_valid.csv", "20_io_error.csv", "40_valid.csv"]]
        missing = self.directory / "30_missing.csv"

        def run_with_io_failure(input_files, output_dir, **options):
            if Path(input_files[0]).name == "20_io_error.csv":
                raise PermissionError("测试模拟：该文件结果目录无法写入")
            return run_pipeline(input_files, output_dir, **options)

        with patch("main.plot_displacements", side_effect=tiny_plot_displacements), \
                patch("main.run_pipeline", side_effect=run_with_io_failure):
            batch = run_batch([sources[2], missing, sources[1], sources[0]], self.directory / "io_failure")
        self.assertEqual((batch["total_files"], batch["success_count"], batch["failed_count"]), (4, 2, 2))
        self.assertEqual(batch["status"], "partial")
        self.assertEqual(batch["report_status"], "generated")
        self.assertEqual([Path(item["source_file"]).name for item in batch["results"]],
                         ["10_valid.csv", "40_valid.csv"])
        self.assertEqual([item["index"] for item in batch["errors"]], [2, 3])
        self.assertEqual({item["error_type"] for item in batch["errors"]}, {"PermissionError", "FileNotFoundError"})

    def test_54_batch_explicit_inputs_take_priority_and_invalid_rows_can_drop(self):
        """显式文件不混入扫描目录，drop 仅丢弃坏行而保留文件的独立结果。"""
        data = observation_frame(12)
        data.loc[4, "x"] = np.nan
        source = self.write_csv(data)
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            batch = run_batch([source], self.directory / "explicit", input_dir=self.directory / "absent_folder",
                              on_invalid="drop")
        self.assertEqual(batch["status"], "success")
        self.assertEqual(batch["report_status"], "generated")
        self.assertEqual(batch["total_files"], 1)
        record = batch["results"][0]["results"][0]
        self.assertEqual(record["invalid_count"], 1)
        self.assertEqual(record["cleaned_count"], 11)
        self.assertTrue(pd.read_csv(batch["error_log_path"]).empty)

    def test_55_cli_batch_scan_progress_and_exit_codes(self):
        """命令行目录批处理显示序号，总成功返回0；部分失败、全失败、空目录返回1。"""
        samples = self.directory / "cli_samples"
        samples.mkdir()
        good = self.write_csv(observation_frame(12), "cli_samples/10_good.CSV")
        bad = samples / "20_broken.csv"
        bad.write_text("wrong,columns\n1,2\n", encoding="utf-8")
        output = self.directory / "cli_batch"
        for state, expected_code, total in [("partial", 1, 2), ("success", 0, 1),
                                            ("failed", 1, 1), ("empty", 1, 0)]:
            with self.subTest(state=state):
                if state == "success":
                    bad.unlink()
                elif state == "failed":
                    good.unlink()
                    bad.write_text("wrong,columns\n1,2\n", encoding="utf-8")
                elif state == "empty":
                    bad.unlink()
                completed = subprocess.run(
                    [sys.executable, "-X", "utf8", str(BASE_DIR / "main.py"),
                     "--input-dir", str(samples), "--output", str(output)],
                    cwd=str(self.directory), capture_output=True, timeout=60)
                message = (completed.stdout + completed.stderr).decode("utf-8", errors="replace")
                self.assertEqual(completed.returncode, expected_code, message)
                self.assertNotIn("Traceback", message)
                for index in range(1, total + 1):
                    self.assertIn(f"[处理 {index}/{total}]", message)
                batch = json.loads((output / "batch_report.json").read_text(encoding="utf-8"))
                self.assertEqual(batch["status"], state)
                self.assertEqual(batch["report_status"], "generated")
                self.assertEqual(batch["total_files"], total)
                self.assertEqual(len(pd.read_csv(batch["error_log_path"])), batch["failed_count"])



    def test_56_batch_default_scans_project_sample_data(self):
        """默认输入来自项目 sample_data，任意文件名与大写后缀均处理且不依赖当前目录。"""
        project = self.directory / "temporary_project"
        samples = project / "sample_data"
        samples.mkdir(parents=True)
        (project / "FILTER_COMPARISON.txt").write_bytes((BASE_DIR / "FILTER_COMPARISON.txt").read_bytes())
        names = ["arbitrary_north.CSV", "ridge_point.csv", "third_station.csv"]
        for name in names:
            self.write_csv(observation_frame(12), f"temporary_project/sample_data/{name}")
        output = self.directory / "default_scan_result"
        with patch("config.PROJECT_DIR", project), patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            batch = run_batch(output_dir=output)
        self.assertEqual(Path(batch["input_dir"]), samples.resolve())
        self.assertEqual(batch["status"], "success")
        self.assertEqual(batch["report_status"], "generated")
        self.assertEqual((batch["total_files"], batch["success_count"], batch["failed_count"]), (3, 3, 0))
        self.assertEqual([Path(item["source_file"]).name for item in batch["results"]], names)
        self.assertTrue(all(Path(item["source_file"]).parent == samples.resolve() for item in batch["results"]))
        self.assertTrue(all(Path(item["output_dir"]).parent == output.resolve() for item in batch["results"]))
        self.assertTrue(all(Path(item["summary_path"]).is_file() for item in batch["results"]))
        self.assertFalse((project / "output").exists())

    def test_57_batch_cross_file_output_conflict_is_rejected_before_any_writes(self):
        """首文件的统计输出链接到后续输入时整批提前拒绝，不写日志或破坏任一源文件。"""
        alpha = self.write_csv(observation_frame(12), "alpha.csv")
        zeta = self.write_csv(observation_frame(13), "zeta.csv")
        originals = {source: source.read_bytes() for source in [alpha, zeta]}
        output = self.directory / "cross_file_conflict"
        first_output = output / "alpha"
        first_output.mkdir(parents=True)
        linked = first_output / "summary.csv"
        try:
            os.link(zeta, linked)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"当前文件系统无法创建硬链接：{exc}")
        existing_paths = sorted(str(item.relative_to(output)) for item in output.rglob("*"))
        with self.assertRaises(ValueError):
            run_batch([zeta, alpha], output)
        for source, original in originals.items():
            self.assertEqual(source.read_bytes(), original)
        self.assertEqual(linked.read_bytes(), originals[zeta])
        self.assertTrue(linked.samefile(zeta))
        self.assertEqual(sorted(str(item.relative_to(output)) for item in output.rglob("*")), existing_paths)
        self.assertEqual(list(output.iterdir()), [first_output])
        self.assertEqual(list(first_output.iterdir()), [linked])
        self.assertFalse((output / "batch_errors.csv").exists())
        self.assertFalse((output / "batch_report.json").exists())



    def test_58_word_report_has_sections_tables_and_embedded_plots(self):
        """两文件自动生成可读取的 Word 报告，数值对应 CSV，六幅图像实际嵌入。"""
        from docx import Document
        import zipfile
        sources = []
        for name, scale in [("station_alpha.csv", 1.0), ("station_beta.csv", 2.0)]:
            data = observation_frame(12)
            data["y"] = np.arange(12, dtype=float) * scale / 1000.0
            data["z"] = np.arange(12, dtype=float) * scale / 2000.0
            data["x"] -= np.arange(12, dtype=float) * scale / 4000.0
            sources.append(self.write_csv(data, name))
        output = self.directory / "word_complete"
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            batch = run_batch(sources, output, segment="all", filter_mode="kalman")
        self.assertEqual(batch["status"], "success")
        self.assertEqual(batch["report_status"], "generated", batch["report_error"])
        self.assertIsNone(batch["report_error"])
        document_path = Path(batch["report_path"])
        self.assertEqual(document_path, output.resolve() / "report" / "monitoring_report.docx")
        document = Document(document_path)
        body = document_text(document)
        for section in ["数据概况", "监测统计", "位移时序", "告警汇总", "工程分析"]:
            self.assertIn(section, body)
        rows = [[cell.text for cell in row.cells]
                for table in document.tables for row in table.rows]
        labels = {"east": "东向", "north": "北向", "settlement": "沉降"}
        for item in batch["results"]:
            name = Path(item["source_file"]).name
            self.assertIn(name, body)
            for field in ["summary_path", "selected_summary_path"]:
                summary = pd.read_csv(item[field])
                for record in summary.loc[summary["segment"] == "overall"].to_dict("records"):
                    expected = [f"{float(record[key]):.3f}" for key in
                                ["mean_mm", "std_mm", "max_abs_mm", "rate_mm_per_day"]]
                    self.assertTrue(any(name in " ".join(row) and labels[record["direction"]] in row
                                        and all(value in row for value in expected) for row in rows),
                                    f"报告缺少 {name}/{field}/{record['direction']} 对应统计值 {expected}")
        self.assertEqual(len(document.inline_shapes), 6)
        with zipfile.ZipFile(document_path) as package:
            images = [name for name in package.namelist() if name.startswith("word/media/")]
            self.assertEqual(len(images), 6)
            self.assertTrue(all(package.read(name).startswith(b"\x89PNG\r\n\x1a\n") for name in images))
        saved = json.loads(Path(batch["batch_report_path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["report_path"], str(document_path))
        self.assertEqual(saved["report_status"], "generated")

    def test_59_word_partial_report_excludes_stale_success_outputs(self):
        """重跑后坏文件虽留有旧结果，报告仅使用本批成功文件的统计与图像。"""
        from docx import Document
        current = self.write_csv(observation_frame(12), "current.csv")
        old_data = observation_frame(12)
        old_data["y"] = np.arange(12, dtype=float) * 11.313 / 1000.0
        previous = self.write_csv(old_data, "previous.csv")
        output = self.directory / "word_partial"
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            first = run_batch([current, previous], output, segment="all")
            self.assertEqual(first["report_status"], "generated", first["report_error"])
            self.assertEqual(len(Document(first["report_path"]).inline_shapes), 6)
            previous.write_text("wrong,columns\n1,2\n", encoding="utf-8")
            second = run_batch([current, previous], output, segment="all")
        self.assertEqual(second["status"], "partial")
        self.assertEqual(second["report_status"], "generated", second["report_error"])
        self.assertTrue((output / "previous" / "previous_east.png").is_file())
        self.assertTrue((output / "previous" / "summary.csv").is_file())
        document = Document(second["report_path"])
        body = document_text(document)
        self.assertIn("current.csv", body)
        self.assertIn("previous.csv", body)
        self.assertNotIn("124.443", body)
        self.assertEqual(len(document.inline_shapes), 3)
        for table in document.tables:
            for row in table.rows:
                cells = [cell.text for cell in row.cells]
                if any(label in cells for label in ["东向", "北向", "沉降"]):
                    self.assertNotIn("previous.csv", " ".join(cells))

    def test_60_word_empty_and_failed_batches_explain_absent_data(self):
        """空批次与全失败批次均生成无有效数据说明，不虚构监测统计或图像。"""
        from docx import Document
        samples = self.directory / "no_valid_data"
        samples.mkdir()
        for status in ["empty", "failed"]:
            with self.subTest(status=status):
                if status == "failed":
                    (samples / "bad.csv").write_text("wrong,columns\n1,2\n", encoding="utf-8")
                batch = run_batch(input_dir=samples, output_dir=self.directory / f"word_{status}")
                self.assertEqual(batch["status"], status)
                self.assertEqual(batch["report_status"], "generated", batch["report_error"])
                document = Document(batch["report_path"])
                body = document_text(document)
                self.assertIn("无有效监测数据", body)
                self.assertEqual(len(document.inline_shapes), 0)
                if status == "failed":
                    self.assertIn("bad.csv", body)

    def test_61_word_alarm_summary_matches_direction_counts_and_disabled_thresholds(self):
        """报告区分未启用阈值与零告警，已启用时三向次数和阈值对应实际日志。"""
        from docx import Document
        data = observation_frame(12)
        data["y"] = np.arange(12, dtype=float) / 1000.0
        data["z"] = np.arange(12, dtype=float) / 2000.0
        data["x"] -= np.arange(12, dtype=float) / 4000.0
        source = self.write_csv(data, "alarm_station.csv")
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            disabled = run_batch([source], self.directory / "word_disabled", segment="all")
            enabled = run_batch([source], self.directory / "word_enabled", segment="all",
                                east_threshold=5.5, north_threshold=2.1, vertical_threshold=100.0)
        self.assertEqual(disabled["report_status"], "generated", disabled["report_error"])
        disabled_text = document_text(Document(disabled["report_path"]))
        self.assertIn("未启用", disabled_text)
        self.assertIn("未开展超限判别", disabled_text)
        self.assertRegex(disabled_text, r"(不能|不宜|不足以).{0,12}(判定|认定|确定).{0,8}安全")
        self.assertEqual(enabled["report_status"], "generated", enabled["report_error"])
        item = enabled["results"][0]
        log = pd.read_csv(item["alarm_log_path"])
        self.assertEqual(len(log), 13)
        document = Document(enabled["report_path"])
        rows = [[cell.text for cell in row.cells]
                for table in document.tables for row in table.rows]
        for direction, label, threshold, count in [("east", "东向", 5.5, 6),
                                                   ("north", "北向", 2.1, 7),
                                                   ("vertical", "竖向", 100.0, 0)]:
            self.assertEqual(int((log["direction"] == direction).sum()), count)
            self.assertTrue(any(label in row and f"{threshold:.3f}" in row and str(count) in row
                                for row in rows), f"报告告警行缺少 {label}: 阈值 {threshold}, 次数 {count}")

    def test_62_word_missing_plot_marks_report_failed_but_preserves_results(self):
        """缺失时序图会明确记录报告失败，已完成的监测 CSV 和数据状态保持可用。"""
        source = self.write_csv(observation_frame(12), "missing_plot.csv")

        def generate_with_missing_plot(*args, **kwargs):
            paths = tiny_plot_displacements(*args, **kwargs)
            paths[1].unlink()
            return paths

        output = self.directory / "word_missing_plot"
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            previous = run_batch([source], output)
        self.assertEqual(previous["report_status"], "generated", previous["report_error"])
        previous_document = Path(previous["report_path"])
        preserved = previous_document.read_bytes()
        with patch("main.plot_displacements", side_effect=generate_with_missing_plot):
            batch = run_batch([source], output)
        self.assertEqual(previous_document.read_bytes(), preserved)
        self.assertEqual(batch["status"], "success")
        self.assertEqual((batch["success_count"], batch["failed_count"]), (1, 0))
        self.assertEqual(batch["report_status"], "failed")
        self.assertIsNone(batch["report_path"])
        self.assertTrue(batch["report_error"])
        item = batch["results"][0]
        for field in ["summary_path", "selected_summary_path", "alarm_log_path", "processing_report_path"]:
            self.assertTrue(Path(item[field]).is_file())
        self.assertEqual(len(pd.read_csv(item["results"][0]["displacements_path"])), 12)
        saved = json.loads(Path(batch["batch_report_path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["report_status"], "failed")
        self.assertEqual(saved["report_error"], batch["report_error"])
        self.assertTrue(pd.read_csv(batch["error_log_path"]).empty)

    def test_63_word_generation_failure_returns_cli_error_and_keeps_data(self):
        """文档写入或依赖错误时命令行返回1，并在批次清单记录原因且保留分析结果。"""
        source = self.write_csv(observation_frame(12), "document_failure.csv")
        for error in [PermissionError("测试：报告目标被占用"), ImportError("测试：python-docx 不可用")]:
            with self.subTest(error=type(error).__name__):
                output = self.directory / f"word_failure_{type(error).__name__}"
                console = io.StringIO()
                with patch("main.plot_displacements", side_effect=tiny_plot_displacements), \
                        patch("main.generate_monitoring_report", side_effect=error), \
                        contextlib.redirect_stdout(console), contextlib.redirect_stderr(console):
                    code = cli_main([str(source), "--output", str(output)])
                self.assertEqual(code, 1)
                batch = json.loads((output / "batch_report.json").read_text(encoding="utf-8"))
                self.assertEqual(batch["status"], "success")
                self.assertEqual(batch["report_status"], "failed")
                self.assertIsNone(batch["report_path"])
                self.assertIn(type(error).__name__, batch["report_error"])
                self.assertIn(str(error), batch["report_error"])
                self.assertIn(str(error), console.getvalue())
                self.assertEqual(len(batch["results"]), 1)
                self.assertTrue(Path(batch["results"][0]["summary_path"]).is_file())
                self.assertTrue(Path(batch["results"][0]["results"][0]["displacements_path"]).is_file())

    def test_64_word_report_directory_is_reserved_for_report_named_input(self):
        """名为 report.csv 的输入采用稳定独立目录，不占用汇总报告目录。"""
        from docx import Document
        source = self.write_csv(observation_frame(12), "report.csv")
        original = source.read_bytes()
        output = self.directory / "reserved_report"
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            first = run_batch([source], output)
            second = run_batch([source], output)
        for batch in [first, second]:
            self.assertEqual(batch["report_status"], "generated", batch["report_error"])
            destination = Path(batch["results"][0]["output_dir"])
            self.assertEqual(destination.parent, output.resolve())
            self.assertTrue(destination.name.startswith("report__"))
            self.assertNotEqual(destination, output / "report")
            self.assertTrue((destination / "summary.csv").is_file())
            self.assertEqual(Path(batch["report_path"]), output.resolve() / "report" / "monitoring_report.docx")
            self.assertEqual(len(Document(batch["report_path"]).inline_shapes), 3)
        self.assertEqual(first["results"][0]["output_dir"], second["results"][0]["output_dir"])
        self.assertEqual(source.read_bytes(), original)

    def test_65_word_report_output_cannot_overwrite_inputs_or_analysis_files(self):
        """DOCX 输出硬链接到后续输入或已有分析结果时提前拒绝，保全源数据。"""
        from report_generator import generate_monitoring_report
        alpha = self.write_csv(observation_frame(12), "alpha.csv")
        zeta = self.write_csv(observation_frame(13), "zeta.csv")
        original = zeta.read_bytes()
        output = self.directory / "word_protected_batch"
        directory = output / "report"
        directory.mkdir(parents=True)
        linked = directory / "monitoring_report.docx"
        try:
            os.link(zeta, linked)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"当前文件系统无法创建硬链接：{exc}")
        before = sorted(str(path.relative_to(output)) for path in output.rglob("*"))
        with self.assertRaises(ValueError):
            run_batch([alpha, zeta], output)
        self.assertEqual(zeta.read_bytes(), original)
        self.assertTrue(linked.samefile(zeta))
        self.assertEqual(sorted(str(path.relative_to(output)) for path in output.rglob("*")), before)
        self.assertFalse((output / "batch_report.json").exists())
        bad = self.directory / "broken.csv"
        bad.write_text("wrong,columns\n1,2\n", encoding="utf-8")
        with patch("main.plot_displacements", side_effect=tiny_plot_displacements):
            batch = run_batch([alpha, bad], self.directory / "word_api_protection")
        self.assertEqual(batch["report_status"], "generated", batch["report_error"])
        for index, protected in enumerate([alpha, bad, Path(batch["results"][0]["summary_path"])]):
            with self.subTest(protected=protected.name):
                custom = self.directory / f"api_report_{index}"
                custom.mkdir()
                target = custom / "monitoring_report.docx"
                os.link(protected, target)
                preserved = protected.read_bytes()
                with self.assertRaises(ValueError):
                    generate_monitoring_report(batch, output_dir=custom)
                self.assertEqual(protected.read_bytes(), preserved)
                self.assertTrue(target.samefile(protected))
                self.assertEqual(list(custom.iterdir()), [target])


class ChineseTestResult(unittest.TextTestResult):
    """在标准 unittest 失败追踪之外，输出醒目的 PASS / FAIL。"""

    def getDescription(self, test):
        return f"{test._testMethodName}: {test.shortDescription() or ''}"

    def addSuccess(self, test):
        super().addSuccess(test)
        self.stream.writeln(f"PASS  {self.getDescription(test)}")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.stream.writeln(f"FAIL  {self.getDescription(test)}")

    def addError(self, test, err):
        super().addError(test, err)
        self.stream.writeln(f"ERROR {self.getDescription(test)}")


if __name__ == "__main__":
    # Windows 重定向输出也使用 UTF-8，方便中文日志查看。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    import importlib
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(GNSSTests)
    # 优化回归与极端数据稳定性统一纳入 test.cmd / test_case.py。
    for module in ('test_filter_optimized', 'test_processing_optimized',
                   'test_extreme_data', 'test_output_optimized', 'test_config',
                   'test_boundary_fixes', 'test_batch_summary', 'test_logging_utils', 'test_batch_features'):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(importlib.import_module(module)))
    runner = unittest.TextTestRunner(stream=sys.stdout, verbosity=0, resultclass=ChineseTestResult)
    result = runner.run(suite)
    failed = len(result.failures) + len(result.errors)
    skipped = len(result.skipped)
    print(f"\n测试汇总：共 {result.testsRun} 项，通过 {result.testsRun - failed - skipped} 项，失败/错误 {failed} 项，跳过 {skipped} 项。")
    print("全部测试通过。" if result.wasSuccessful() else "测试未全部通过，请根据上方信息修复。")
    sys.exit(0 if result.wasSuccessful() else 1)
