# -*- coding: utf-8 -*-
"""核心逻辑：扫描分组、完全相同、相似照片、安全移动与恢复。不依赖任何界面库。"""
import io
import os
import json
import time
import shutil
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image, ImageOps, ImageDraw, ImageFile

ImageFile.LOAD_TRUNCATED_IMAGES = True
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pillow_heif = None
try:
    import rawpy
except Exception:
    rawpy = None
try:
    import cv2
except Exception:
    cv2 = None

IMG = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
RAW = {".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2", ".pef", ".srw"}
VID = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".mts", ".m2ts", ".3gp", ".wmv"}
SIDE = {".aae", ".xmp", ".thm"}
MEDIA = IMG | RAW | VID
ALIAS = {".jpeg": ".jpg", ".tif": ".tiff", ".heif": ".heic"}
REJECT = "不要"
LEVELS = [(4, 16), (8, 28), (12, 40)]        # (dHash 汉明距离上限, 缩略图平均差上限)
POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)
COPY_WORDS = ("副本", "复制", "copy", "_dup")


class Cancelled(Exception):
    pass


def capabilities():
    return {"heic": pillow_heif is not None, "raw": rawpy is not None, "video": cv2 is not None}


def ext_of(p):
    e = os.path.splitext(p)[1].lower()
    return ALIAS.get(e, e)


# ---------------------------------------------------------------- 扫描与分组
class Group:
    """一个“整体”：Live Photo（HEIC+MOV）、RAW+JPG、或单个文件，加上附属文件。"""

    def __init__(self, root, key, files):
        self.root, self.key = root, key
        self.files = sorted(files)
        ext = lambda f: os.path.splitext(f)[1].lower()
        self.media = [f for f in self.files if ext(f) in MEDIA]
        imgs = [f for f in self.media if ext(f) in IMG]
        raws = [f for f in self.media if ext(f) in RAW]
        vids = [f for f in self.media if ext(f) in VID]
        self.still = (imgs or raws or [None])[0]
        self.video = vids[0] if vids else None
        if self.still and self.video:
            self.label = "LIVE"
        elif self.video:
            self.label = "视频"
        elif raws and imgs:
            self.label = "RAW+" + ext(imgs[0])[1:].upper()
        elif raws:
            self.label = "RAW"
        else:
            self.label = ext(self.still)[1:].upper()
        self.main = self.still or self.video
        self.name = os.path.basename(self.main)
        try:
            self.mtime = os.path.getmtime(self.main)
        except OSError:
            self.mtime = 0
        self.size = 0
        for f in self.files:
            try:
                self.size += os.path.getsize(f)
            except OSError:
                pass
        self.pix = 0
        self.gid = None
        self.cluster = None
        self.ref = False
        self.done = False
        self.rec = False


def scan(root):
    root = os.path.normpath(root)
    media, side = {}, {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d != REJECT and not d.startswith((".", "$"))
                 and d != "System Volume Information"
                 and not d.lower().endswith((".photoslibrary", ".photolibrary"))]
        for f in fn:
            if f.startswith("."):
                continue
            stem, ext = os.path.splitext(f)
            ext = ext.lower()
            key = os.path.relpath(os.path.join(dp, stem.lower()), root)
            full = os.path.join(dp, f)
            if os.path.islink(full):
                continue
            if ext in MEDIA:
                media.setdefault(key, []).append(full)
            elif ext in SIDE:
                side.setdefault(key, []).append(full)
    groups = [Group(root, k, v + side.get(k, [])) for k, v in media.items()]
    groups.sort(key=lambda g: g.key.lower())
    return groups


# ---------------------------------------------------------------- 安全移动 / 恢复
def _unique(dst):
    if not os.path.exists(dst):
        return dst
    base, ext = os.path.splitext(dst)
    n = 1
    while os.path.exists("%s_dup%d%s" % (base, n, ext)):
        n += 1
    return "%s_dup%d%s" % (base, n, ext)


def safe_move(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    dst = _unique(dst)
    for _ in range(10):
        try:
            shutil.move(src, dst)
            return dst
        except PermissionError:
            time.sleep(0.15)
    shutil.move(src, dst)
    return dst


def restore(moves):
    for src, dst in reversed(moves):
        os.makedirs(os.path.dirname(src), exist_ok=True)
        shutil.move(dst, _unique(src))


def move_group(g):
    """把整组文件移入 <根目录>/不要，保留相对路径。失败会自动回滚。"""
    reject = os.path.join(g.root, REJECT)
    moves = []
    root = os.path.realpath(g.root)
    try:
        for src in g.files:
            dst = os.path.join(reject, os.path.relpath(src, g.root))
            if os.path.commonpath([root, os.path.realpath(dst)]) != root or os.path.islink(src):
                raise ValueError("拒绝通过符号链接移动文件")
            # A reject subfolder may be a symlink even if its destination remains in the root.
            parent = os.path.dirname(dst)
            while parent != g.root and os.path.commonpath([g.root, parent]) == g.root:
                if os.path.islink(parent):
                    raise ValueError("拒绝通过符号链接移动文件")
                parent = os.path.dirname(parent)
            moves.append((src, safe_move(src, dst)))
    except Exception:
        restore(moves)
        raise
    return moves




# ---------------------------------------------------------------- 图片读取
_raw_sem = threading.Semaphore(2)


def _load_raw(path):
    if rawpy is None:
        raise RuntimeError("未安装 rawpy")
    with _raw_sem, rawpy.imread(path) as raw:
        try:
            th = raw.extract_thumb()
            if th.format == rawpy.ThumbFormat.JPEG:
                im = Image.open(io.BytesIO(th.data))
                im.load()
                return ImageOps.exif_transpose(im)
            if th.format == rawpy.ThumbFormat.BITMAP:
                return Image.fromarray(th.data)
        except Exception:
            pass
        return Image.fromarray(raw.postprocess(half_size=True, use_camera_wb=True))


def video_frame(path):
    if cv2 is None:
        raise RuntimeError("未安装 opencv")
    cap = cv2.VideoCapture(path)
    try:
        ok, fr = cap.read()
    finally:
        cap.release()
    if not ok:
        raise RuntimeError("无法读取视频")
    return Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))


def load_small(path, side):
    """返回 (不超过 side 像素的 RGB 图, 原图像素数)。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in RAW:
        img = _load_raw(path)
        pix = img.width * img.height
    elif ext in VID:
        img = video_frame(path)
        pix = img.width * img.height
    else:
        with Image.open(path) as im:
            pix = im.width * im.height
            try:
                im.draft("RGB", (side, side))
            except Exception:
                pass
            im.load()
            img = ImageOps.exif_transpose(im)
    img.thumbnail((side, side))
    return img.convert("RGB"), pix


def placeholder(video=False):
    im = Image.new("RGB", (480, 320), (44, 44, 48))
    d = ImageDraw.Draw(im)
    if video:
        d.polygon([(210, 110), (210, 210), (290, 160)], fill=(200, 200, 205))
    else:
        d.line([(210, 110), (270, 210)], fill=(200, 200, 205), width=6)
        d.line([(270, 110), (210, 210)], fill=(200, 200, 205), width=6)
    return im


def jpeg_bytes(path, side, quality=84):
    try:
        img, _ = load_small(path, side)
    except Exception:
        img = placeholder(os.path.splitext(path)[1].lower() in VID)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


# ---------------------------------------------------------------- 完全相同
def _hash_files(files, upd):
    def h(f):
        d = hashlib.blake2b(digest_size=20)
        with open(f, "rb") as fp:
            while True:
                b = fp.read(4 << 20)
                if not b:
                    break
                d.update(b)
        return f, d.hexdigest()

    out = {}
    ex = ThreadPoolExecutor(4)
    try:
        futs = [ex.submit(h, f) for f in files]
        for k, fu in enumerate(futs):
            try:
                f, hx = fu.result()
                out[f] = hx
            except Exception:
                pass
            upd(k + 1, len(futs), "正在比对文件内容  %d / %d" % (k + 1, len(futs)))
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return out


def _sizes(groups):
    d = {}
    for g in groups:
        for f in g.media:
            try:
                d.setdefault(os.path.getsize(f), []).append(f)
            except OSError:
                pass
    return d


def find_exact(ga, gr, upd):
    """gr 为空：A 内部互相比；否则找 A 里与 gr（多个参照文件夹合并）完全相同的。"""
    upd(0, 1, "正在统计文件大小…")
    sa = _sizes(ga)
    if gr:
        sr = _sizes(gr)
        cand = [f for s in set(sa) & set(sr) for f in sa[s] + sr[s]]
    else:
        cand = [f for l in sa.values() if len(l) > 1 for f in l]
    hashes = _hash_files(cand, upd)

    def sig(g):
        hs = []
        for f in g.media:
            if f not in hashes:
                return None
            hs.append((ext_of(f), hashes[f]))
        return tuple(sorted(hs)) if hs else None

    amap, rmap = {}, {}
    for g in ga:
        s = sig(g)
        if s:
            amap.setdefault(s, []).append(g)
    if gr:
        for g in gr:
            s = sig(g)
            if s:
                rmap.setdefault(s, []).append(g)
        out = [{"a": amap[s], "ref": rmap[s]} for s in amap if s in rmap]
    else:
        out = [{"a": v, "ref": []} for v in amap.values() if len(v) > 1]
    out.sort(key=lambda c: c["a"][0].key.lower())
    return out


def keeper_key(g):
    """完全相同的组里，优先保留：名字不像“副本”、修改时间早、路径浅的。"""
    low = g.name.lower()
    return (any(w in low for w in COPY_WORDS) or low.rstrip(".").endswith(")"), g.mtime,
            g.main.count(os.sep), len(g.main))


# ---------------------------------------------------------------- 相似照片
def _feats(groups, cache, upd, base, total, label):
    items = [g for g in groups if g.still]

    def work(g):
        p = g.still
        try:
            st = os.stat(p)
            key = os.path.normcase(os.path.abspath(p))
            c = cache.get(key)
            if c and c[0] == st.st_mtime and c[1] == st.st_size:
                return g, key, c
            img, pix = load_small(p, 256)
            gray = img.convert("L")
            d = np.asarray(gray.resize((9, 8), Image.LANCZOS), dtype=np.int16)
            hv = int.from_bytes(np.packbits((d[:, 1:] > d[:, :-1]).flatten()).tobytes(), "big")
            th = np.asarray(gray.resize((16, 16), Image.BILINEAR), dtype=np.uint8).tobytes().hex()
            return g, key, [st.st_mtime, st.st_size, hv, th, pix, round(img.width / img.height, 3)]
        except Exception:
            return g, None, None

    ok = []
    ex = ThreadPoolExecutor(4)
    try:
        futs = [ex.submit(work, g) for g in items]
        for k, fu in enumerate(futs):
            g, key, c = fu.result()
            if c is not None:
                cache[key] = c
                g.pix = c[4]
                ok.append((g, c))
            upd(base + k + 1, total, "正在分析%s照片  %d / %d" % (label, k + 1, len(futs)))
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return ok


def _arrays(ok):
    H = np.array([c[2] for _, c in ok], dtype=np.uint64)
    T = np.array([np.frombuffer(bytes.fromhex(c[3]), dtype=np.uint8) for _, c in ok], dtype=np.int16)
    R = np.array([c[5] for _, c in ok], dtype=np.float64)
    return H, T, R


def find_similar(ga, gr, cache_path, level, upd):
    """gr 为空：A 内部互相找相似；否则找 A 里与 gr 相似的（A–参照 配对）。"""
    hthr, mthr = LEVELS[level]
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    na_all = sum(1 for g in ga if g.still)
    total = na_all + sum(1 for g in gr if g.still)
    ok_a = _feats(ga, cache, upd, 0, total, "")
    ok_r = _feats(gr, cache, upd, na_all, total, "参照文件夹的") if gr else []
    try:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    except Exception:
        pass
    na, nr = len(ok_a), len(ok_r)
    if na == 0 or (gr and nr == 0) or (not gr and na < 2):
        return []
    HA, TA, RA = _arrays(ok_a)
    HR, TR, RR = _arrays(ok_r) if gr else (HA, TA, RA)
    parent = list(range(na + nr))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(na if gr else na - 1):
        if i % 50 == 0:
            upd(i, na, "正在查找相似照片  %d / %d" % (i, na))
        off = 0 if gr else i + 1
        x = HR[off:] ^ HA[i]
        dist = POP[x.view(np.uint8).reshape(-1, 8)].sum(axis=1)
        for j in np.nonzero(dist <= hthr)[0]:
            j = int(j) + off
            if abs(RA[i] - RR[j]) / max(RA[i], RR[j]) > 0.06:
                continue
            if np.abs(TA[i] - TR[j]).mean() > mthr:
                continue
            a, b = find(i), find(na + j if gr else j)
            if a != b:
                parent[b] = a

    comps = {}
    for i in range(na):
        comps.setdefault(find(i), {"a": [], "ref": []})["a"].append(ok_a[i][0])
    for j in range(nr):
        r = find(na + j)
        if r in comps:
            comps[r]["ref"].append(ok_r[j][0])
    out = [c for c in comps.values() if (len(c["a"]) >= 2 if not gr else (c["a"] and c["ref"]))]
    for c in out:
        c["a"].sort(key=lambda g: g.key.lower())
    out.sort(key=lambda c: c["a"][0].key.lower())
    return out


# ---------------------------------------------------------------- 相似视频
VSAMPLES = 9
VFRAC = [(i + 1) / (VSAMPLES + 1) for i in range(VSAMPLES)]


def _strip_borders(gray):
    """去掉上下/左右的黑边（或白边）。允许边上有少量水印文字（亮像素 ≤10%）。"""
    def border(vals):                      # vals: (n, m) —— 每行/每列的像素
        return (np.percentile(vals, 90, axis=1) < 30) | (np.percentile(vals, 10, axis=1) > 225)
    rows = np.where(~border(gray))[0]
    if len(rows) < gray.shape[0] * 0.3:
        return gray
    g = gray[rows[0]:rows[-1] + 1]
    cols = np.where(~border(g.T))[0]
    if len(cols) < g.shape[1] * 0.3:
        return g
    return g[:, cols[0]:cols[-1] + 1]


def video_fingerprint(path):
    """在 9 个固定位置各取一帧，算 dHash + 16x16 缩略图。与分辨率、码率、格式无关。"""
    if cv2 is None:
        raise RuntimeError("未安装 opencv")
    cap = cv2.VideoCapture(path)
    try:
        n, fps = cap.get(cv2.CAP_PROP_FRAME_COUNT), cap.get(cv2.CAP_PROP_FPS)
        if not n or n < 2 or not fps or fps < 1 or fps > 240:
            raise RuntimeError("无法读取视频信息")
        hs, ths, ratios, res = [], [], [], None
        for f in VFRAC:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * f))
            ok, fr = cap.read()
            if not ok or fr is None:
                hs.append(None)
                ths.append(None)
                continue
            if res is None:
                res = (fr.shape[1], fr.shape[0])
            gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
            if gray.shape[1] > 320:        # 先缩小：更快，指纹本来也只需要缩略图
                gray = cv2.resize(gray, (320, max(1, int(gray.shape[0] * 320 / gray.shape[1]))), interpolation=cv2.INTER_AREA)
            g = _strip_borders(gray)
            d = cv2.resize(g, (9, 8), interpolation=cv2.INTER_AREA).astype(np.int16)
            hs.append(int.from_bytes(np.packbits((d[:, 1:] > d[:, :-1]).flatten()).tobytes(), "big"))
            ths.append(cv2.resize(g, (16, 16), interpolation=cv2.INTER_AREA).tobytes().hex())
            ratios.append(g.shape[1] / g.shape[0])
        if sum(h is not None for h in hs) < 5:
            raise RuntimeError("可用画面太少")
        return {"dur": round(n / fps, 2), "ratio": round(float(np.median(ratios)), 3),
                "w": res[0], "h": res[1], "h9": hs, "t9": ths}
    finally:
        cap.release()


def _vsim(H1, V1, T1, Hs, Vs, Ts, hthr, mthr):
    """一个视频 vs 一批候选：至少 5 个可比画面，其中 70% 以上匹配才算同一个视频。"""
    x = Hs ^ H1
    dist = POP[x.view(np.uint8).reshape(-1, VSAMPLES, 8)].sum(axis=2)
    valid = Vs & V1
    mad = np.abs(Ts - T1).mean(axis=2)
    good = valid & (dist <= hthr) & (mad <= mthr)
    nv = valid.sum(axis=1)
    return (nv >= 5) & (good.sum(axis=1) >= np.ceil(nv * 0.7))


def find_similar_video(ga, gr, cache_path, level, upd):
    """纯视频文件（不含 Live）的相似查找。gr 为空：A 内部互相找；否则找 A 里与 gr 相似的。"""
    hthr, mthr = LEVELS[level]
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    ia = [g for g in ga if g.video and not g.still]
    ir = [g for g in gr if g.video and not g.still]
    total = len(ia) + len(ir)

    def work(g):
        try:
            st = os.stat(g.video)
            key = "v|" + os.path.normcase(os.path.abspath(g.video))
            c = cache.get(key)
            if c and c[0] == st.st_mtime and c[1] == st.st_size:
                return g, key, c
            return g, key, [st.st_mtime, st.st_size, video_fingerprint(g.video)]
        except Exception:
            return g, None, None

    def collect(items, base, label):
        ok = []
        ex = ThreadPoolExecutor(4)
        try:
            futs = [ex.submit(work, g) for g in items]
            for k, fu in enumerate(futs):
                g, key, c = fu.result()
                if c is not None:
                    cache[key] = c
                    fp = c[2]
                    g.pix, g.dur, g.res = fp["w"] * fp["h"], fp["dur"], "%d×%d" % (fp["w"], fp["h"])
                    ok.append((g, fp))
                upd(base + k + 1, total, "正在分析%s视频  %d / %d" % (label, k + 1, len(futs)))
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        return ok

    ok_a = collect(ia, 0, "")
    ok_r = collect(ir, len(ia), "参照文件夹的") if gr else []
    try:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    except Exception:
        pass
    na, nr = len(ok_a), len(ok_r)
    if na == 0 or (gr and nr == 0) or (not gr and na < 2):
        return []

    def arrays(ok):
        H = np.array([[x or 0 for x in fp["h9"]] for _, fp in ok], dtype=np.uint64)
        V = np.array([[x is not None for x in fp["h9"]] for _, fp in ok], dtype=bool)
        T = np.array([[np.frombuffer(bytes.fromhex(x), dtype=np.uint8) if x else np.zeros(256, np.uint8)
                       for x in fp["t9"]] for _, fp in ok], dtype=np.int16)
        D = np.array([fp["dur"] for _, fp in ok])
        R = np.array([fp["ratio"] for _, fp in ok])
        return H, V, T, D, R

    HA, VA, TA, DA, RA = arrays(ok_a)
    HR, VR, TR, DR, RR = arrays(ok_r) if gr else (HA, VA, TA, DA, RA)
    parent = list(range(na + nr))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(na if gr else na - 1):
        if i % 20 == 0:
            upd(i, na, "正在比对相似视频  %d / %d" % (i, na))
        off = 0 if gr else i + 1
        cand = np.nonzero((np.abs(DR[off:] - DA[i]) <= np.maximum(1.0, 0.03 * np.maximum(DR[off:], DA[i])))
                          & (np.abs(RR[off:] - RA[i]) / np.maximum(RR[off:], RA[i]) <= 0.08))[0] + off
        if not len(cand):
            continue
        hit = _vsim(HA[i], VA[i], TA[i], HR[cand], VR[cand], TR[cand], hthr, mthr)
        for j in cand[hit]:
            j = int(j)
            a, b = find(i), find(na + j if gr else j)
            if a != b:
                parent[b] = a

    comps = {}
    for i in range(na):
        comps.setdefault(find(i), {"a": [], "ref": []})["a"].append(ok_a[i][0])
    for j in range(nr):
        r = find(na + j)
        if r in comps:
            comps[r]["ref"].append(ok_r[j][0])
    out = [c for c in comps.values() if (len(c["a"]) >= 2 if not gr else (c["a"] and c["ref"]))]
    for c in out:
        c["a"].sort(key=lambda g: g.key.lower())
    out.sort(key=lambda c: c["a"][0].key.lower())
    return out
