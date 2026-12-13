"""Cross-check existing demo images only. No robot I/O, no calibration output."""
from lite_grasp_agent.perception import Kin,wrist_intr
import cv2,numpy as np
poses=[('left',[0.61077,-0.55681,-0.16778,-2.00513,0.8928,-0.03816,0.00671],[[723,240],[852,219],[813,335],[482,196]]),
       ('right',[0.60713,0.53994,0.16337,1.99132,-0.89204,0.04161,0.00192],[[609,142],[779,135],[518,232],[547,101]])]
rays=[]
for arm,q,uv in poses:
 p,R=Kin(arm=arm).fk(np.asarray(q),arm+'_wrist_camera_link')
 intr=wrist_intr(arm)
 xy=cv2.undistortPoints(np.asarray(uv,float).reshape(-1,1,2),np.array(intr["K"]),np.array(intr["D"])).reshape(-1,2)
 v=np.c_[xy,np.ones(len(xy))]@R.T
 rays.append((p*1000,v/np.linalg.norm(v,axis=1)[:,None]))
(a,u),(b,v)=rays
ps=[]
for i in range(4):
 t=np.linalg.lstsq(np.stack([u[i],-v[i]],axis=1),b-a,rcond=None)[0]
 x=a+t[0]*u[i];y=b+t[1]*v[i]
 ps.append((x+y)/2)
 print('P%d'%i, 'inter-ray distance mm',round(np.linalg.norm(x-y),2), 'estimated z mm',round(ps[-1][2],1))
for i in range(1,4):
 print("P0 to P"+str(i),"planar separation mm",round(np.linalg.norm((ps[i]-ps[0])[:2]),1))
