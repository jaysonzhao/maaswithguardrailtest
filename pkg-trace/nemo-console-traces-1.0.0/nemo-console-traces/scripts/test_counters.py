import counters as c
import io
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout


class Counters(unittest.TestCase):
    def test_no_labels(self):
        result = c.counters('otelcol_receiver_accepted_spans_total{receiver="otlp",name="private"} 5\n'
                            'otelcol_receiver_accepted_spans{receiver="foo"} 3.0\n'
                            'otelcol_exporter_sent_spans_total 7\nother_counter 88')
        self.assertEqual(result, {"receiver_accepted_spans": 8, "exporter_sent_spans": 7})

    def watch(self, a, b):
        with patch.object(c, "read", side_effect=[a, b]), patch.object(c.time, "sleep"), \
                patch.object(c.time, "monotonic", side_effect=[1, 1, 1, 15]), redirect_stdout(io.StringIO()):
            return c.main(["--watch", "10"])

    def test_increase(self):
        self.assertEqual(self.watch({}, {"receiver_accepted_spans": 5, "exporter_sent_spans": 5}), 0)

    def test_failures(self):
        self.assertEqual(self.watch({}, {"receiver_accepted_spans": 5, "exporter_send_failed_spans": 5}), 2)
        self.assertEqual(self.watch({"receiver_accepted_spans": 5}, {"receiver_accepted_spans": 2}), 2)
        self.assertEqual(self.watch({}, {}), 2)
