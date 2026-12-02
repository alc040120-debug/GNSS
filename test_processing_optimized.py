"""清洗和统计优化回归：冻结基线对照，以及真实时间/CSV 边界。"""
from pathlib import Path
import importlib.util
import tempfile
import unittest
import warnings

import numpy as np
import pandas as pd

import data_clean
from stats_calc import calculate_statistics

BASE_DIR = Path(__file__).resolve().parent


def frozen_module(name):
    spec = importlib.util.spec_from_file_location(
        "frozen_processing_" + name,
        BASE_DIR / "performance" / "baseline_20261125" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OLD_CLEAN = frozen_module("data_clean")
OLD_STATS = frozen_module("stats_calc")


def displacement_data(count=600):
    rng = np.random.default_rng(20261125)
    increments = rng.integers(1, 300_000_000_000, size=count, dtype=np.int64)
    times = pd.to_datetime(pd.Timestamp("2026-01-01 23:10").value + increments.cumsum())
    values = rng.normal(0, 15, size=(count, 3))
    return pd.DataFrame({"time": times, "east_mm": values[:, 0],
                         "north_mm": values[:, 1], "settlement_mm": values[:, 2]})


class OptimizedProcessingTests(unittest.TestCase):
    def assert_stats_equal(self, actual, expected):
        # 归约顺序允许机器精度舍入差；日期、分组、排序及 NaN 位置须一致。
        pd.testing.assert_frame_equal(actual, expected, check_exact=False,
                                      rtol=1e-12, atol=1e-12)

    def test_01_statistics_match_frozen_on_irregular_times(self):
        data = displacement_data()
        before = data.copy(deep=True)
        for segment in ("all", "1D", "6h", "37min", "13s"):
            with self.subTest(segment=segment):
                self.assert_stats_equal(calculate_statistics(data, segment),
                                        OLD_STATS.calculate_statistics(data, segment))
        pd.testing.assert_frame_equal(data, before)

    def test_02_numeric_strings_and_nondefault_index(self):
        data = displacement_data(40)
        data.index = np.arange(40) * 7 + 13
        for name in ("east_mm", "north_mm", "settlement_mm"):
            data[name] = data[name].astype(str)
        self.assert_stats_equal(calculate_statistics(data, "6h"),
                                OLD_STATS.calculate_statistics(data, "6h"))

    def test_03_nanosecond_left_closed_windows(self):
        data = displacement_data(4)
        data["time"] = pd.to_datetime([
            "2026-01-01 23:59:59.999999998", "2026-01-01 23:59:59.999999999",
            "2026-01-02 00:00:00.000000000", "2026-01-02 00:00:00.000000001"])
        for segment in ("1ns", "2ns", "1D"):
            with self.subTest(segment=segment):
                self.assert_stats_equal(calculate_statistics(data, segment),
                                        OLD_STATS.calculate_statistics(data, segment))
        daily = calculate_statistics(data, "1D")
        self.assertEqual(daily.loc[daily["segment"] == "1D", "count"].tolist(), [2] * 6)
        single = calculate_statistics(data, "1ns")
        self.assertTrue(single.loc[single["segment"] == "1ns", "std_mm"].isna().all())
        self.assertTrue(single.loc[single["segment"] == "1ns", "rate_mm_per_day"].isna().all())

    def test_04_sparse_centuries_and_int64_subtraction(self):
        data = displacement_data(3)
        data["time"] = pd.to_datetime(["1700-01-02", "2000-01-02", "2200-01-02"]).as_unit("ns")
        days = np.array([(stamp - pd.Timestamp("1700-01-02")).days
                         for stamp in data["time"].dt.as_unit("us")], dtype=float)
        data["east_mm"], data["north_mm"], data["settlement_mm"] = days * 2, days * -3, days * 0.5
        # 纳秒差值跨越 int64 正上限；不得溢出，也不得生成跨 500 年的空窗。
        result = calculate_statistics(data, "1ns")
        self.assertEqual(len(result), 12)
        self.assertEqual(result.loc[result["segment"] == "1ns", "count"].tolist(), [1] * 9)
        overall = result[result["segment"] == "overall"]
        np.testing.assert_allclose(overall["rate_mm_per_day"], [2, -3, 0.5], rtol=1e-14)
        np.testing.assert_allclose(overall["endpoint_rate_mm_per_day"], [2, -3, 0.5], rtol=1e-14)
        self.assertGreater(overall["duration_days"].iloc[0], 180000)

    def test_05_public_validation_is_preserved(self):
        good = displacement_data(3)
        invalid = [good.iloc[::-1], good.assign(time=[good.time[0]] * 3),
                   good.assign(east_mm=[0, np.inf, 1]), good.assign(time=[pd.NaT] * 3),
                   good.assign(time=good.time.dt.tz_localize("UTC")), good.drop(columns="north_mm")]
        for frame in invalid:
            with self.subTest(frame=str(frame.dtypes)):
                with self.assertRaises(ValueError):
                    calculate_statistics(frame)
        for segment in ("0h", "-1D", "1ME", "", 12):
            with self.subTest(segment=segment), self.assertRaises(ValueError):
                calculate_statistics(good, segment)

    def test_06_read_csv_reasons_and_source_rows_match_frozen(self):
        content = ("time,x,y,z,satellites,pdop,remark\n"
                   "2026-01-01T00:00:00,6378137,0,0,16,1.2,正常\n"
                   "2026-01-01T01:00:00,,,inf,-1.5,0,多重错误\n"
                   "2026-01-01T02:00:00Z,6378137,0,0,16,1.2,时区\n"
                   "2026-01-01T03:00:00,6378137,0,0,16,1.2,重复一\n"
                   "2026-01-01T03:00:00,6378137,0,0,16,1.2,重复二\n"
                   "\n"
                   "2026-01-01T04:00:00,6378137,0,0,16,1.2,正常\n")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rejects.csv"
            path.write_text(content, encoding="utf-8-sig")
            actual = data_clean.read_gnss_csv(path, on_invalid="drop")
            expected = OLD_CLEAN.read_gnss_csv(path, on_invalid="drop")
            for left, right in zip(actual, expected):
                pd.testing.assert_frame_equal(left, right)
            self.assertEqual(actual[0]["source_row"].tolist(), [2, 8])
            self.assertEqual(actual[1]["source_row"].tolist(), [3, 4, 5, 6, 7])
            for module in (data_clean, OLD_CLEAN):
                with self.assertRaises(ValueError) as caught:
                    module.read_gnss_csv(path)
                if module is data_clean:
                    error = str(caught.exception)
                else:
                    self.assertEqual(error, str(caught.exception))

    def test_07_strict_csv_shape_and_duplicate_headers(self):
        for content in (
                "time,x,y,z,satellites,pdop\n2026-01-01,6378137,0,0,16,1,EXTRA\n",
                "time,x,y,z,satellites,pdop\n2026-01-01,6378137,0,0,16\n",
                "time,x,X坐标,y,z,satellites,pdop\n2026-01-01,1,1,1,1,16,1\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "broken.csv"
                path.write_text(content, encoding="utf-8")
                with self.assertRaises(data_clean.DataValidationError):
                    data_clean.read_gnss_csv(path, on_invalid="drop")

    def test_08_quality_defaults_and_combined_reasons_match_frozen(self):
        data = pd.DataFrame({"satellites": [16, 5, 3, 18], "pdop": [1, 4, 8, 1],
                             "x": [1, 2, 3, 4]}, index=[3, 5, 8, 9])
        before = data.copy(deep=True)
        for options in ({}, {"min_satellites": 6}, {"max_pdop": 3},
                        {"min_satellites": 6, "max_pdop": 3}):
            with self.subTest(options=options):
                for left, right in zip(data_clean.filter_quality(data, **options),
                                       OLD_CLEAN.filter_quality(data, **options)):
                    pd.testing.assert_frame_equal(left, right)
        valid, _ = data_clean.filter_quality(data)
        valid.loc[0, "x"] = -100
        pd.testing.assert_frame_equal(data, before)

    def test_09_sigma_multiple_passes_match_frozen(self):
        rng = np.random.default_rng(7452)
        values = rng.normal(scale=0.002, size=(600, 3)) + [6378137, 0, 0]
        values[30:50] += [0, 20, 3]
        values[80:120] += [0.1, 0.02, 0.1]
        data = pd.DataFrame(values, columns=["x", "y", "z"])
        data["source_row"] = np.arange(len(data)) + 2
        before = data.copy(deep=True)
        for iterations in (1, 2, 5):
            with self.subTest(iterations=iterations):
                for left, right in zip(data_clean.sigma_clip(data, max_iterations=iterations),
                                       OLD_CLEAN.sigma_clip(data, max_iterations=iterations)):
                    pd.testing.assert_frame_equal(left, right, check_exact=True)
        pd.testing.assert_frame_equal(data, before)

    def test_10_tiny_constant_sample_sigma_semantics(self):
        for count in (1, 2, 3, 10, 11):
            data = pd.DataFrame({"x": [6378137.0] * count, "y": [0.0] * count,
                                 "z": [0.0] * count})
            with self.subTest(count=count), warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                for left, right in zip(data_clean.sigma_clip(data), OLD_CLEAN.sigma_clip(data)):
                    pd.testing.assert_frame_equal(left, right, check_exact=True)

    def test_11_read_unsorted_valid_and_single_invalid_match_frozen(self):
        for rows in (
                ["2026-01-02,6378137,0,0,16,1.2", "2026-01-01,6378137,0,0,16,1.2"],
                ["2026-01-01,6378137,0,0,16,1.2", "bad,6378137,0,0,16,1.2"],
                ["2026-01-01,6378137,0,0,16,1.2"]):
            with self.subTest(rows=rows), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "sort.csv"
                path.write_text("time,x,y,z,satellites,pdop\n" + "\n".join(rows) + "\n",
                                encoding="utf-8")
                for left, right in zip(data_clean.read_gnss_csv(path, on_invalid="drop"),
                                       OLD_CLEAN.read_gnss_csv(path, on_invalid="drop")):
                    pd.testing.assert_frame_equal(left, right)

    def test_12_overall_time_units_and_unsupported_segment_range(self):
        for unit in ("s", "ms", "us", "ns"):
            data = displacement_data(30)
            data["time"] = data["time"].dt.as_unit(unit)
            with self.subTest(unit=unit):
                self.assert_stats_equal(calculate_statistics(data, "all"),
                                        OLD_STATS.calculate_statistics(data, "all"))
        data = displacement_data(2)
        data["time"] = pd.to_datetime(["1600-01-01", "2400-01-01"])
        result = calculate_statistics(data, "all")
        self.assertTrue(np.isfinite(result["duration_days"]).all())
        self.assertGreater(result["duration_days"].iloc[0], 290000)
        # 固定窗口仍使用纳秒时间边界，范围外给出明确错误，不能静默回绕。
        with self.assertRaisesRegex(ValueError, "分段时间窗超出支持范围"):
            calculate_statistics(data, "1D")


if __name__ == "__main__":
    unittest.main(verbosity=2)
