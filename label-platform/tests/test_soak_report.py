"""Small synthetic logs exercise the performance gates without running a soak."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from summarize_soak import summarize
from latency_histogram import Timings


class SoakReportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "soak.log"
        self.frames = {name: [50]*12 for name in ("samples","cleanData","operations","overview")}
        self.frames["paging"] = "ok"
        self.log.write_text(
            "seed 1000000 users 32 seconds 60\n"
            "window 60 [100, 1, 2, 75, 120, 120, 0, 0] rss MiB 55.0 errors {}\n"
            "samples [100, 1, 2, 75, 120, 120, 0, 0]\n"
            "all [100, 1, 2, 75, 120, 120, 0, 0] getconn [] errors {}\n"
            "verified\n"
        )

    def test_histogram_keeps_unrounded_thresholds(self):
        data = Timings()
        for sample in [1]*95 + [2,3,250.01,500.01,600]:
            data.add(sample)
        self.assertEqual(data.stats(), [100,1,1,500,600,600,3,2])

    def test_incomplete_stages_rejected(self):
        self.log.write_text(self.log.read_text()+"stage 64 [100, 1, 2, 75, 120, 120, 0, 0]\n")
        with self.assertRaises(ValueError):
            summarize(self.log)

    def test_api_only(self):
        with redirect_stdout(StringIO()):
            summarize(self.log, 75, 75)
            with self.assertRaises(SystemExit):
                summarize(self.log, window_limit=74)
            with self.assertRaises(SystemExit):
                summarize(self.log, p99_limit=74)
            with self.assertRaises(ValueError):
                summarize(self.log, browser_limit=100)

    def test_partial_browser_log_and_threshold(self):
        self.log.write_text(self.log.read_text()+f"Firefox ms {self.frames}\n")
        with redirect_stdout(StringIO()):
            with self.assertRaises(ValueError):
                summarize(self.log)
            self.log.write_text(self.log.read_text()+"browser checks 1\n")
            summarize(self.log, browser_limit=50)
            with self.assertRaises(SystemExit):
                summarize(self.log, browser_limit=49)
