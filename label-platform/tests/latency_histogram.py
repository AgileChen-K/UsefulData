"""Aggregate millisecond timings without retaining per-request samples."""
from collections import Counter
import math


class Timings:
    def __init__(self):
        self.bins = Counter()
        self.over250 = self.over500 = 0

    def add(self, ms):
        self.bins[round(ms * 10)] += 1
        self.over250 += ms > 250
        self.over500 += ms > 500

    def stats(self):
        n = sum(self.bins.values())
        if not n:
            return []
        targets = [math.ceil(n*q) for q in (.5,.95,.99,.999,1)]
        values = []
        seen = 0
        for key, count in sorted(self.bins.items()):
            seen += count
            while len(values) < len(targets) and seen >= targets[len(values)]:
                values.append(key/10)
        return [n, *values, self.over250, self.over500]
