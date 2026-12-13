import base64, re, datetime, io
import cv2, numpy as np
from PIL import Image
_engine=None

def jpeg(im):
    if isinstance(im,np.ndarray):
        ok, buf=cv2.imencode('.jpg',im)
        if not ok: raise ValueError('JPEG encoding failed')
        return base64.b64encode(buf).decode()
    out=io.BytesIO(); im.save(out,format='JPEG',quality=95); return base64.b64encode(out.getvalue()).decode()

def parse_date(text):
    # Deliberately reject ambiguous numeric strings and manufacturing times.
    m=re.fullmatch(r'\s*(\d{1,2})[ -]+([A-Za-z]{3,9})[ ,.-]+(\d{4})\s*',text)
    try:
        if m:
            return datetime.datetime.strptime(f'{m[1]} {m[2][:3]} {m[3]}','%d %b %Y').date().isoformat()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}',text.strip()): return datetime.date.fromisoformat(text.strip()).isoformat()
    except ValueError: pass
    return None

def inspect(encoded, ask):
    global _engine
    if _engine is None:
        from paddleocr import PaddleOCR
        _engine=PaddleOCR(lang='en',device='cpu',use_doc_orientation_classify=False,use_doc_unwarping=False,use_textline_orientation=True,enable_mkldnn=False)
    img=cv2.imdecode(np.frombuffer(base64.b64decode(encoded),np.uint8),cv2.IMREAD_COLOR)
    h,w=img.shape[:2]; lines=[]; evidence=[]
    for result in _engine.predict(input=img):
        d=result.json['res']
        for text,poly in zip(d['rec_texts'],d['rec_polys']):
            lines.append(text)
            if len(evidence)>=4: continue
            normalized=re.sub('[^A-Z]','',text.upper())
            if not any(k in normalized for k in ('BESTIFUSEDBY','BESTBEFORE','BESTBY','USEBY','EXPIRATION','EXPIRY','SELLBY')): continue
            x,y,bw,bh=cv2.boundingRect(np.asarray(poly,dtype=np.int32)); pad=max(bh*4,int(w*.06))
            crop=img[max(0,y-pad):min(h,y+bh+pad),max(0,x-pad):min(w,x+bw+pad)]
            if not crop.size: continue
            gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
            gray=cv2.createCLAHE(clipLimit=3.,tileGridSize=(8,8)).apply(gray)
            enhanced=cv2.resize(gray,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
            connected=cv2.erode(enhanced,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(3,3)))
            candidates=[]
            for variant in (enhanced,connected):
                try:
                    raw=ask('Read the printed best-by date. Examine each digit carefully. Return the exact date as printed. Do not guess unreadable characters. Use ? for uncertain characters. Ignore manufacturing codes.',jpeg(variant))
                    candidates.append({'raw':raw,'date':parse_date(raw)})
                except Exception as e:
                    candidates.append({'raw':'','date':None,'error':str(e)})
            a,b=[c['date'] for c in candidates]
            evidence.append({'label':text,'candidates':candidates,'date':a if a and a==b else None,'crop':jpeg(crop)})
    return lines,evidence
