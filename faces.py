"""Labels every video in the database: f=1 (a real person is on screen) or f=0 (faceless).

It looks at 3 real frames YouTube stores from inside each video (never the thumbnail),
plus frames from the channel's other videos, and combines:
  - how often a face shows up, and whether it is the SAME person coming back
  - whether that face is a frozen photo (still picture + AI voice = faceless)
  - what the frames look like overall (animation, screen recording, stock, talking head)
Only the 0/1 label is saved, never any face data. Uses no YouTube API quota.
Weights in face_model.json were trained on 252 hand-labelled channels.
"""
import json, os, re, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "docs", "data", "outliers.json")
MAX_MINUTES = 150   # stop here; the next run carries on with what's left
CONTEXT = 7         # other videos of the channel to look at
CHUNK = 60          # channels at a time


def get(url):
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            return urllib.request.urlopen(req, timeout=20).read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(1)
        except Exception:
            time.sleep(1)
    return None


def iou(a, b):
    w = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    h = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return w * h / (a[2] * a[3] + b[2] * b[3] - w * h + 1e-6)


def features(frames, S):
    """frames: list of (video number, frame number, faces, embedding); video 0 is the one judged.
    faces: list of [x, y, w, h, confidence]. S: how alike every pair of faces is, in frame order."""
    own = [f for f in frames if f[0] == 0]
    has = lambda fs: float(np.mean([any(q[4] > .7 for q in f[2]) for f in fs]))
    boxes = [((f[0], f[1]), q) for f in frames for q in f[2]]
    rec = vids = ownrec = still = size = 0.0
    if boxes:
        n = len(boxes)
        T = S > 0.42
        counts = [len({boxes[j][0] for j in range(n) if T[k, j]}) for k in range(n)]
        k = int(np.argmax(counts))
        mem = [j for j in range(n) if T[k, j]]
        where = {boxes[j][0] for j in mem}
        rec = counts[k] / len(frames)
        vids = len({w[0] for w in where}) / len({f[0] for f in frames})
        ownrec = sum(w[0] == 0 for w in where) / len(own)
        size = float(np.mean([boxes[j][1][3] / 270 for j in mem]))
        same = [S[a, b] > .93 and iou(boxes[a][1], boxes[b][1]) > .88 for a in mem for b in mem
                if a < b and boxes[a][0] != boxes[b][0] and boxes[a][0][0] == boxes[b][0][0]]
        still = float(np.mean(same)) if same else 0.0
    unit = lambda fs: (lambda v: v / np.linalg.norm(v))(np.mean([f[3] for f in fs], axis=0))
    head = np.array([has(own), has(frames), rec, vids, ownrec, still, size]) * [1, 1, 2, 2, 1, 2, 1]
    return np.concatenate([head, unit(own) * 3, unit(frames) * 3])


def main():
    import cv2, open_clip, torch
    from PIL import Image
    start = time.time()
    with open(DATA) as f:
        data = json.load(f)
    with open(os.path.join(ROOT, "face_model.json")) as f:
        model = json.load(f)
    weights, bias = np.array(model["w"]), model["b"]
    by = {}
    for v in data["videos"]:
        by.setdefault(v["cid"], []).append(v)
    todo = [c for c, vs in by.items() if any("f" not in v for v in vs)]
    print("channels to check:", len(todo))
    if not todo:
        return
    clip, _, prep = open_clip.create_model_and_transforms("ViT-B-32", pretrained="laion2b_s34b_b79k")
    clip.eval()
    det = cv2.FaceDetectorYN.create(os.path.join(ROOT, "yunet.onnx"), "", (480, 270), 0.6, 0.3, 50)
    rec = cv2.FaceRecognizerSF.create(os.path.join(ROOT, "sface.onnx"), "")

    def recent(cid):  # the channel's latest long videos, from its free feed
        b = get("https://www.youtube.com/feeds/videos.xml?playlist_id=UULF" + cid[2:])
        return re.findall(r"<yt:videoId>([^<]+)", b.decode()) if b else []

    def grab(vid):
        out = []
        for n in (1, 2, 3):
            b = get(f"https://i.ytimg.com/vi/{vid}/hq{n}.jpg")
            im = cv2.imdecode(np.frombuffer(b, np.uint8), 1) if b else None
            if im is not None and im.shape[0] == 360:
                im = im[45:315].copy()  # cut the black bars
            if im is not None:
                out.append((n, im))
        return out

    done = 0
    for i in range(0, len(todo), CHUNK):
        if time.time() - start > MAX_MINUTES * 60:
            print("Time is up; the rest continues next run.")
            break
        part = todo[i:i + CHUNK]
        with ThreadPoolExecutor(24) as ex:
            feeds = dict(zip(part, ex.map(recent, part)))
            pool = {}
            for c in part:
                new = [v["id"] for v in by[c] if "f" not in v]
                rest = [v["id"] for v in by[c] if "f" in v] + feeds[c]
                pool[c] = list(dict.fromkeys(new + rest))[:max(len(new), CONTEXT + 1)]
            need = [x for p in pool.values() for x in p]
            images = dict(zip(need, ex.map(grab, need)))
        info, batch, keys = {}, [], []
        for vid, ims in images.items():
            info[vid] = []
            for n, im in ims:
                det.setInputSize((im.shape[1], im.shape[0]))
                _, found = det.detect(im)
                found = found[:6] if found is not None else []
                vecs = [rec.feature(rec.alignCrop(im, q))[0].copy() for q in found]
                info[vid].append([n, [[float(z) for z in q[[0, 1, 2, 3, 14]]] for q in found], vecs, None])
                keys.append((vid, len(info[vid]) - 1))
                batch.append(prep(Image.fromarray(im[:, :, ::-1])))
        with torch.no_grad():
            for b in range(0, len(batch), 64):
                e = clip.encode_image(torch.stack(batch[b:b + 64]))
                e = (e / e.norm(dim=-1, keepdim=True)).numpy()
                for (vid, n), vec in zip(keys[b:b + 64], e):
                    info[vid][n][3] = vec
        for c in part:
            for v in by[c]:
                if "f" in v or not info.get(v["id"]):
                    continue
                order = [v["id"]] + [x for x in pool[c] if x != v["id"]][:CONTEXT]
                frames = [(k, n, fc, e) for k, x in enumerate(order) for n, fc, _, e in info[x]]
                vecs = [q for x in order for _, _, vs, _ in info[x] for q in vs]
                S = None
                if vecs:
                    A = np.array(vecs)
                    A /= np.linalg.norm(A, axis=1, keepdims=True)
                    S = A @ A.T
                v["_f"] = int(features(frames, S) @ weights + bias > 0)
                done += 1
        for c in part:  # only after the whole channel is judged
            for v in by[c]:
                if "_f" in v:
                    v["f"] = v.pop("_f")
        with open(DATA, "w") as f:
            json.dump(data, f, separators=(",", ":"))
        print(f"{i + len(part)}/{len(todo)} channels, {done} videos, {time.time() - start:.0f}s", flush=True)
    vs = data["videos"]
    print(json.dumps({"with_face": sum(v.get("f") == 1 for v in vs), "faceless": sum(v.get("f") == 0 for v in vs),
                      "not_checked": sum("f" not in v for v in vs)}))


if __name__ == "__main__":
    main()
