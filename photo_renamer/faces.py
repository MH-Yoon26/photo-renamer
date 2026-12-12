"""얼굴 찾기(SCRFD)와 얼굴 특징 비교(ArcFace). 모두 PC 안에서 처리한다.

모델: InsightFace buffalo_l (det_10g.onnx, w600k_r50.onnx). 처음 쓸 때
~/PhotoRenamer/models/ 에 내려받는다. (InsightFace 모델은 비상업적 용도 라이선스)

그래픽카드: 윈도우에서는 onnxruntime-directml(DirectML)로 RTX 등 GPU를 쓰고,
안 되면 CPU로 돌린다.
"""
from __future__ import annotations

import io
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps

MODEL_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
DET_FILE = "det_10g.onnx"
REC_FILE = "w600k_r50.onnx"

# ArcFace 112x112 기준 눈·코·입 위치
_ARCFACE_DST = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]],
    dtype=np.float32,
)


@dataclass
class Face:
    box: np.ndarray       # x1, y1, x2, y2 (원본 이미지 좌표)
    kps: np.ndarray       # 5x2 눈·코·입
    score: float
    emb: np.ndarray | None = None  # 512차원, 길이 1로 정규화

    @property
    def size(self) -> float:
        return float(min(self.box[2] - self.box[0], self.box[3] - self.box[1]))

    @property
    def cx(self) -> float:
        return float((self.box[0] + self.box[2]) / 2)


def ensure_models(model_dir: Path) -> Path:
    model_dir = Path(model_dir)
    if (model_dir / DET_FILE).exists() and (model_dir / REC_FILE).exists():
        return model_dir
    model_dir.mkdir(parents=True, exist_ok=True)
    print("얼굴 인식 모델 내려받는 중 (약 280MB, 처음 한 번만)...", flush=True)
    with urllib.request.urlopen(MODEL_URL, timeout=600) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            base = Path(name).name
            if base in (DET_FILE, REC_FILE):
                (model_dir / base).write_bytes(z.read(name))
    return model_dir


def _providers() -> list[str]:
    avail = ort.get_available_providers()
    order = ["CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"]
    return [p for p in order if p in avail] or avail


def load_image(path: Path, max_side: int = 2000) -> np.ndarray | None:
    """EXIF 회전을 반영한 BGR 이미지. 너무 크면 줄인다."""
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            if max(im.size) > max_side:
                im.thumbnail((max_side, max_side))
            return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)
    except Exception:
        return None


def _nms(dets: np.ndarray, thresh: float) -> list[int]:
    x1, y1, x2, y2, s = dets.T
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = s.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]]); yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]]); yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0, xx2 - xx1 + 1) * np.maximum(0, yy2 - yy1 + 1)
        ovr = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[np.where(ovr <= thresh)[0] + 1]
    return keep


class FaceEngine:
    def __init__(self, model_dir: Path, det_size: int = 640, cpu_only: bool = False):
        self.model_dir = ensure_models(model_dir)
        self._load(["CPUExecutionProvider"] if cpu_only else _providers())
        self.det_size = det_size
        self._centers: dict = {}

    def _load(self, prov: list[str]) -> None:
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self.det = ort.InferenceSession(str(self.model_dir / DET_FILE), opts, providers=prov)
        self.rec = ort.InferenceSession(str(self.model_dir / REC_FILE), opts, providers=prov)
        self.providers = self.det.get_providers()
        self._det_in = self.det.get_inputs()[0].name
        self._rec_in = self.rec.get_inputs()[0].name

    def _run(self, which: str, feeds: dict):
        """그래픽카드(DirectML 등)에서 실패하면 CPU로 바꿔 다시 실행."""
        try:
            return getattr(self, which).run(None, feeds)
        except Exception:
            if self.providers == ["CPUExecutionProvider"]:
                raise
            print("\n그래픽카드 실행에 실패해서 CPU로 바꿔요.", flush=True)
            self._load(["CPUExecutionProvider"])
            key = self._det_in if which == "det" else self._rec_in
            return getattr(self, which).run(None, {key: next(iter(feeds.values()))})

    # ------------------------------------------------------------ 얼굴 찾기
    def detect(self, img: np.ndarray, thresh: float = 0.5, min_size: int = 24) -> list[Face]:
        h, w = img.shape[:2]
        S = self.det_size
        scale = S / max(h, w)
        nh, nw = int(round(h * scale)), int(round(w * scale))
        canvas = np.zeros((S, S, 3), dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh))
        blob = cv2.dnn.blobFromImage(canvas, 1.0 / 128, (S, S), (127.5, 127.5, 127.5), swapRB=True)
        outs = self._run("det", {self._det_in: blob})
        boxes, kpss, scores = [], [], []
        for i, stride in enumerate((8, 16, 32)):
            sc = outs[i].reshape(-1)
            bb = outs[i + 3].reshape(-1, 4) * stride
            kp = outs[i + 6].reshape(-1, 10) * stride
            key = (S, stride)
            if key not in self._centers:
                fh = fw = S // stride
                c = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32).reshape(-1, 2) * stride
                self._centers[key] = np.repeat(c, 2, axis=0)  # 위치마다 anchor 2개
            c = self._centers[key]
            idx = np.where(sc >= thresh)[0]
            if not idx.size:
                continue
            cc = c[idx]
            b = np.stack([cc[:, 0] - bb[idx, 0], cc[:, 1] - bb[idx, 1],
                          cc[:, 0] + bb[idx, 2], cc[:, 1] + bb[idx, 3]], axis=1)
            k = np.empty((idx.size, 5, 2), dtype=np.float32)
            k[:, :, 0] = cc[:, :1] + kp[idx, 0::2]
            k[:, :, 1] = cc[:, 1:] + kp[idx, 1::2]
            boxes.append(b); kpss.append(k); scores.append(sc[idx])
        if not boxes:
            return []
        boxes = np.concatenate(boxes) / scale
        kpss = np.concatenate(kpss) / scale
        scores = np.concatenate(scores)
        keep = _nms(np.hstack([boxes, scores[:, None]]), 0.4)
        faces = [Face(boxes[i], kpss[i], float(scores[i])) for i in keep]
        return [f for f in faces if f.size >= min_size]

    # ------------------------------------------------------------ 특징 뽑기
    def embed(self, img: np.ndarray, faces: list[Face]) -> list[Face]:
        if not faces:
            return faces
        crops = []
        for f in faces:
            M, _ = cv2.estimateAffinePartial2D(f.kps.astype(np.float32), _ARCFACE_DST, method=cv2.LMEDS)
            crops.append(cv2.warpAffine(img, M, (112, 112), borderValue=0.0))
        blob = cv2.dnn.blobFromImages(crops, 1.0 / 127.5, (112, 112), (127.5, 127.5, 127.5), swapRB=True)
        embs = []
        for i in range(0, len(crops), 32):
            embs.append(self._run("rec", {self._rec_in: blob[i:i + 32]})[0])
        e = np.concatenate(embs)
        e /= np.linalg.norm(e, axis=1, keepdims=True) + 1e-9
        for f, v in zip(faces, e):
            f.emb = v.astype(np.float32)
        return faces

    def analyze(self, path: Path, min_size: int = 24) -> list[Face]:
        img = load_image(path)
        if img is None:
            return []
        return self.embed(img, self.detect(img, min_size=min_size))
