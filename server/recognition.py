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

MONTH = r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
DATE = re.compile(
    rf'(?<![\w/])(?:([0-9]{{4}})-(\d{{2}})-(\d{{2}})|(\d{{1,2}})/(\d{{1,2}})/(\d{{4}}|\d{{2}})|'
    rf'(\d{{1,2}})[ -]+({MONTH})[ ,.-]+(\d{{4}})|({MONTH})[ .-]+(\d{{1,2}})[ ,.-]+(\d{{4}}))(?![\w/])', re.I)
LABELS = {
    'best-by': ('BESTIFUSEDBY','BESTBEFORE','BESTBY'),
    'use-by': ('USEBY',), 'sell-by': ('SELLBY',),
    'expiration': ('EXPIRATION','EXPIRY','EXPIRES'),
    'packed-on': ('PACKED','PACKAGED','PACKDATE','PACKON','PKD','PKG','PACKING'), 'harvested': ('HARVEST',)
}
NON_EXPIRY = {'packed-on', 'harvested'}

def meanings(text):
    normalized = re.sub('[^A-Z]', '', text.upper())
    return {kind for kind, labels in LABELS.items() if any(label in normalized for label in labels)}

def parse_date(text):
    if not isinstance(text, str) or len(text)>200 or '?' in text:
        return None
    if len(meanings(text))>1 or re.search(r'\b(?:uncertain|unclear|maybe|possibly|illegible)\b', text, re.I):
        return None
    matches = list(DATE.finditer(text))
    if len(matches)!=1 or re.search(r'\d', DATE.sub('', text)):
        return None
    m = matches[0]
    try:
        if m[1]:
            return datetime.date.fromisoformat(m[0]).isoformat()
        if m[4]:
            year = int(m[6]) + (2000 if len(m[6])==2 else 0)
            return datetime.date(year, int(m[4]), int(m[5])).isoformat()
        return datetime.datetime.strptime(
            f'{m[7] or m[11]} {(m[8] or m[10])[:3]} {m[9] or m[12]}', '%d %b %Y'
        ).date().isoformat()
    except ValueError:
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
            kinds = meanings(text)
            if not kinds: continue
            kind = next(iter(kinds)) if len(kinds)==1 else 'unknown'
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
                    raw=ask(f'Read only the {kind} date beside its label. Examine each digit carefully. Return the exact date as printed. Do not guess unreadable characters. Use ? for uncertain characters. Ignore manufacturing codes.',jpeg(variant))
                    candidates.append({'raw':raw,'date':parse_date(raw)})
                except Exception as e:
                    candidates.append({'raw':'','date':None,'error':type(e).__name__})
            a,b=[c['date'] for c in candidates]
            agreed = a and a==b and kind!='unknown'
            for candidate in candidates:
                if meanings(candidate['raw']) - kinds:
                    agreed = False
            if re.search(r'\d', text) and parse_date(text)!=a:
                agreed = False
            evidence.append({'label':text,'dateType':kind,'candidates':candidates,'date':a if agreed else None,'crop':jpeg(crop)})
    # A crop may include the adjacent packed date. Distinct confirmed values
    # disambiguate separate labels even when OCR split the label and digits.
    if any(meanings(line) & NON_EXPIRY for line in lines):
        packed = [e['date'] for e in evidence if e['dateType'] in NON_EXPIRY]
        for ev in evidence:
            if ev['dateType'] not in NON_EXPIRY and not parse_date(ev['label']):
                if not packed or None in packed or ev['date'] in packed:
                    ev['date'] = None
    return lines,evidence
