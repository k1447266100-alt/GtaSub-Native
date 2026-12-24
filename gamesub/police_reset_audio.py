"""wasted / busted 过场音效匹配。

警情档案原本只靠「警察喊了什么」来收尾：倒地台词、全队撤离。可玩家摔死、淹死、
或者在没人吭声的时候被按住，能听到的只有游戏自带的 wasted/busted 音效。
这里拿 reset-audio.sqlite 里那两段短模板做归一化互相关，命中即视为事件结束。

模板本身是 float32、22050/2400Hz 两种都可能出现，统一插值到采集采样率上比对。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np

BUFFER_SECONDS = 3.0       # 滚动缓冲，必须盖住一段模板加判定位移
SEARCH_SECONDS = 0.65      # 只认「刚刚响过」的尾段，避免拿去对几分钟前的声音
MIN_TEMPLATE_SECONDS = 0.3
HIT_SCORE = 0.65           # 命中即清卡（电台音乐压着时实测 0.47~0.67）
CONFIRM_SCORE = 0.45       # 只记日志，用来回看阈值是否合适
CONFIRM_SPAN_SECONDS = 0.9  # 两次连续看门狗的间隔上限
VOTES = 2                  # 连续看到几次才算数
REFRACTORY_SECONDS = 6.0


class ResetAudioDetector:
    """把采集到的单声道 PCM 喂进来，命中 wasted/busted 时回一个 (事件, 分数)。"""

    def __init__(self, path, rate):
        self.rate = max(1, int(rate))
        # 采集常在 48k，比对只需要一万出头：整数倍抽取后模板也跟着落到同一采样率上，
        # 这样每次看门狗的 FFT 只有 3ms 量级，不会在识别线程上堆负担。
        self.step_in = max(1, int(round(self.rate / 11025))) if self.rate > 15000 else 1
        self.analysis_rate = max(1, self.rate // self.step_in)
        self.templates: dict[str, np.ndarray] = {}
        self.buffer = np.zeros(0, dtype=np.float32)
        self.capacity = int(self.analysis_rate * BUFFER_SECONDS)
        self.last_hit: dict[str, float] = {}
        self.votes: dict[str, tuple[float, int]] = {}
        self.clock = 0.
        self._pending = 0
        self._step = max(1, int(self.analysis_rate * 0.2))
        for event, source_rate, blob in _rows(path):
            template = _prepare(blob, int(source_rate or 0), self.analysis_rate)
            if template is not None:
                self.templates[event or 'unknown'] = template

    @property
    def enabled(self):
        return bool(self.templates)

    def feed(self, mono):
        """喂一段单声道 PCM（采集采样率）。没到判定位移就返回 None。

        返回 (事件, 分数, 是否确认)：确认才代表可以清卡，其余只是候选日志。
        """
        if not self.templates:
            return None
        y = np.asarray(mono, dtype=np.float32).reshape(-1)
        if y.size == 0:
            return None
        if self.step_in > 1:
            usable = y.size - y.size % self.step_in
            if usable <= 0:
                return None
            y = y[:usable].reshape(-1, self.step_in).mean(axis=1, dtype=np.float32)
        self.clock += y.size / self.analysis_rate
        if y.size >= self.capacity:
            self.buffer = y[-self.capacity:].copy()
        else:
            self.buffer = np.concatenate((self.buffer, y))[-self.capacity:]
        self._pending += y.size
        if self._pending < self._step:
            return None
        self._pending = 0
        return self._match()

    def _match(self):
        probe = self.buffer
        window = min(probe.size, int(self.analysis_rate * SEARCH_SECONDS))
        best = None
        for event, template in self.templates.items():
            score = _score(probe, template, window)
            if score is None:
                continue
            if best is None or score > best[1]:
                best = (event, score)
        if best is None:
            return None
        event, score = best
        if score < CONFIRM_SCORE:
            return None
        if score < HIT_SCORE:
            return event, float(score), False
        if self.clock - self.last_hit.get(event, -1e9) < REFRACTORY_SECONDS:
            return None
        last = self.votes.get(event)
        count = last[1] + 1 if last and self.clock - last[0] <= CONFIRM_SPAN_SECONDS else 1
        self.votes[event] = (self.clock, count)
        if count < VOTES:
            return event, float(score), False
        self.last_hit[event] = self.clock
        self.votes.pop(event, None)
        return event, float(score), True


def _rows(path):
    target = Path(path).resolve()
    if not target.is_file():
        return []
    try:
        con = sqlite3.connect(f'{target.as_uri()}?mode=ro', uri=True)
        try:
            return con.execute('SELECT event, rate, pcm FROM police_reset_template').fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []


def _prepare(blob, source_rate, rate):
    if not blob:
        return None
    try:
        x = np.frombuffer(blob, dtype='<f4').astype(np.float32)
    except ValueError:
        return None
    if x.size < source_rate * MIN_TEMPLATE_SECONDS:
        return None
    if source_rate and source_rate != rate:
        total = max(2, int(round(x.size * rate / source_rate)))
        x = np.interp(np.linspace(0., x.size - 1., total, dtype=np.float64),
                      np.arange(x.size, dtype=np.float64), x).astype(np.float32)
    x = x - float(x.mean())
    norm = float(np.sqrt(np.dot(x, x)))
    if not np.isfinite(norm) or norm <= 1e-6:
        return None
    return (x / norm).astype(np.float32)


def _score(probe, template, window):
    """归一化互相关。只在最后 window 个位移上取峰值。"""
    size = template.size
    if probe.size < size + 1:
        return None
    tail = probe[-(window + size):] if probe.size > window + size else probe
    span = tail.size - size + 1
    if span <= 0:
        return None
    total = 1 << int(np.ceil(np.log2(tail.size + size)))
    spectrum = np.fft.rfft(tail, total) * np.fft.rfft(template[::-1], total)
    corr = np.fft.irfft(spectrum, total)[size - 1:size - 1 + span]
    energy = np.concatenate(([0.], np.cumsum(tail.astype(np.float64) ** 2)))
    local = energy[size:size + span] - energy[:span]
    norm = np.sqrt(np.maximum(local, 1e-12))
    scores = corr / norm
    keep = min(span, max(1, int(window)))
    peak = float(np.max(scores[span - keep:]))
    return peak if np.isfinite(peak) else None
