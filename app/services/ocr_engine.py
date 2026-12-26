"""可终止的单实例 CPU OCR 进程。仅子进程导入可选依赖。"""
from __future__ import annotations

import asyncio
import multiprocessing
import sys
from importlib.util import find_spec
from pathlib import Path

MAX_TEXT = 8192
INSTALL = r"本地 OCR 不可用，请安装或修复依赖后重启：.venv\Scripts\python.exe -m pip install -r requirements-ocr.txt"


class OCRError(Exception):
    """只使用可直接展示的固定错误信息。"""


def model_paths() -> dict[str, str]:
    spec = find_spec("rapidocr")
    if not spec or not spec.origin or not find_spec("onnxruntime") or not find_spec("PIL"):
        raise OCRError(INSTALL)
    root = Path(spec.origin).parent / "models"
    # 3.10.1 随包中文模型。显式路径绕过引擎的默认下载逻辑。
    paths = {
        "Det.model_path": root / "PP-OCRv6_det_small.onnx",
        "Cls.model_path": root / "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "Rec.model_path": root / "PP-OCRv6_rec_small.onnx",
    }
    if not all(path.is_file() for path in paths.values()):
        raise OCRError(INSTALL)
    return {key: str(path) for key, path in paths.items()}


def check_image(path: Path) -> None:
    try:
        from PIL import Image

        if path.stat().st_size > 20 * 1024 * 1024:
            raise OCRError("图片文件过大")
        with Image.open(path, formats=("JPEG", "PNG", "GIF", "WEBP", "BMP")) as img:
            if max(img.size) > 12000 or img.width * img.height > 20_000_000:
                raise OCRError("图片尺寸过大")
    except ImportError:
        raise OCRError(INSTALL) from None
    except OCRError:
        raise
    except Exception:
        raise OCRError("图片损坏或格式不支持") from None


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise PermissionError("OCR 仅允许离线执行")


def _serve(pipe):
    sys.addaudithook(_offline)
    try:
        from PIL import Image
        from rapidocr import RapidOCR

        params = model_paths()
        params.update({
            # 检测时只限制长边，避免按短边强制放大小图和长截图。
            "Det.limit_type": "max",
            "Det.limit_side_len": 1600,
            "EngineConfig.onnxruntime.use_cuda": False,
            "EngineConfig.onnxruntime.use_dml": False,
            "EngineConfig.onnxruntime.use_cann": False,
            "EngineConfig.onnxruntime.use_coreml": False,
            "EngineConfig.onnxruntime.intra_op_num_threads": 4,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "Global.log_level": "error",
        })
        engine = RapidOCR(params=params)
    except Exception:
        pipe.send((INSTALL, ""))
        return
    while True:
        try:
            path = pipe.recv()
        except EOFError:
            return
        try:
            check_image(path)
            with Image.open(path) as img:
                image = img.convert("RGB")
            image.thumbnail((2400, 2400))
            output = engine(image)
            text = "\n".join(s.strip() for s in (output.txts or ()) if s.strip())
            pipe.send(("", text[:MAX_TEXT]))
        except Exception:
            pipe.send(("图片识别失败，请重试或检查本地 OCR 依赖", ""))


class LocalEngine:
    def __init__(self):
        self.process = None
        self.pipe = None

    async def recognize(self, path: Path) -> str:
        if self.process is None:
            ctx = multiprocessing.get_context("spawn")
            self.pipe, child = ctx.Pipe()
            self.process = ctx.Process(target=_serve, args=(child,), daemon=True)
            try:
                self.process.start()
            finally:
                child.close()
        self.pipe.send(path)
        while not self.pipe.poll():
            if not self.process.is_alive():
                raise OCRError("本地 OCR 进程已退出，请重试")
            await asyncio.sleep(0.05)
        error, text = self.pipe.recv()
        if error:
            raise OCRError(error)
        return text

    async def close(self):
        if self.pipe:
            self.pipe.close()
        proc, self.process = self.process, None
        if proc and proc.pid:
            if proc.is_alive():
                proc.terminate()
            await asyncio.to_thread(proc.join, 2)
            if proc.is_alive():
                proc.kill()
                await asyncio.to_thread(proc.join, 2)
            proc.close()
