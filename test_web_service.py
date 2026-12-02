import unittest

from web_service import WebInputError, run_web_batch, validate_uploads


def sample_csv(rows=12):
    lines = ["时间,X坐标,Y坐标,Z坐标,卫星数,PDOP值"]
    for index in range(rows):
        lines.append(
            f"2026-01-01 {index:02d}:00:00,6378137.0,{index * 0.0001:.7f},"
            f"{index * -0.00005:.7f},18,1.2"
        )
    return ("\n".join(lines) + "\n").encode("utf-8-sig")


class WebServiceTests(unittest.TestCase):
    def test_rejects_non_csv_and_path_traversal_is_reduced_to_basename(self):
        with self.assertRaises(WebInputError):
            validate_uploads([("data.txt", b"not csv")])
        validated = validate_uploads([("../../station.csv", sample_csv())])
        self.assertEqual(validated[0][0], "station.csv")

    def test_run_packages_summary_report_and_plots(self):
        result = run_web_batch(
            [("station.csv", sample_csv())],
            {
                "on_invalid": "raise",
                "filter_mode": "moving_average",
                "east_threshold": 100.0,
                "north_threshold": 100.0,
                "vertical_threshold": 100.0,
            },
        )
        self.assertEqual(result["report"]["success_count"], 1)
        self.assertTrue(result["summary"])
        self.assertTrue(result["document"])
        self.assertEqual(len(result["plots"]), 3)
        self.assertTrue(result["archive"].startswith(b"PK"))


if __name__ == "__main__":
    unittest.main()
