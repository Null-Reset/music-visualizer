"""系统音频环回抓取与频谱分析。

使用 soundcard 的 recorder 流式连续读取（非阻塞），
每帧读取小块数据并做 FFT，得到频率→幅度的频谱帧供渲染层消费。
整个分析在后台线程运行，不阻塞 GUI 线程。

关键点：
- 必须用 mic.recorder(...) 流式读取才能达到 30fps+；一次性 record(numframes)
  会阻塞一个完整缓冲周期（约 94ms），只能到 ~10fps。
- soundcard 的 default_speaker().microphone() 可能绑定到抓不到数据的设备，
  必须遍历 all_microphones(include_loopback=True) 选择名字匹配默认输出
  设备的 loopback。
- 静音时自动降低分析频率，避免空转浪费 CPU。
"""
from __future__ import annotations

import math
import threading
import time
import warnings
from dataclasses import dataclass
from typing import Optional

import numpy as np

# soundcard 在静音/设备切换时频繁发出该警告（非致命），屏蔽避免刷屏
warnings.filterwarnings("ignore", category=Warning, module="soundcard")

try:
    import soundcard as sc
except Exception:  # pragma: no cover - 导入失败时给出明确提示
    sc = None


@dataclass
class SpectrumFrame:
    """一帧频谱数据。levels 为归一化后的频段幅度 (0.0~1.0)。"""
    levels: np.ndarray  # 形状 (num_bands,), float32
    overall: float      # 总能量 0.0~1.0，用于整体律动
    peak_band: int      # 当前主导频段索引
    timestamp: float    # 抓取时刻


class SpectrumAnalyzer:
    """后台线程持续抓取系统音频并做频谱分析。"""

    FREQ_MIN = 20.0
    FREQ_MAX = 20000.0
    NUM_BANDS = 48

    def __init__(
        self,
        sample_rate: int = 48000,
        fft_size: int = 1024,
        num_bands: int = NUM_BANDS,
        sensitivity: float = 1.0,
        update_hz: float = 30.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.fft_size = fft_size
        self.num_bands = num_bands
        self.sensitivity = sensitivity
        self.update_interval = 1.0 / max(update_hz, 1.0)

        self._bands = self._build_band_edges(num_bands)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._latest: Optional[SpectrumFrame] = None
        self._lock = threading.Lock()
        self._device_name: str = ""
        self._devices: list = []  # 候选环回设备（start 时同步预解析）
        self._current_idx = 0  # 当前设备索引
        self._pending_switch: Optional[int] = None  # 巡检结果（异步回传）
        self._scan_thread: Optional[threading.Thread] = None
        self._last_scan = 0.0
        self._last_active = time.time()
        self._error: Optional[str] = None

    # ------------------------------------------------------------------
    # 频段划分
    # ------------------------------------------------------------------
    @classmethod
    def _build_band_edges(cls, num_bands: int) -> np.ndarray:
        """对数划分频段，返回 (num_bands, 2) 的 [f_low, f_high] Hz 数组。"""
        edges = np.logspace(
            math.log10(cls.FREQ_MIN), math.log10(cls.FREQ_MAX), num_bands + 1
        )
        return np.stack([edges[:-1], edges[1:]], axis=1)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        """启动后台分析线程（幂等）。"""
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        # 同步预解析设备列表与初始选择（避免启动瞬间 device_name 为空）
        try:
            if sc is not None:
                self._devices = [
                    m for m in sc.all_microphones(include_loopback=True)
                    if getattr(m, "isloopback", False)
                ] or list(sc.all_microphones())
                default_name = ""
                try:
                    default_name = sc.default_speaker().name
                except Exception:
                    pass
                self._device_name = self._devices[0].name if self._devices else ""
                self._current_idx = 0
                for i, m in enumerate(self._devices):
                    if default_name in m.name:
                        self._device_name = m.name
                        self._current_idx = i
                        break
        except Exception:
            pass
        self._thread = threading.Thread(
            target=self._run, name="AudioSpectrumThread", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """停止后台线程并阻塞等待退出。"""
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def set_sensitivity(self, value: float) -> None:
        self.sensitivity = max(0.1, min(5.0, value))

    # ------------------------------------------------------------------
    # 数据访问
    # ------------------------------------------------------------------
    def latest(self) -> Optional[SpectrumFrame]:
        """获取最新频谱帧（线程安全），无数据返回 None。"""
        with self._lock:
            return self._latest

    @property
    def error(self) -> Optional[str]:
        return self._error

    @property
    def device_name(self) -> str:
        return self._device_name

    # ------------------------------------------------------------------
    # 后台主循环
    # ------------------------------------------------------------------
    def _run(self) -> None:
        if sc is None:
            self._error = "soundcard 库导入失败，无法抓取系统音频"
            return

        window = np.hanning(self.fft_size).astype(np.float32)
        freq_axis = np.fft.rfftfreq(self.fft_size, 1.0 / self.sample_rate)
        band_idx = self._map_freqs_to_bands(freq_axis)
        band_weights = self._compute_band_weights(band_idx)

        # 候选设备：所有环回设备（音乐可能输出到非默认设备，如
        # 酷狗走 ASUS 虚拟设备/降噪设备——固定绑定默认扬声器会抓不到）。
        # 优先用 start() 同步预解析的结果。
        mics = self._devices
        if not mics:
            try:
                mics = [
                    m for m in sc.all_microphones(include_loopback=True)
                    if getattr(m, "isloopback", False)
                ] or list(sc.all_microphones())
            except Exception as e:
                self._error = f"音频设备枚举失败: {e}"
                return
        if not mics:
            self._error = "未找到可用的音频环回设备"
            return

        cur = self._current_idx
        self._device_name = mics[cur].name

        silent_frames = 0

        while not self._stop.is_set():
            # 应用异步巡检的切换结果（扫描线程在后台完成，不冻结主循环）
            pending = self._pending_switch
            if pending is not None and pending != cur:
                cur = pending
                self._current_idx = cur
                self._device_name = mics[cur].name
            self._pending_switch = None

            mic = mics[cur]
            try:
                with mic.recorder(
                    samplerate=self.sample_rate, channels=1
                ) as rec:
                    # 丢弃初始化缓冲（前几块可能不完整）
                    for _ in range(2):
                        rec.record(numframes=self.fft_size)
                    while not self._stop.is_set():
                        data = rec.record(numframes=self.fft_size)
                        mono = np.asarray(data, dtype=np.float32).flatten()
                        if mono.size < self.fft_size:
                            continue
                        frame = self._process(
                            mono, window, freq_axis, band_idx, band_weights
                        )
                        with self._lock:
                            self._latest = frame

                        # record 按数据到达率自然节流（~47fps）；静音降频省 CPU
                        if frame.overall > 0.01:
                            silent_frames = 0
                            self._last_active = time.time()
                            time.sleep(0.002)
                        else:
                            silent_frames += 1
                            time.sleep(0.08)
                        # 连续 ~5 秒无信号且距上次扫描 >30s：后台巡检。
                        # 异步执行不冻结分析循环——同步扫描会让波面
                        # 冻结 0.5s（"动画被打断刷新一下"的来源）。
                        if (
                            silent_frames > 60
                            and time.time() - self._last_scan > 30
                        ):
                            self._last_scan = time.time()
                            self._scan_async()
            except Exception:
                time.sleep(0.3)

            if self._stop.is_set():
                break

    def _scan_async(self) -> None:
        """后台线程执行设备巡检，结果经 _pending_switch 异步回传。

        扫描期间主分析循环持续产出帧，渲染不冻结。
        """
        if self._scan_thread and self._scan_thread.is_alive():
            return

        def worker():
            try:
                self._pending_switch = self._scan_devices(
                    self._devices, self._current_idx
                )
            except Exception:
                self._pending_switch = None

        self._scan_thread = threading.Thread(
            target=worker, name="DeviceScanThread", daemon=True
        )
        self._scan_thread.start()

    def _scan_devices(self, mics, exclude_idx: int) -> Optional[int]:
        """逐个环回设备短采样，返回 rms 最大的设备索引（无明显信号则 None）。

        用于自动跟随实际发声设备（如酷狗输出到非默认设备）。
        """
        best_idx: Optional[int] = None
        best_rms = 0.0
        n = self.fft_size
        for i, m in enumerate(mics):
            if i == exclude_idx:
                continue
            try:
                with m.recorder(
                    samplerate=self.sample_rate, channels=1
                ) as rec:
                    for _ in range(2):
                        rec.record(numframes=n)  # 丢弃初始化缓冲
                    rms = 0.0
                    for _ in range(4):  # ~85ms 采样
                        d = rec.record(numframes=n)
                        mono = np.asarray(d, dtype=np.float32).flatten()
                        if mono.size >= n:
                            rms = max(
                                rms, float(np.sqrt(np.mean(mono ** 2)))
                            )
                if rms > best_rms:
                    best_rms = rms
                    best_idx = i
            except Exception:
                continue
        # 只有明显有声音（rms>0.003）才切换，避免静音设备间来回跳
        return best_idx if best_rms > 0.003 else None

    def _process(
        self,
        mono: np.ndarray,
        window: np.ndarray,
        freq_axis: np.ndarray,
        band_idx: np.ndarray,
        band_weights: np.ndarray,
    ) -> SpectrumFrame:
        """对一块时域数据做 FFT 并映射到频段幅度。

        频段聚合用 bincount 向量化（替代 48 次 mask 循环），
        47fps 全速分析下 CPU 开销大幅降低。
        """
        spec = np.abs(np.fft.rfft(mono * window))
        mag = np.log1p(spec * self.sensitivity).astype(np.float32)

        valid = band_idx[: mag.size]
        sums = np.bincount(valid, weights=mag, minlength=self.num_bands)
        counts = np.bincount(valid, minlength=self.num_bands).astype(np.float32)
        counts[counts == 0] = 1.0
        levels = (sums / counts) * band_weights

        levels = np.clip(levels / 6.0, 0.0, 1.0)
        overall = float(np.clip(np.mean(levels) * 1.6, 0.0, 1.0))
        peak_band = int(np.argmax(levels)) if levels.max() > 0 else 0
        return SpectrumFrame(
            levels=levels,
            overall=overall,
            peak_band=peak_band,
            timestamp=time.time(),
        )

    def _map_freqs_to_bands(self, freq_axis: np.ndarray) -> np.ndarray:
        idx = np.zeros(freq_axis.shape, dtype=np.int32)
        for b, (lo, hi) in enumerate(self._bands):
            mask = (freq_axis >= lo) & (freq_axis < hi)
            idx[mask] = b
        return idx

    def _compute_band_weights(self, band_idx: np.ndarray) -> np.ndarray:
        weights = np.ones(self.num_bands, dtype=np.float32)
        for b in range(self.num_bands):
            cnt = int((band_idx == b).sum())
            if cnt > 0:
                weights[b] = 1.0 / cnt
        return weights
