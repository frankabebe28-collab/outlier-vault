import json,os,re,random,urllib.request,urllib.parse,urllib.error,time
from concurrent.futures import ThreadPoolExecutor as T
import numpy as np, cv2
KEY=os.environ["YT_API_KEY"]
db=json.load(open("docs/data/outliers.json"))["videos"]
os.makedirs("t/out",exist_ok=True)
def get(u,n=2):
    for i in range(n):
        try:
            return urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":"Mozilla/5.0","Accept-Language":"en"}),timeout=20).read()
        except urllib.error.HTTPError as e:
            if e.code==404:return None
            time.sleep(1)
        except Exception: time.sleep(1)
def api(ep,**p):
    p["key"]=KEY
    b=get("https://www.googleapis.com/youtube/v3/"+ep+"?"+urllib.parse.urlencode(p)); return json.loads(b) if b else {}
cids=sorted({v["cid"] for v in db}); ids=[v["id"] for v in db]
ch={};vm={}
for i in range(0,len(cids),50):
    for it in api("channels",part="snippet",id=",".join(cids[i:i+50]),maxResults=50).get("items",[]):
        s=it["snippet"]; ch[it["id"]]={"country":s.get("country"),"lang":s.get("defaultLanguage")}
for i in range(0,len(ids),50):
    for it in api("videos",part="snippet",id=",".join(ids[i:i+50]),maxResults=50).get("items",[]):
        s=it["snippet"]; vm[it["id"]]={"al":s.get("defaultAudioLanguage"),"l":s.get("defaultLanguage")}
json.dump({"ch":ch,"v":vm},open("t/out/meta.json","w"))
print("meta",len(ch),len(vm))
for v in db[:3]:
    for n in("hq1","maxres1","sd1"):
        b=get(f"https://i.ytimg.com/vi/{v['id']}/{n}.jpg",1); print(v["id"],n,len(b) if b else None)
random.seed(7); by={}
for v in db: by.setdefault(v["cid"],[]).append(v)
sc=random.sample(sorted(by),260)
def feed(c):
    b=get("https://www.youtube.com/feeds/videos.xml?playlist_id=UULF"+c[2:],2)
    return re.findall(r"<yt:videoId>([^<]+)",b.decode()) if b else []
def frames(i):
    o=[]
    for n in(1,2,3):
        b=get(f"https://i.ytimg.com/vi/{i}/hq{n}.jpg")
        im=cv2.imdecode(np.frombuffer(b,np.uint8),1) if b else None
        if im is not None and im.shape[0]==360: im=im[45:315].copy()
        o.append(im)
    return o
t0=time.time()
with T(24) as ex:
    feeds=dict(zip(sc,ex.map(feed,sc)))
    plan={}
    for c in sc:
        main=random.choice(by[c])["id"]; oth=[v["id"] for v in by[c] if v["id"]!=main]+[x for x in feeds[c] if x!=main]
        plan[c]=[main]+list(dict.fromkeys(oth))[:7]
    allv=[x for p in plan.values() for x in p]
    fr=dict(zip(allv,ex.map(frames,allv)))
print("feeds ok",sum(bool(f) for f in feeds.values()),"vids",len(allv),"dl s",time.time()-t0,"missing",sum(im is None for f in fr.values() for im in f))
import torch,open_clip
from PIL import Image
m,_,pre=open_clip.create_model_and_transforms("ViT-B-32",pretrained="laion2b_s34b_b79k"); m.eval()
det=cv2.FaceDetectorYN.create("t/yunet.onnx","",(480,270),0.6,0.3,50); rec=cv2.FaceRecognizerSF.create("t/sface.onnx","")
meta=[];E=[];SIM=[]
t0=time.time()
for c in sc:
    F=[];FI=[]
    for k,x in enumerate(plan[c]):
        for j,im in enumerate(fr[x]):
            if im is None: continue
            det.setInputSize((im.shape[1],im.shape[0])); _,fs=det.detect(im)
            fl=[]
            for f in (fs if fs is not None else [])[:6]:
                fl.append([round(float(q),2) for q in f[[0,1,2,3,14]]]); F.append(rec.feature(rec.alignCrop(im,f))[0]); FI.append([k,j])
            meta.append([c,x,k,j,im.shape[1],im.shape[0],fl]); E.append(pre(Image.fromarray(im[:,:,::-1])))
    # keep only how alike the faces are to each other, never the face data itself
    if F:
        A=np.array(F); A/=np.linalg.norm(A,axis=1,keepdims=True); SIM.append([c,FI,(A@A.T).round(2).tolist()])
print("faces s",time.time()-t0,len(meta)); t0=time.time()
with torch.no_grad():
    em=torch.cat([m.encode_image(torch.stack(E[i:i+64])) for i in range(0,len(E),64)])
em=(em/em.norm(dim=-1,keepdim=True)).numpy()
print("clip s",time.time()-t0,em.shape)
np.savez_compressed("t/out/feat.npz",em=em.astype("float16")); json.dump({"meta":meta,"sc":sc,"plan":plan,"sim":SIM},open("t/out/meta2.json","w"))
W,H=176,99
for s in range(0,len(sc),18):
    sh=np.full((18*(H+4),30+W*9+16,3),255,np.uint8)
    for r,c in enumerate(sc[s:s+18]):
        y=r*(H+4); cv2.putText(sh,str(s+r),(0,y+50),0,.45,(0,0,255),1)
        cells=[(plan[c][0],j) for j in range(3)]+[(x,1) for x in plan[c][1:7]]
        for q,(x,j) in enumerate(cells):
            im=fr[x][j]
            if im is not None:
                X=30+q*W+(12 if q>2 else 0); sh[y:y+H,X:X+W]=cv2.resize(im,(W,H),interpolation=3)
    cv2.imwrite(f"t/out/s{s//18:02d}.jpg",sh,[1,80])
