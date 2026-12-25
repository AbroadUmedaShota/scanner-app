"""Fixed-size portrait duplex correction, 300 dpi. No device access."""
import struct,zlib
from time import perf_counter as now
import cv2 as cv
import numpy as np
from finish import detect,warm_print
cv.setNumThreads(1)
cv.ocl.setUseOpenCL(False)
SIZE=np.array([1652,2484])
def unpack(b):
    magic,count,off,head,w,h,planes,bpp,typ,size,xppm,yppm=struct.unpack_from('<2sI4xIIiiHHIIii',b)
    if (magic,count,off,head,planes,bpp,typ)!=(b'BM',len(b),54,40,1,24,0):
        raise ValueError('unexpected RGB header')
    if (w,abs(h))!=(3744,5344) or max(abs(xppm-11811),abs(yppm-11811))>2 or len(b)!=54+abs(h)*w*3:
        raise ValueError('expected overscan 3744x5344 RGB 300 dpi')
    view=np.frombuffer(b,dtype=np.uint8,offset=54).reshape(abs(h),w,3)
    return view[::-1] if h>0 else view

def score(img,start,end,trim=.09):
 h,w=img.shape
 small=cv.resize(img,(850,round(h*850/w)),interpolation=cv.INTER_AREA)
 h,w=small.shape
 part=small[round(start*h):round(end*h),round(w*trim):round(w*(1-trim))]
 # Adaptive foreground selection from dark parts; no OCR.
 diff=cv.GaussianBlur(part,(0,0),4).astype('f')-part
 yy,xx=np.where((part<175)&(diff>30))
 if len(yy)<500:return None
 y=yy.astype(float)-part.shape[0]/2
 x=xx.astype(float)+100
 def at(t):
  z=x+y*np.tan(np.deg2rad(t))
  k=z.astype(int);eps=z-k
  pr=np.bincount(k,1-eps,minlength=1150)+np.bincount(k+1,eps,minlength=1150)
  smooth=cv.GaussianBlur(pr.reshape(1,-1),(17,1),2)
  return float((smooth*smooth).sum())
 positions=np.arange(-2.5,2.52,.10)
 vals=np.array([at(t) for t in positions]);p=positions[vals.argmax()]
 fine=np.arange(p-.09,p+.095,.01);fs=[at(t) for t in fine]
 return [round(float(fine[np.argmax(fs)]),2),round(float(max(fs)/np.median(vals)),3),len(yy)]

def independent(g):
 # Measure column alignment at text scales in Fourier space, with continuous shifts and no pixel voting.
 h,w=g.shape
 a=g[round(h*.18):round(h*.91),round(w*.10):round(w*.90)]
 hh,ww=a.shape
 ink=np.clip((190-a.astype('f'))/110,0,1)
 if ink.mean()<.002:return None
 ink*=np.hanning(ww)[None,:]**.18
 profiles=cv.resize(ink,(ww,96),interpolation=cv.INTER_AREA)
 freqs=np.arange(7,62)
 F=np.fft.rfft(profiles,axis=1)[:,freqs]
 phase=-2j*np.pi*np.outer((np.arange(96)-47.5)*(hh/96),freqs/ww)
 def optimum(angles):
  aligned=np.exp(phase[None]*np.tan(np.radians(angles))[:,None,None])
  energy=(abs((aligned*F).sum(axis=1))**2).sum(axis=1)
  return angles[energy.argmax()],round(float(energy.max()/np.median(energy)),3)
 angle,ratio=optimum(np.arange(-2.5,2.51,.1))
 final,_=optimum(np.arange(angle-.10,angle+.101,.005))
 return [round(float(final),3),ratio]

def rule_angle(g):
    # A table has widely separated horizontal rules. Do not average local drawing lines into text.
    roi=g[100:-100,100:-100]
    def segments(p,cut):
        ls=cv.createLineSegmentDetector(cv.LSD_REFINE_STD).detect(p)[0]
        if ls is None:return [],[]
        a,b,c,f=ls.reshape(-1,4).T
        deg=(np.degrees(np.arctan2(f-b,c-a))+90)%180-90
        ok=(np.abs(deg)<4)&(np.abs(c-a)>cut)
        return deg[ok],((b+f)/2)[ok]
    angles,ys=segments(cv.resize(roi,None,fx=.4,fy=.4,interpolation=cv.INTER_AREA),60)
    if len(angles)<2 or np.ptp(ys)<roi.shape[0]*.18:return None
    angles,ys=segments(roi,200)
    if len(angles)<3 or np.ptp(ys)<roi.shape[0]*.5:return None
    return round(float(np.median(angles)),3)

def illustration_axis(g):
    """Use long, separated, parallel baselines, never an isolated sloping side of a figure."""
    roi=g[140:-140,140:-140]
    h,w=roi.shape
    lines=cv.createLineSegmentDetector(cv.LSD_REFINE_STD).detect(roi)[0]
    if lines is None:return None
    a,b,x,y=lines.reshape(-1,4).T
    slopes=(np.degrees(np.arctan2(y-b,x-a))+90)%180-90
    lengths=abs(x-a)
    keep=(lengths>=w*.20)&(abs(slopes)<2.4)
    if keep.sum()<2:return None
    slopes=slopes[keep]
    centers=((y+b)/2)[keep]
    lengths=lengths[keep]
    indexed=np.argsort(-lengths)
    for i in indexed:
        select=abs(slopes-slopes[i])<=.17
        if (np.ptp(centers[select])>=h*.075 and lengths[select].sum()>=lengths.sum()*.64
            and lengths[select].sum()>=w*.65):
            return round(float(np.median(slopes[select])),3)
    return None

def png_gray(c):
    # The previous projection was calculated on the truncated grey PNG, not rounded BGR.
    return cv.transform(c.astype('f'),np.float32([[3737,19234,9797]])/32768).astype('uint8')

def standard(quad,edge):
    W,H=map(int,SIZE)
    dst=np.float32([[-.5,-.5],[W-.5,-.5],[W-.5,H-.5],[-.5,H-.5]])
    M=cv.getPerspectiveTransform(quad,dst)
    pts=cv.perspectiveTransform(edge.astype('f'),M).reshape(-1,2)
    low,high=pts.min(0),pts.max(0)
    target=np.array((W,H),float)
    if np.max(np.maximum(-low,high-target+1))>15: raise ValueError('border outlier')
    gain=(target-3)/(high-low)
    shift=1-gain*low
    return np.array([[gain[0],0,shift[0]],[0,gain[1],shift[1]],[0,0,1.]])@M

def fit(img,edge,angle):
    mat=cv.getRotationMatrix2D((img.shape[1]/2,img.shape[0]/2),angle,1)
    xy=cv.transform(edge.astype('f'),mat).reshape(-1,2)
    scale=min(1.,min((SIZE-3)/np.ptp(xy,axis=0)))
    if scale<=.94:raise ValueError('scale out of range')
    mat*=scale
    mat[:,2]+=(SIZE-1-scale*(xy.max(0)+xy.min(0)))/2
    return mat,float(scale)

def transform_pts(edge,m):
    fn=cv.transform if len(m)==2 else cv.perspectiveTransform
    return fn(edge.astype('f'),m).reshape(-1,2)

def apply(crop,mask,mat):
    masked=cv.copyTo(crop,mask,np.full_like(crop,255))
    warp=cv.warpAffine if len(mat)==2 else cv.warpPerspective
    img=warp(masked,mat,tuple(map(int,SIZE)),flags=cv.INTER_LINEAR,borderValue=(255,255,255))
    return warm_print(img)

def correct(b):
    t=now()
    a=unpack(b)
    crop,mask,quad,info=detect(a)
    dims=np.array(info['side_px']).reshape(2,2).mean(0)
    if np.max(np.abs(dims/SIZE-1))>.025:raise ValueError('different size: retain original, check paper')
    pad=(crop.shape[1]-info['box_xywh'][2])//2
    edge=max(cv.findContours(mask,cv.RETR_EXTERNAL,cv.CHAIN_APPROX_NONE)[0],key=cv.contourArea)
    M=standard(quad,edge)
    t1=now()
    g=png_gray(crop)
    s=score(g,.16,.88)
    t2=now()
    horizontal=None
    method='columns'
    if s is None or s[1]<1.055:
        # Preserve the existing paper-edge correction on sparse and low-signal pages.
        mat,scale,angle=M,1.,None
        method='paper_edges'
    elif abs(s[0])>=2.5:
        # Projection on an illustration can track a sloping line rather than a column.
        # Never rotate using a boundary peak. Prefer separated parallel rules.
        horizontal=illustration_axis(g)
        paper=np.degrees(np.arctan2(*(quad[1]-quad[0])[::-1]))
        if horizontal is not None and abs(horizontal-paper)>1.25:
            horizontal=None
        if horizontal is not None:
            angle=horizontal
            mat,scale=fit(crop,edge,angle)
            method='illustration_rules'
        else:
            mat,scale,angle=M,1.,None
            method='paper_edges'
    else:
        horizontal=rule_angle(cv.cvtColor(crop,cv.COLOR_BGR2GRAY))
        angle=s[0] if horizontal is None else .5*(s[0]+horizontal)
        mat,scale=fit(crop,edge,angle)
    t3=now()
    xy=transform_pts(edge,mat)
    outside=int(np.sum(((xy<0)|(xy>SIZE-1)).any(1)))
    if outside:raise ValueError('clipped contour')
    result=apply(crop,mask,mat)
    info.update(pad=pad,contour_points=len(xy),outside=outside,source_dims=dims.tolist(),
                bounds=[xy.min(0).tolist(),xy.max(0).tolist()],matrix=mat.tolist(),scale=scale,
                score=s,horizontal=horizontal,angle=angle,target_px=SIZE.tolist(),dpi=300,
                angle_method=method,angle_review=bool(method=='paper_edges' and s and s[1]>=1.055 and abs(s[0])>=2.5),
                steps_s=dict(detect=t1-t,projection=t2-t1,rules=t3-t2,render=now()-t3))
    return result,info

def phys():
    delta=b'pHYs'+struct.pack('>IIB',11811,11811,1)
    return struct.pack('>I',9)+delta+struct.pack('>I',zlib.crc32(delta))
PHYS=phys()
def encode_png(im):
    ok,v=cv.imencode('.png',im,[cv.IMWRITE_PNG_COMPRESSION,1,
                cv.IMWRITE_PNG_FILTER,cv.IMWRITE_PNG_FILTER_SUB,
                cv.IMWRITE_PNG_STRATEGY,cv.IMWRITE_PNG_STRATEGY_RLE,
                cv.IMWRITE_PNG_ZLIBBUFFER_SIZE,262144])
    if not ok or v[12:16].tobytes()!=b'IHDR':raise RuntimeError('PNG encoding failed')
    return b''.join([memoryview(v)[:33],PHYS,memoryview(v)[33:]])
