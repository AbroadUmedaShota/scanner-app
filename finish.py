"""Paper boundary detection and fixed warm colour response."""
import numpy as np
import cv2 as cv

def line(u, v):
    live = np.ones(len(u),bool)
    for _ in range(5):
        if live.sum()<len(u)*.65: raise ValueError('unstable edge')
        fit=np.polyfit(u[live],v[live],1)
        errors=np.abs(v-np.polyval(fit,u))
        live=errors<max(3.,np.median(errors)*3.5)
    if abs(fit[0])>.08 or np.percentile(errors,95)>8:
        raise ValueError('large skew or unstable border')
    return fit

def intersect(X,Y):
    x=(X[0]*Y[1]+X[1])/(1-X[0]*Y[0])
    return [x,Y[0]*x+Y[1]]

def detect(img):
    gray=cv.cvtColor(img,cv.COLOR_BGR2GRAY)
    _,bits=cv.threshold(gray,78,255,cv.THRESH_BINARY)
    # Isolate the paper from black overscan. Do not threshold marks inside the page.
    cs=sorted(cv.findContours(bits,cv.RETR_EXTERNAL,cv.CHAIN_APPROX_SIMPLE)[0],key=cv.contourArea,reverse=True)
    if not cs or cv.contourArea(cs[0])<500000 or (len(cs)>1 and cv.contourArea(cs[1])>.05*cv.contourArea(cs[0])):
        raise ValueError('not one unambiguous sheet')
    c=cs[0]
    x,y,w,h=cv.boundingRect(c)
    if min(x,y,img.shape[1]-x-w,img.shape[0]-y-h)<12:
        raise ValueError('no complete overscan border')
    if cv.contourArea(c)<w*h*.875: raise ValueError('irregular page shape')
    # Work on a bounded region and keep a visible witness strip around it.
    pad=min(32,x,y,gray.shape[1]-x-w,gray.shape[0]-y-h)
    crop=img[y-pad:y+h+pad,x-pad:x+w+pad].copy()
    m=np.zeros(crop.shape[:2],np.uint8)
    cv.drawContours(m,[c],0,255,cv.FILLED,offset=(pad-x,pad-y))
    region=m[pad:pad+h,pad:pad+w]
    u=np.arange(round(w*.045),round(w*.955))
    v=np.arange(round(h*.045),round(h*.955))
    t=line(u,np.argmax(region[:,u],0)-.5)
    b=line(u,h-.5-np.argmax(region[::-1,u],0))
    l=line(v,np.argmax(region[v],1)-.5)
    r=line(v,w-.5-np.argmax(region[v,::-1],1))
    corners=np.array([intersect(l,t),intersect(r,t),intersect(r,b),intersect(l,b)],np.float32)
    size=np.linalg.norm(corners-np.roll(corners,-1,axis=0),axis=1)
    # Check the real gradient (paper to backing) at both leading and trailing edges.
    traces=[]
    for i,j in ((0,1),(1,2),(2,3),(3,0)):
        delta=corners[j]-corners[i]
        normal=np.array([-delta[1],delta[0]])/np.linalg.norm(delta)
        loc=corners[i]+np.linspace(.04,.96,101)[:,None]*delta+[x,y]
        def sample(d):
            xy=np.rint(loc+d*normal).astype(int)
            return gray[xy[:,1],xy[:,0]].astype(float)
        score=float(np.mean((sample(11)-sample(-11))>55))
        traces.append(round(score,4))
    if min(traces)<.92: raise ValueError('one or more borders not verified')
    # The last nonzero row alone is not enough to validate a trailing edge.
    # Test for a genuine roll-off over the lower paper edge at multiple columns.
    cols=x+u[::12]
    last=y+h-1-np.argmax(region[::-1,u[::12]],0)
    grad=gray[last-6,cols].astype(float)-gray[last,cols].astype(float)
    if np.median(grad)<5 and np.mean(gray[last+1,cols]>0)<.2:
        raise ValueError('abrupt trailing cut, verify raw scan')
    evidence={'box_xywh':[x,y,w,h],'corners_xy':np.round(corners.astype(float)+[x,y],2).tolist(),
              'side_px':size.astype(float).round(2).tolist(),'contrast_pass':traces,
              'last_edge_transition':round(float(np.median(grad)),2),
              'angle_top_deg':round(float(np.degrees(np.arctan(t[0]))),3)}
    return crop,m,corners+pad,evidence

def warm_print(a):
    lut=np.empty((256,1,3),np.uint8)
    for ch,(xs,ys) in enumerate([
        ([0,8,15,23,48,95,130,163,181,193,210,235,255],[0,49,72,80,102,138,161,184,198,206,218,238,255]),
        ([0,15,30,41,70,105,136,160,184,204,218,230,248,255],[0,56,88,101,126,156,181,199,216,231,242,249,253,255]),
        ([0,15,45,105,155,190,209,217,227,235,255],[0,58,109,173,212,236,246,250,253,254,255])]):
        lut[:,0,ch]=np.rint(np.interp(np.arange(256),xs,ys)).astype('uint8')
    return cv.LUT(a,lut)
