from __future__ import annotations

import asyncio
import ctypes
import importlib.util
import io
import logging
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

import httpx

from app.config import ASRConfig, ConfigManager
from app.database import Database
from app.services.media_service import (
    MediaService,
    _transcode_via_ffmpeg,
    process_audio_bytes,
)
from app.storage.media_repo import is_browser_playable_media, resolve_media_path

logger = logging.getLogger("qq_digest.asr")

DEFAULT_ASR_QUEUE_MAXSIZE = 1000
MAX_TRACKED_ERRORS = 500
DEFAULT_LOCAL_LOADED_TIMEOUT_SEC = 120.0
DEFAULT_LOCAL_COLD_LOAD_TIMEOUT_SEC = 300.0
MAX_BATCH_STATUS_IDS = 200


class ASRUnavailableError(RuntimeError):
    """本地 ASR 依赖缺失、模型未就绪或音频格式无法解码时抛出的友好异常。"""


def _module_installed(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


_CUDA_DLL_DIR_HANDLES: List[Any] = []
_CUDA_DLL_REGISTERED: bool = False


def _register_windows_cuda_dll_dirs() -> List[str]:
    """
    在 Windows 上自动探测已安装的 CUDA 12 Toolkit（如 C:\\Program Files\\NVIDIA GPU Computing Toolkit\\CUDA\\v12.x\\bin）
    及当前 Python 环境内的 nvidia/*/bin，补注册 DLL 搜索目录，解决新装 CUDA 未进当前进程 PATH 的问题。
    """
    global _CUDA_DLL_REGISTERED
    if sys.platform != "win32" or _CUDA_DLL_REGISTERED:
        return []
    _CUDA_DLL_REGISTERED = True

    candidate_dirs: List[Path] = []
    # 1) 环境变量 CUDA_PATH / CUDA_PATH_V12_*
    for env_key, env_val in sorted(os.environ.items(), reverse=True):
        if not env_val:
            continue
        if env_key == "CUDA_PATH" or env_key.startswith("CUDA_PATH_V12"):
            candidate_dirs.append(Path(env_val) / "bin")

    # 2) Windows 标准 CUDA 12 安装路径（按版本倒序优先最新 v12.x）
    cuda_root = Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA")
    if cuda_root.is_dir():
        for child in sorted(cuda_root.glob("v12*"), reverse=True):
            candidate_dirs.append(child / "bin")

    # 3) 可选 cuDNN 安装目录与当前 venv nvidia pip 包目录
    cudnn_root = Path(r"C:\Program Files\NVIDIA\CUDNN")
    if cudnn_root.is_dir():
        for child in sorted(cudnn_root.glob("v9*"), reverse=True):
            for sub in sorted((child / "bin").glob("12*"), reverse=True):
                candidate_dirs.append(sub)
            candidate_dirs.append(child / "bin")

    venv_nvidia = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if venv_nvidia.is_dir():
        for bin_dir in sorted(venv_nvidia.glob("*/bin")):
            candidate_dirs.append(bin_dir)

    added: List[str] = []
    seen: set[str] = set()
    cur_path = os.environ.get("PATH", "")
    cur_parts_low = {p.strip().lower() for p in cur_path.split(os.pathsep) if p.strip()}

    for d in candidate_dirs:
        try:
            if not d.is_dir():
                continue
            resolved = str(d.resolve())
        except OSError:
            continue
        low = resolved.lower()
        if low in seen:
            continue
        seen.add(low)
        has_cuda_dll = any(
            (Path(resolved) / fname).is_file()
            for fname in ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn_ops64_9.dll")
        )
        if not has_cuda_dll:
            continue
        if hasattr(os, "add_dll_directory"):
            try:
                _CUDA_DLL_DIR_HANDLES.append(os.add_dll_directory(resolved))
            except OSError:
                pass
        if low not in cur_parts_low:
            cur_path = resolved + os.pathsep + cur_path if cur_path else resolved
            cur_parts_low.add(low)
        added.append(resolved)

    if added:
        os.environ["PATH"] = cur_path
        logger.info("已自动发现并注册 CUDA 12 运行库目录: %s", ", ".join(added))
    return added


def _is_cuda_runtime_available() -> bool:
    """检查 ctranslate2 CUDA 设备与 cublas12 运行库是否真正可加载（避免 Windows 缺 cublas64_12.dll 导致推理崩溃或卡死）。"""
    if sys.platform == "win32":
        _register_windows_cuda_dll_dirs()

    try:
        import ctranslate2  # type: ignore

        if int(ctranslate2.get_cuda_device_count()) <= 0:
            return False
    except Exception:
        return False

    try:
        if sys.platform == "win32":
            ctypes.WinDLL("cublas64_12.dll")
        elif sys.platform.startswith("linux"):
            ctypes.CDLL("libcublas.so.12")
        else:
            return False
        return True
    except OSError:
        return False
    except Exception:
        return False


def _is_cuda_runtime_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return any(
        token in msg
        for token in (
            "cublas",
            "cudnn",
            "cuda",
            "cublas64",
            "libcublas",
            "libcudnn",
            "cannot be loaded",
            "out of memory",
        )
    )


def _make_silent_wav_bytes(duration_sec: float = 0.5, sample_rate: int = 16000) -> bytes:
    """用 Python 标准库生成极小的合法静音 WAV（供 API/本地引擎连通性测试使用，零外部依赖）。"""
    n_frames = max(1600, int(sample_rate * max(0.2, duration_sec)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return buf.getvalue()


def _classify_http_error(exc: Exception, status_code: Optional[int] = None) -> str:
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connect"
    if status_code in (401, 403):
        return "auth_error"
    if status_code == 429:
        return "rate_limit"
    if status_code is not None and 500 <= status_code < 600:
        return "server_error"
    if status_code is not None and 400 <= status_code < 500:
        return "bad_request"
    return "unknown"


def _find_sherpa_model_files(models_dir: Path, local_model: str) -> Optional[Tuple[Path, Path]]:
    """在 data/models/ 下定位 sherpa-onnx SenseVoice 模型与词表文件。"""
    candidates = []
    model_hint = str(local_model or "").strip()
    if model_hint:
        candidates.append(models_dir / model_hint)
    candidates.extend(
        [
            models_dir / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17",
            models_dir / "sherpa-onnx-sense-voice",
            models_dir / "sense-voice",
        ]
    )
    if models_dir.is_dir():
        for child in sorted(models_dir.iterdir()):
            if child.is_dir() and "sense" in child.name.lower():
                candidates.append(child)

    seen = set()
    for d in candidates:
        try:
            resolved = d.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        tokens = resolved / "tokens.txt"
        if not tokens.is_file():
            continue
        for fname in ("model.int8.onnx", "model.onnx"):
            mfile = resolved / fname
            if mfile.is_file():
                return mfile, tokens
    return None


def _decode_audio_for_whisper(audio_path: Path) -> Any:
    """
    将音频安全解码为 16kHz 单声道 float32 numpy 数组供 faster-whisper 直接消费，
    规避 faster-whisper 1.2.x 与 PyAV 19+ 中 av.open(metadata_errors=...) 的上游不兼容。
    """
    try:
        import numpy as np  # type: ignore
    except Exception:
        return str(audio_path)

    # 1) 若本身已是 16kHz 16-bit WAV，零依赖直接读取
    if audio_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wf:
                if wf.getframerate() == 16000 and wf.getsampwidth() == 2:
                    channels = wf.getnchannels()
                    pcm = wf.readframes(wf.getnframes())
                    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
                    if channels > 1:
                        arr = arr.reshape(-1, channels).mean(axis=1)
                    return arr
        except Exception:
            pass

    # 2) 优先用 ffmpeg 直接解码为 16kHz 单声道 16-bit WAV
    ff_wav = _transcode_via_ffmpeg(audio_path.read_bytes(), audio_path.suffix, target_format="wav")
    if ff_wav is not None:
        try:
            with wave.open(io.BytesIO(ff_wav[0]), "rb") as wf:
                pcm = wf.readframes(wf.getnframes())
                channels = wf.getnchannels()
                arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
                if channels > 1:
                    arr = arr.reshape(-1, channels).mean(axis=1)
                return arr
        except Exception:
            pass

    # 3) 无 ffmpeg 时直接用 PyAV（不传已废弃的 metadata_errors 参数）重采样至 16kHz mono
    try:
        import av  # type: ignore

        resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=16000)
        chunks = []
        with av.open(str(audio_path), mode="r") as container:
            for frame in container.decode(audio=0):
                frame.pts = None
                for resampled in resampler.resample(frame):
                    chunks.append(resampled.to_ndarray().reshape(-1))
            for resampled in resampler.resample(None):
                chunks.append(resampled.to_ndarray().reshape(-1))
        if chunks:
            return np.concatenate(chunks).astype(np.float32) / 32768.0
        return np.zeros(0, dtype=np.float32)
    except Exception:
        return str(audio_path)


def _read_wav_as_float32(wav_path: Path) -> Tuple[List[float], int]:
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sampwidth != 2:
        raise ASRUnavailableError(f"不支持的 WAV 采样位宽: {sampwidth * 8}bit")
    total_samples = len(raw) // 2
    ints = struct.unpack(f"<{total_samples}h", raw)
    if channels == 1:
        samples = [v / 32768.0 for v in ints]
    else:
        samples = [
            sum(ints[i : i + channels]) / (channels * 32768.0)
            for i in range(0, len(ints), channels)
        ]
    return samples, sample_rate


class ASRService:
    """
    双模式语音转文字服务（ASR）：
    - 模式 A (`local`)：本地离线免费模型（优先 faster-whisper / 可选 sherpa-onnx SenseVoice-Small），按需延迟加载，模型保存在 data/models/
    - 模式 B (`openai_api`)：OpenAI 兼容 `/audio/transcriptions` 接口（支持 SiliconFlow SenseVoice / Whisper / Groq 等），完整遥测记账
    - 模式 C (`disabled`)：关闭自动转写，仅收纳播放
    """

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        media_dir: Path,
        models_dir: Path,
        *,
        local_transcribe_fn: Optional[Callable[[Path, ASRConfig], Tuple[str, str]]] = None,
        api_transcribe_fn: Optional[Callable[[bytes, str, str, ASRConfig], Awaitable[str]]] = None,
        queue_maxsize: int = DEFAULT_ASR_QUEUE_MAXSIZE,
        item_timeout_sec: Optional[float] = None,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.media_dir = Path(media_dir)
        self.models_dir = Path(models_dir)
        self._local_transcribe_fn = local_transcribe_fn
        self._api_transcribe_fn = api_transcribe_fn
        self.queue_maxsize = max(16, int(queue_maxsize))
        self._item_timeout_sec = float(item_timeout_sec) if item_timeout_sec is not None else None

        self._queue: Optional[asyncio.Queue[Tuple[int, bool]]] = None
        self._workers: List[asyncio.Task[Any]] = []
        self._running = False

        self._state_lock = threading.Lock()
        self._queued_ids: set[int] = set()
        self._active_ids: set[int] = set()
        self._failed_errors: Dict[int, str] = {}

        self._model_lock = threading.Lock()
        self._whisper_sig: Optional[Tuple[str, str, str]] = None
        self._whisper_model: Any = None
        self._whisper_device: str = "cpu"
        self._forced_cpu_fallback: bool = False
        self._sherpa_sig: Optional[Tuple[str, str]] = None
        self._sherpa_recognizer: Any = None

        self.completed_count: int = 0
        self.failed_count: int = 0

    # ---------- 依赖探测与状态 ----------

    def get_environment_status(self) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config.asr
        fw_ok = _module_installed("faster_whisper")
        sherpa_ok = _module_installed("sherpa_onnx")
        sherpa_files = _find_sherpa_model_files(self.models_dir, cfg.local_model)
        ffmpeg_ok = MediaService.ffmpeg_available()
        pilk_ok = MediaService.pilk_available()
        with self._state_lock:
            queued_ids = sorted(self._queued_ids)
            active_ids = sorted(self._active_ids)
        return {
            "mode": cfg.mode,
            "local_engine": cfg.local_engine,
            "local_model": cfg.local_model,
            "api_configured": bool(cfg.api_base_url.strip() and cfg.api_model.strip()),
            "running": self._running,
            "queue_size": len(queued_ids),
            "active_count": len(active_ids),
            "pending_total": len(queued_ids) + len(active_ids),
            "queued_media_ids": queued_ids,
            "active_media_ids": active_ids,
            "completed_count": self.completed_count,
            "failed_count": self.failed_count,
            "models_dir": str(self.models_dir),
            "engines": {
                "faster_whisper": {
                    "installed": fw_ok,
                    "ready": fw_ok,
                    "install_cmd": "pip install faster-whisper",
                    "note": "首次转写会自动下载选定模型至 data/models/faster-whisper",
                },
                "sherpa_onnx": {
                    "installed": sherpa_ok,
                    "model_ready": sherpa_files is not None,
                    "ready": bool(sherpa_ok and sherpa_files is not None),
                    "install_cmd": "pip install sherpa-onnx",
                    "note": "需将 SenseVoice-Small 模型（model.int8.onnx + tokens.txt）解压至 data/models/sherpa-onnx-sense-voice/",
                },
            },
            "transcoders": {
                "ffmpeg": ffmpeg_ok,
                "pilk": pilk_ok,
            },
            "cuda": {
                "available": _is_cuda_runtime_available(),
                "active_device": (
                    self._whisper_device
                    if self._whisper_model is not None
                    else (
                        "cuda"
                        if (cfg.local_device != "cpu" and not self._forced_cpu_fallback and _is_cuda_runtime_available())
                        else "cpu"
                    )
                ),
            },
        }

    def get_queue_summary(self) -> Dict[str, Any]:
        with self._state_lock:
            queued_count = len(self._queued_ids)
            active_count = len(self._active_ids)
        return {
            "running": self._running,
            "queued_count": queued_count,
            "active_count": active_count,
            "pending_total": queued_count + active_count,
            "completed_count": self.completed_count,
            "failed_count": self.failed_count,
        }

    def get_status_for_media(self, media_id: int) -> Optional[Dict[str, Any]]:
        mid = int(media_id)
        with self._state_lock:
            if mid in self._active_ids:
                return {"status": "transcribing", "error": ""}
            if mid in self._queued_ids:
                return {"status": "queued", "error": ""}
            if mid in self._failed_errors:
                return {"status": "failed", "error": self._failed_errors[mid]}
        return None

    def get_batch_media_status(self, media_ids: Iterable[int]) -> Dict[str, Any]:
        clean_ids: List[int] = []
        seen = set()
        for raw in media_ids:
            try:
                mid = int(raw)
            except (TypeError, ValueError):
                continue
            if mid > 0 and mid not in seen:
                seen.add(mid)
                clean_ids.append(mid)
                if len(clean_ids) >= MAX_BATCH_STATUS_IDS:
                    break

        rows = self.db.media.get_by_ids(clean_ids)
        items: List[Dict[str, Any]] = []
        by_id: Dict[str, Dict[str, Any]] = {}
        for mid in clean_ids:
            row = rows.get(mid)
            if not row:
                continue
            dto = self.db.media.serialize_row(row)
            entry = {
                "id": mid,
                "transcript_text": dto["transcript_text"],
                "asr_status": dto["asr_status"],
                "asr_error": dto["asr_error"],
                "analysis_model": dto["analysis_model"],
                "analyzed_at": dto["analyzed_at"],
            }
            items.append(entry)
            by_id[str(mid)] = entry

        summary = self.get_queue_summary()
        return {
            "items": items,
            "by_id": by_id,
            "asr_queue_size": summary["pending_total"],
            "asr_queued_count": summary["queued_count"],
            "asr_active_count": summary["active_count"],
            "asr_completed_count": summary["completed_count"],
            "asr_failed_count": summary["failed_count"],
        }

    def _set_queued(self, media_id: int) -> None:
        mid = int(media_id)
        with self._state_lock:
            self._queued_ids.add(mid)
            self._failed_errors.pop(mid, None)

    def _set_active(self, media_id: int, active: bool) -> None:
        mid = int(media_id)
        with self._state_lock:
            if active:
                self._queued_ids.discard(mid)
                self._active_ids.add(mid)
                self._failed_errors.pop(mid, None)
            else:
                self._queued_ids.discard(mid)
                self._active_ids.discard(mid)

    def _set_failed(self, media_id: int, message: str) -> None:
        mid = int(media_id)
        with self._state_lock:
            self._queued_ids.discard(mid)
            self._active_ids.discard(mid)
            if len(self._failed_errors) >= MAX_TRACKED_ERRORS:
                oldest = next(iter(self._failed_errors))
                self._failed_errors.pop(oldest, None)
            self._failed_errors[mid] = str(message or "转写失败")[:240]

    def _clear_failed(self, media_id: int) -> None:
        with self._state_lock:
            self._failed_errors.pop(int(media_id), None)

    # ---------- 后台低并发队列生命周期 ----------

    async def start(self) -> None:
        if self._running:
            return
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self._queue = asyncio.Queue(maxsize=self.queue_maxsize)
        self._running = True
        concurrency = max(1, min(4, int(self.cfg_mgr.config.asr.max_concurrency or 1)))
        self._workers = [
            asyncio.create_task(self._worker_loop(i), name=f"asr-worker-{i}")
            for i in range(concurrency)
        ]

    async def stop(self) -> None:
        self._running = False
        for task in self._workers:
            if not task.done():
                task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []
        self._queue = None
        with self._state_lock:
            self._queued_ids.clear()
            self._active_ids.clear()

    async def drain(self, timeout: float = 15.0) -> None:
        if self._queue is None:
            return
        await asyncio.wait_for(self._queue.join(), timeout=timeout)

    def queue_size(self) -> int:
        with self._state_lock:
            return len(self._queued_ids)

    def pending_total(self) -> int:
        with self._state_lock:
            return len(self._queued_ids) + len(self._active_ids)

    def enqueue_if_enabled(self, media_id: int) -> bool:
        """语音落盘 ready 后自动调用：仅当 ASR 模式非 disabled 时静默入队。"""
        if self.cfg_mgr.config.asr.mode == "disabled":
            return False
        return self.enqueue(media_id, force=False)

    def enqueue(self, media_id: int, *, force: bool = False) -> bool:
        mid = int(media_id)
        if mid <= 0:
            return False
        with self._state_lock:
            if mid in self._queued_ids or mid in self._active_ids:
                return False
            self._queued_ids.add(mid)
            self._failed_errors.pop(mid, None)

        if self._queue is not None and self._running:
            try:
                self._queue.put_nowait((mid, bool(force)))
                logger.info(
                    "ASR 已入队 (media_id=%d, queued=%d, active=%d)",
                    mid,
                    len(self._queued_ids),
                    len(self._active_ids),
                )
                return True
            except asyncio.QueueFull:
                self._set_failed(mid, "语音转写队列已满，请稍后手动重试")
                return False
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._run_background_item(mid, force=bool(force)))
            return True
        except RuntimeError:
            self._set_active(mid, False)
            return False

    async def _run_background_item(self, media_id: int, *, force: bool = False) -> None:
        try:
            await self.transcribe_media(media_id, force=force)
        except Exception as exc:
            logger.warning("后台语音转写失败 (media_id=%d): %s", media_id, exc)
            self._set_failed(media_id, str(exc))
            self.failed_count += 1

    async def _worker_loop(self, worker_idx: int) -> None:
        assert self._queue is not None
        while self._running:
            try:
                media_id, force = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                await self.transcribe_media(media_id, force=force)
            except asyncio.CancelledError:
                self._set_active(media_id, False)
                raise
            except Exception as exc:
                logger.warning("ASR Worker #%d 转写失败 (media_id=%d): %s", worker_idx, media_id, exc)
                self._set_failed(media_id, str(exc))
                self.failed_count += 1
            finally:
                self._queue.task_done()

    # ---------- 本地离线引擎 ----------

    def _get_faster_whisper_model(self, cfg: ASRConfig, *, force_cpu: bool = False) -> Tuple[Any, str]:
        if not _module_installed("faster_whisper"):
            raise ASRUnavailableError(
                "尚未安装本地转写依赖 faster-whisper。请运行 `pip install faster-whisper` 后重试，或切换为 OpenAI 兼容 API 模式。"
            )
        model_name = (cfg.local_model or "small").strip() or "small"
        requested_device = (cfg.local_device or "auto").strip().lower()
        compute_type = (cfg.local_compute_type or "int8").strip()

        effective_device = requested_device
        effective_compute = compute_type
        if force_cpu or self._forced_cpu_fallback or requested_device == "cpu":
            effective_device = "cpu"
            if effective_compute == "float16":
                effective_compute = "int8"
        elif requested_device in ("auto", "cuda"):
            if _is_cuda_runtime_available():
                effective_device = "cuda"
            else:
                logger.info(
                    "检测到系统缺少 CUDA 12 运行库 (cublas64_12.dll)，faster-whisper 自动使用 CPU int8 推理"
                )
                effective_device = "cpu"
                if effective_compute == "float16":
                    effective_compute = "int8"

        sig = (model_name, effective_device, effective_compute)

        with self._model_lock:
            if self._whisper_model is not None and self._whisper_sig == sig:
                return self._whisper_model, self._whisper_device
            from faster_whisper import WhisperModel  # type: ignore

            fw_dir = self.models_dir / "faster-whisper"
            fw_dir.mkdir(parents=True, exist_ok=True)
            t_load = time.perf_counter()
            logger.info(
                "正在加载本地 faster-whisper 模型 (model=%s, device=%s, compute_type=%s, dir=%s)",
                model_name,
                effective_device,
                effective_compute,
                fw_dir,
            )
            loaded_device = effective_device
            try:
                model = WhisperModel(
                    model_name,
                    device=effective_device,
                    compute_type=effective_compute,
                    download_root=str(fw_dir),
                )
            except Exception as exc:
                if effective_device != "cpu":
                    logger.warning(
                        "faster-whisper 初始化 (%s/%s) 失败，降级 CPU int8: %s",
                        effective_device,
                        effective_compute,
                        exc,
                    )
                    loaded_device = "cpu"
                    sig = (model_name, "cpu", "int8")
                    self._forced_cpu_fallback = True
                    model = WhisperModel(
                        model_name,
                        device="cpu",
                        compute_type="int8",
                        download_root=str(fw_dir),
                    )
                else:
                    raise ASRUnavailableError(f"加载 faster-whisper 模型失败：{exc}") from exc
            self._whisper_model = model
            self._whisper_sig = sig
            self._whisper_device = loaded_device
            logger.info(
                "本地 faster-whisper 模型就绪 (model=%s, device=%s, 耗时=%dms)",
                model_name,
                loaded_device,
                int((time.perf_counter() - t_load) * 1000),
            )
            return model, loaded_device

    def _get_sherpa_recognizer(self, cfg: ASRConfig) -> Any:
        if not _module_installed("sherpa_onnx"):
            raise ASRUnavailableError(
                "尚未安装 sherpa-onnx。请运行 `pip install sherpa-onnx`，并将 SenseVoice-Small 模型解压到 data/models/sherpa-onnx-sense-voice/。"
            )
        found = _find_sherpa_model_files(self.models_dir, cfg.local_model)
        if found is None:
            raise ASRUnavailableError(
                f"未在 {self.models_dir} 中找到 SenseVoice-Small 模型文件（需要 model.int8.onnx 或 model.onnx 与 tokens.txt）。"
            )
        model_file, tokens_file = found
        lang = (cfg.language or "auto").strip() or "auto"
        sig = (str(model_file), lang)
        with self._model_lock:
            if self._sherpa_recognizer is not None and self._sherpa_sig == sig:
                return self._sherpa_recognizer
            import sherpa_onnx  # type: ignore

            t_load = time.perf_counter()
            logger.info("正在加载本地 sherpa-onnx SenseVoice 模型 (model=%s, lang=%s)", model_file, lang)
            rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model_file),
                tokens=str(tokens_file),
                language=lang,
                use_itn=True,
                num_threads=2,
            )
            self._sherpa_recognizer = rec
            self._sherpa_sig = sig
            logger.info(
                "本地 sherpa-onnx 模型就绪 (耗时=%dms)",
                int((time.perf_counter() - t_load) * 1000),
            )
            return rec

    def _transcribe_local_sync(
        self, audio_path: Path, cfg: ASRConfig, *, vad_filter: bool = True
    ) -> Tuple[str, str]:
        if self._local_transcribe_fn is not None:
            return self._local_transcribe_fn(audio_path, cfg)

        engine = (cfg.local_engine or "faster_whisper").strip().lower()
        if engine == "sherpa_onnx":
            rec = self._get_sherpa_recognizer(cfg)
            wav_to_read = audio_path
            tmp_wav: Optional[Path] = None
            try:
                if audio_path.suffix.lower() != ".wav":
                    ff = _transcode_via_ffmpeg(audio_path.read_bytes(), audio_path.suffix, target_format="wav")
                    if ff is None:
                        raise ASRUnavailableError("sherpa-onnx 需要 WAV 音频或本机安装 ffmpeg 进行解码")
                    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                        tmp_wav = Path(tf.name)
                        tf.write(ff[0])
                    wav_to_read = tmp_wav
                samples, sample_rate = _read_wav_as_float32(wav_to_read)
                stream = rec.create_stream()
                stream.accept_waveform(sample_rate, samples)
                rec.decode_stream(stream)
                text = str(getattr(stream.result, "text", "") or "").strip()
                return text, f"local:sherpa-onnx/{cfg.local_model or 'sense-voice'}"
            finally:
                if tmp_wav is not None:
                    tmp_wav.unlink(missing_ok=True)

        # 默认 faster-whisper（含推理期 CUDA DLL 缺失自动驱逐并降级 CPU 重试保护）
        model, loaded_device = self._get_faster_whisper_model(cfg)
        lang = (cfg.language or "").strip() or None
        audio_input = _decode_audio_for_whisper(audio_path)

        def _run_whisper(target_model: Any) -> str:
            segments, _info = target_model.transcribe(
                audio_input,
                language=lang,
                vad_filter=vad_filter,
                beam_size=5,
            )
            parts = [str(getattr(seg, "text", "") or "").strip() for seg in segments]
            return "".join(parts).strip()

        try:
            text = _run_whisper(model)
        except Exception as exc:
            if loaded_device != "cpu" and _is_cuda_runtime_error(exc):
                logger.warning(
                    "faster-whisper CUDA 推理异常 (%s)，驱逐损坏模型并自动降级 CPU int8 重试",
                    exc,
                )
                with self._model_lock:
                    self._whisper_model = None
                    self._whisper_sig = None
                    self._forced_cpu_fallback = True
                cpu_model, _ = self._get_faster_whisper_model(cfg, force_cpu=True)
                text = _run_whisper(cpu_model)
            else:
                raise
        return text, f"local:faster-whisper/{cfg.local_model or 'small'}"

    # ---------- OpenAI 兼容 API ----------

    async def _transcribe_openai_api(
        self,
        audio_bytes: bytes,
        filename: str,
        mime_type: str,
        cfg: ASRConfig,
        *,
        group_id: str = "",
        task_type: str = "asr_openai_api",
    ) -> Tuple[str, str]:
        base_url = (cfg.api_base_url or "").strip().rstrip("/")
        model_name = (cfg.api_model or "").strip() or "whisper-1"
        if not base_url:
            raise ASRUnavailableError("请先在「系统设置 → 语音转文字」填写 OpenAI 兼容 API Base URL")

        t0 = time.perf_counter()
        if self._api_transcribe_fn is not None:
            try:
                text = await self._api_transcribe_fn(audio_bytes, filename, mime_type, cfg)
                dur_ms = int((time.perf_counter() - t0) * 1000)
                self.db.tokens.record_token_usage(
                    task_type=task_type,
                    group_id=group_id,
                    model=model_name,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    duration_ms=dur_ms,
                    status="ok",
                )
                return str(text or "").strip(), f"api:{model_name}"
            except Exception as exc:
                dur_ms = int((time.perf_counter() - t0) * 1000)
                self.db.tokens.record_token_usage(
                    task_type=task_type,
                    group_id=group_id,
                    model=model_name,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    duration_ms=dur_ms,
                    status="error",
                    error_type=_classify_http_error(exc),
                    error_message=str(exc),
                )
                raise

        endpoint = f"{base_url}/audio/transcriptions"
        headers: Dict[str, str] = {}
        api_key = (cfg.api_key or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        data: Dict[str, str] = {
            "model": model_name,
            "response_format": "json",
        }
        lang = (cfg.language or "").strip()
        if lang:
            data["language"] = lang

        timeout = httpx.Timeout(
            connect=10.0,
            read=float(max(10, int(cfg.timeout_seconds or 60))),
            write=30.0,
            pool=10.0,
        )
        status_code: Optional[int] = None
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                resp = await client.post(
                    endpoint,
                    headers=headers,
                    data=data,
                    files={"file": (filename, audio_bytes, mime_type or "audio/mpeg")},
                )
                status_code = resp.status_code
                if resp.status_code >= 400:
                    err_detail = resp.text.strip()[:300]
                    raise RuntimeError(f"HTTP {resp.status_code}: {err_detail}")
                try:
                    payload = resp.json()
                    text = str(payload.get("text") or "").strip() if isinstance(payload, dict) else str(payload).strip()
                except ValueError:
                    text = resp.text.strip()

            dur_ms = int((time.perf_counter() - t0) * 1000)
            self.db.tokens.record_token_usage(
                task_type=task_type,
                group_id=group_id,
                model=model_name,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                duration_ms=dur_ms,
                status="ok",
            )
            return text, f"api:{model_name}"
        except Exception as exc:
            dur_ms = int((time.perf_counter() - t0) * 1000)
            self.db.tokens.record_token_usage(
                task_type=task_type,
                group_id=group_id,
                model=model_name,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                duration_ms=dur_ms,
                status="error",
                error_type=_classify_http_error(exc, status_code),
                error_message=str(exc),
            )
            raise

    # ---------- 统一转写入口 ----------

    def _prepare_audio_for_asr(
        self, file_path: Path, mime_type: str
    ) -> Tuple[Path, bytes, str, str, Optional[Path]]:
        """确保送入 ASR 的音频为标准可解码格式；若为原始 SILK/AMR，尝试按需转码至临时文件。"""
        raw = file_path.read_bytes()
        if is_browser_playable_media("audio", mime_type):
            return file_path, raw, file_path.name, mime_type, None

        converted = process_audio_bytes(raw, original_name=file_path.name)
        if converted and converted.get("playable"):
            ext = str(converted["ext"] or ".wav")
            out_bytes: bytes = converted["data"]
            out_mime = str(converted["mime_type"] or "audio/wav")
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
                tmp_path = Path(tf.name)
                tf.write(out_bytes)
            return tmp_path, out_bytes, f"audio{ext}", out_mime, tmp_path

        raise ASRUnavailableError(
            f"该语音为原始 {mime_type or file_path.suffix} 格式且本机缺少转码工具（ffmpeg / pilk），暂无法自动转文字。"
        )

    def _is_local_model_loaded(self, cfg: ASRConfig) -> bool:
        if self._local_transcribe_fn is not None:
            return True
        engine = (cfg.local_engine or "faster_whisper").strip().lower()
        if engine == "sherpa_onnx":
            return self._sherpa_recognizer is not None
        return self._whisper_model is not None

    def _resolve_item_timeout(self, cfg: ASRConfig) -> float:
        if self._item_timeout_sec is not None:
            return max(0.05, self._item_timeout_sec)
        cfg_timeout = float(max(10, int(cfg.timeout_seconds or 60)))
        if cfg.mode == "local":
            floor = (
                DEFAULT_LOCAL_LOADED_TIMEOUT_SEC
                if self._is_local_model_loaded(cfg)
                else DEFAULT_LOCAL_COLD_LOAD_TIMEOUT_SEC
            )
            return max(cfg_timeout, floor)
        return cfg_timeout + 15.0

    async def transcribe_media(
        self,
        media_id: int,
        *,
        force: bool = False,
        cfg_override: Optional[ASRConfig] = None,
    ) -> Dict[str, Any]:
        """转写指定音频媒体并落库 `transcript_text`、`analysis_model`、`analyzed_at`，返回最新 DTO。"""
        mid = int(media_id)
        row = self.db.media.get_by_id(mid)
        if not row or row.get("status") != "ready":
            self._set_active(mid, False)
            raise ValueError("语音记录不存在或尚未就绪")
        if str(row.get("media_type") or "") != "audio":
            self._set_active(mid, False)
            raise ValueError("仅支持对语音类型媒体执行语音转文字")

        if not force and str(row.get("transcript_text") or "").strip():
            self._set_active(mid, False)
            return {
                "ok": True,
                "cached": True,
                "media": self.db.media.serialize_row(row),
                "transcript_text": str(row.get("transcript_text") or ""),
                "analysis_model": str(row.get("analysis_model") or ""),
                "duration_ms": 0,
            }

        asr_cfg = cfg_override or self.cfg_mgr.config.asr
        if asr_cfg.mode == "disabled":
            self._set_active(mid, False)
            raise ASRUnavailableError(
                "当前语音转文字模式为「关闭」，请先前往「系统设置 → 语音转文字」选择本地离线模型或 OpenAI 兼容 API 模式。"
            )

        dur_sec = float(row.get("duration_sec") or 0.0)
        if dur_sec > float(asr_cfg.max_audio_duration_sec):
            self._set_active(mid, False)
            raise ASRUnavailableError(
                f"该语音时长 {dur_sec:.0f}s 超过上限 {asr_cfg.max_audio_duration_sec}s，已跳过自动转写。"
            )

        rel_path = str(row.get("rel_path") or "").strip()
        resolved = resolve_media_path(self.media_dir, rel_path)
        if resolved is None or not resolved.is_file():
            self._set_active(mid, False)
            raise FileNotFoundError("本地语音文件缺失，无法转写")

        self._set_active(mid, True)
        tmp_path: Optional[Path] = None
        t0 = time.perf_counter()
        timeout_sec = self._resolve_item_timeout(asr_cfg)
        group_id = str(row.get("group_id") or "")
        logger.info(
            "ASR 开始转写 (media_id=%d, group_id=%s, mode=%s, duration=%.1fs, timeout=%.1fs)",
            mid,
            group_id,
            asr_cfg.mode,
            dur_sec,
            timeout_sec,
        )
        try:
            async def _execute() -> Tuple[str, str]:
                nonlocal tmp_path
                work_path, work_bytes, work_name, work_mime, tmp_path = await asyncio.to_thread(
                    self._prepare_audio_for_asr,
                    resolved,
                    str(row.get("mime_type") or ""),
                )
                if asr_cfg.mode == "local":
                    try:
                        local_text, local_label = await asyncio.to_thread(
                            self._transcribe_local_sync, work_path, asr_cfg
                        )
                        elapsed_ms = int((time.perf_counter() - t0) * 1000)
                        self.db.tokens.record_token_usage(
                            task_type="asr_local",
                            group_id=group_id,
                            model=local_label,
                            prompt_tokens=0,
                            completion_tokens=0,
                            total_tokens=0,
                            duration_ms=elapsed_ms,
                            status="ok",
                        )
                        return local_text, local_label
                    except Exception as exc:
                        elapsed_ms = int((time.perf_counter() - t0) * 1000)
                        self.db.tokens.record_token_usage(
                            task_type="asr_local",
                            group_id=group_id,
                            model=f"local:{asr_cfg.local_engine}/{asr_cfg.local_model}",
                            prompt_tokens=0,
                            completion_tokens=0,
                            total_tokens=0,
                            duration_ms=elapsed_ms,
                            status="error",
                            error_type="unknown",
                            error_message=str(exc),
                        )
                        raise
                return await self._transcribe_openai_api(
                    work_bytes,
                    work_name,
                    work_mime,
                    asr_cfg,
                    group_id=group_id,
                    task_type="asr_openai_api",
                )

            try:
                text, model_label = await asyncio.wait_for(_execute(), timeout=timeout_sec)
            except asyncio.TimeoutError as exc:
                dur_ms = int((time.perf_counter() - t0) * 1000)
                timeout_label = f"{timeout_sec:.0f}s" if timeout_sec >= 1 else f"{timeout_sec:g}s"
                msg = f"语音转写超时（超过 {timeout_label}），已自动跳过，可点击重试"
                logger.warning(
                    "ASR 转写超时 (media_id=%d, mode=%s, timeout=%.2fs, elapsed=%dms)",
                    mid,
                    asr_cfg.mode,
                    timeout_sec,
                    dur_ms,
                )
                if asr_cfg.mode == "local":
                    self.db.tokens.record_token_usage(
                        task_type="asr_local",
                        group_id=group_id,
                        model=f"local:{asr_cfg.local_engine}/{asr_cfg.local_model}",
                        prompt_tokens=0,
                        completion_tokens=0,
                        total_tokens=0,
                        duration_ms=dur_ms,
                        status="error",
                        error_type="timeout",
                        error_message=msg,
                    )
                else:
                    self.db.tokens.record_token_usage(
                        task_type="asr_openai_api",
                        group_id=group_id,
                        model=(asr_cfg.api_model or "").strip() or "whisper-1",
                        prompt_tokens=0,
                        completion_tokens=0,
                        total_tokens=0,
                        duration_ms=dur_ms,
                        status="error",
                        error_type="timeout",
                        error_message=msg,
                    )
                raise TimeoutError(msg) from exc

            dur_ms = int((time.perf_counter() - t0) * 1000)
            now_ts = int(time.time())
            self.db.media.update_transcript(
                mid,
                transcript_text=text,
                analysis_model=model_label,
                analyzed_at=now_ts,
            )
            self._clear_failed(mid)
            self._set_active(mid, False)
            self.completed_count += 1
            logger.info(
                "ASR 转写完成 (media_id=%d, model=%s, chars=%d, elapsed=%dms)",
                mid,
                model_label,
                len(text),
                dur_ms,
            )
            updated_row = self.db.media.get_by_id(mid) or row
            return {
                "ok": True,
                "cached": False,
                "media": self.db.media.serialize_row(updated_row),
                "transcript_text": text,
                "analysis_model": model_label,
                "duration_ms": dur_ms,
                "mode": asr_cfg.mode,
            }
        except Exception as exc:
            dur_ms = int((time.perf_counter() - t0) * 1000)
            logger.warning(
                "ASR 转写异常 (media_id=%d, mode=%s, elapsed=%dms): %s",
                mid,
                asr_cfg.mode,
                dur_ms,
                exc,
            )
            self._set_failed(mid, str(exc))
            raise
        finally:
            self._set_active(mid, False)
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    async def test_connection(self, draft_cfg: Optional[ASRConfig] = None) -> Dict[str, Any]:
        """测试当前或表单草稿中的 ASR 配置连通性与可用性。"""
        cfg = draft_cfg or self.cfg_mgr.config.asr
        if cfg.mode == "disabled":
            raise ASRUnavailableError("当前 ASR 模式为「关闭」，请先选择「本地离线免费模型」或「OpenAI 兼容 API」")

        wav_bytes = _make_silent_wav_bytes(0.5)
        t0 = time.perf_counter()

        if cfg.mode == "openai_api":
            text, model_label = await self._transcribe_openai_api(
                wav_bytes,
                "asr-connectivity-test.wav",
                "audio/wav",
                cfg,
                group_id="",
                task_type="asr_test",
            )
            dur_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": True,
                "mode": "openai_api",
                "model": model_label,
                "duration_ms": dur_ms,
                "text_preview": text[:120],
                "message": f"语音转写 API 连通成功（{model_label}，耗时 {dur_ms}ms）",
            }

        # 本地离线引擎测试（关闭 VAD 确保真实触发底层推理核，提前暴露 CUDA 缺库等问题）
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tmp_path = Path(tf.name)
                tf.write(wav_bytes)
            text, model_label = await asyncio.to_thread(
                self._transcribe_local_sync, tmp_path, cfg, vad_filter=False
            )
            dur_ms = int((time.perf_counter() - t0) * 1000)
            dev_tag = "CUDA GPU" if self._whisper_device == "cuda" else "CPU"
            return {
                "ok": True,
                "mode": "local",
                "model": model_label,
                "device": self._whisper_device,
                "duration_ms": dur_ms,
                "text_preview": text[:120],
                "message": f"本地离线引擎就绪（{model_label} · {dev_tag}，试跑耗时 {dur_ms}ms）",
            }
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
